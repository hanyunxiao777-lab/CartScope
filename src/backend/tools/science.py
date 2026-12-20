"""Bounded vector operations for numeric analysis. No dynamic attribute dispatch."""

import math
import numpy as np
import pandas as pd
from scipy import stats


def numeric_tools(audit):
    cells = calls = 0

    def bind(name, op, *, paired=False, parameter=None, aligned=True):
        def invoke(x, *args):
            nonlocal cells, calls
            calls += 1
            if calls > 32 or len(args) != int(paired or parameter is not None):
                raise ValueError("call budget or arity")
            vectors = (x, *args) if paired else (x,)
            for v in vectors:
                if (
                    type(v) is not list
                    or not 1 <= len(v) <= 100000
                    or (aligned and len(v) != len(x))
                ):
                    raise ValueError("vector length")
                cells += len(v)
                if cells > 600000 or any(
                    type(n) not in (int, float) or not math.isfinite(n) for n in v
                ):
                    raise ValueError("numeric budget or missing values")
            if parameter and not parameter(args[0], len(x)):
                raise ValueError("parameter")
            with np.errstate(all="ignore"):
                value = op(
                    *(np.asarray(v, dtype=float) for v in vectors),
                    *(args if parameter else ()),
                )
            if not np.isfinite(value).all():
                raise ValueError("undefined statistic")
            audit[name] = audit.get(name, 0) + 1
            return np.asarray(value).tolist()

        invoke.arity = 1 + int(paired or parameter is not None)
        return invoke

    ops = dict(
        np_mean=np.mean,
        np_median=np.median,
        np_std=np.std,
        np_diff=np.diff,
        pd_rank=lambda x: pd.Series(x).rank().to_numpy(),
    )
    tools = {k: bind(k, v) for k, v in ops.items()}
    tools["np_quantile"] = bind(
        "np_quantile",
        np.quantile,
        parameter=lambda q, n: type(q) in (int, float) and 0 <= q <= 1,
    )
    tools["pd_rolling_mean"] = bind(
        "pd_rolling_mean",
        lambda x, w: pd.Series(x).rolling(w).mean().to_numpy()[w - 1 :],
        parameter=lambda w, n: type(w) is int and 1 <= w <= n,
    )
    # Return values in row order to allow further transformations in Python.
    for metric in ("mean", "median", "sum", "size"):
        key = "group_" + metric
        tools[key] = bind(
            key,
            lambda values, groups, m=metric: (
                pd.Series(values).groupby(groups, sort=False).transform(m).to_numpy()
            ),
            paired=True,
        )
    tools["welch_t"] = bind(
        "welch_t",
        lambda x, y: tuple(stats.ttest_ind(x, y, equal_var=False)),
        paired=True,
        aligned=False,
    )
    for name, fn in {
        "pearson": stats.pearsonr,
        "spearman": stats.spearmanr,
        "linear_fit": stats.linregress,
        "paired_t": stats.ttest_rel,
    }.items():
        tools[name] = bind(name, lambda x, y, f=fn: tuple(f(x, y)), paired=True)
    return tools


def distribution_evidence(frame, roles):
    """Dimensionless diagnostics only. No sample values or column labels."""
    from ..datasets.tables import numeric
    from ..analysis.discovery import PRIVATE, SENSITIVE

    evidence = []
    for i, role in enumerate(roles):
        name = frame.columns[i]
        if (
            role not in ("金额", "数值")
            or PRIVATE.search(name)
            or SENSITIVE.search(name)
        ):
            continue
        x = numeric(frame.iloc[:, i]).dropna()
        n = len(x)
        item = dict(column=i, valid=n, distinct=int(x.nunique()))
        if n >= 8 and item["distinct"] > 1:
            q1, mid, q3 = x.quantile([0.25, 0.5, 0.75])
            width = q3 - q1
            if width > 0 and math.isfinite(width):
                item["quartile_skew"] = round(
                    float(((q3 - mid) - (mid - q1)) / width), 3
                )
                item["outside_fences"] = int(
                    ((x < q1 - 1.5 * width) | (x > q3 + 1.5 * width)).sum()
                )
        evidence.append(item)
        if len(evidence) == 12:
            break
    return evidence
