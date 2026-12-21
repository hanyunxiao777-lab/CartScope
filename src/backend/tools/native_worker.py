"""Private entry point. Only launched inside the Windows restricted job."""

if __name__ == "__main__":
    import ctypes
    import json
    import math
    import statistics
    import sys

    flag = ctypes.c_uint()
    size = ctypes.c_uint()
    if (
        not ctypes.windll.advapi32.GetTokenInformation(
            ctypes.c_void_p(-4), 29, ctypes.byref(flag), 4, ctypes.byref(size)
        )
        or not flag.value
    ):
        sys.exit(1)
    import numpy as np
    import pandas as pd
    import scipy
    from science import numeric_tools
    from scipy import stats

    request = json.load(sys.stdin)
    rows = request["rows"]
    columns = request["names"]
    df = pd.DataFrame(rows, columns=columns, dtype=float)
    scope = {
        "df": df,
        "columns": list(df.columns),
        "rows": rows,
        "np": np,
        "pd": pd,
        "stats": stats,
        "scipy": scipy,
        "math": math,
        "statistics": statistics,
    }
    audit = {}
    failed = {}

    def wrap(name, fn):
        def invoke(*args):
            args = [
                v.tolist() if isinstance(v, (pd.Series, np.ndarray)) else v
                for v in args
            ]
            try:
                return fn(*args)
            except Exception:
                failed.update(
                    function=name,
                    argument_lengths=[
                        len(x) if type(x) is list else None for x in args[:4]
                    ],
                )
                raise

        return invoke

    scope.update({k: wrap(k, v) for k, v in numeric_tools(audit).items()})
    phase = "runtime"
    try:
        exec(compile(request["code"], "<analysis>", "exec"), scope)  # noqa: S102 - restricted child only
        phase = "output"
        if "result" not in scope:
            raise NameError(name="result")
        def encode_summary(value):
            if isinstance(value, np.generic):
                return value.item()
            if isinstance(value, (np.ndarray, pd.Series, pd.DataFrame)):
                if value.size > 80:
                    raise OverflowError()
                if isinstance(value, np.ndarray):
                    return value.tolist()
                if isinstance(value, pd.Series):
                    return [[str(k), v] for k, v in value.items()]
                return [[f"{i} / {k}", v] for i, row in zip(value.index, value.itertuples(index=False, name=None))
                        for k, v in zip(value.columns, row)]
            raise TypeError()

        raw = json.dumps(scope["result"], default=encode_summary, ensure_ascii=False)
        response = {"raw": raw if len(raw) <= 12000 else "", "audit": audit}
    except Exception as exc:  # noqa: BLE001 - sanitize all analysis errors
        tb = exc.__traceback__
        line = None
        while tb:
            if tb.tb_frame.f_code.co_filename == "<analysis>":
                line = tb.tb_lineno
            tb = tb.tb_next
        response = dict(
            kind=type(exc).__name__,
            phase=phase,
            line=line,
            symbol=getattr(exc, "name", None),
            **failed,
        )
    sys.stdout.buffer.write(json.dumps(response).encode())
