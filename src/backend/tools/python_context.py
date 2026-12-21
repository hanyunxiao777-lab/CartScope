"""Schema-only context and bounded operations for the isolated numeric frame."""

import ast
import builtins
import symtable


def eligible(frame, roles):
    from ..analysis.discovery import PRIVATE, SENSITIVE

    return [
        i
        for i, name in enumerate(frame.columns)
        if roles[i] in ("数值", "金额")
        and not PRIVATE.search(name)
        and not SENSITIVE.search(name)
    ]


def resolve_columns(frame, roles, columns):
    by_name = {frame.columns[i]: i for i in eligible(frame, roles)}
    ids = [by_name.get(c, -1) if isinstance(c, str) else c for c in columns]
    if len(set(ids)) != len(ids) or any(
        type(i) is not int or i not in by_name.values() for i in ids
    ):
        raise ValueError("仅可选择 python_context 中不同的数值列名或原表编号")
    return ids


def describe(work):
    from ..datasets.tables import numeric

    from .calculation import ALLOWED_MODULES
    df = work.df
    fields = []
    for i in eligible(df, work.roles):
        col = numeric(df.iloc[:, i])
        missing = int(col.isna().sum())
        if missing != int(df.iloc[:, i].isna().sum()):
            continue
        fields.append(
            [
                i,
                df.columns[i],
                len(col) - missing,
                missing,
                round(missing / max(1, len(col)), 5),
            ]
        )
    return {
        "frame": work.preparation.get("frame", 0),
        "input_rows": len(df),
        "dtype": "float | None",
        "imports_only": ALLOWED_MODULES,
        "output": "result 可为指标字典、嵌套分组字典、Series、数值 DataFrame（分组名作索引）、数组或数值标量。展开后限 1 至 80 项，名称最多64字符。只返回有限数值汇总，勿返回原始行。例 result={'mean':float(df.iloc[:,0].mean())}",

        "layout": ["id", "name", "valid", "missing", "missing_rate"],
        "fields": fields,
        "max_columns": min(12, 150000 // max(1, len(df))),
        "access": "columns按上述名称或id选择。df 是 Pandas DataFrame，单列返回 Series，位置索引用 .iloc，缺失 NaN，预加载 np、pd、stats、scipy，rows按所选顺序从0编号。df.shape, df.columns, df.to_numpy()。成对分析先 d=df[['a','b']].dropna() 再 pearson(d['a'],d['b'])。缺失处理按实际目标决定。",
    }


def preflight(code, tree, names, tools, error):
    """Only reject statically demonstrable mistakes. Dynamic cases run in the worker."""

    def fail(node, kind, symbol=None, **details):
        exc = error(kind, "preflight", node.lineno, node.col_offset + 1, symbol)
        exc.diagnostic.update(details)
        raise exc

    try:
        scope = symtable.symtable(code, "<sandbox>", "exec")
    except SyntaxError as exc:
        raise error("SyntaxError", "parse", exc.lineno, exc.offset) from None
    bound = {
        s.get_name() for s in scope.get_symbols() if s.is_assigned() or s.is_imported()
    }
    known = (
        set(dir(builtins))
        | set(tools)
        | bound
        | {"df", "rows", "columns", "np", "pd", "math", "statistics", "scipy", "stats"}
    )

    def unresolved(table):
        for sym in table.get_symbols():
            if sym.is_global() and sym.is_referenced() and sym.get_name() not in known:
                yield sym.get_name()
        for child in table.get_children():
            yield from unresolved(child)

    unknown = set(unresolved(scope))
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Name)
            and isinstance(node.ctx, ast.Load)
            and node.id in unknown
        ):
            fail(node, "NameError", node.id)
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.slice, ast.Constant)
            and type(node.slice.value) is int
        ):
            base = node.value
            if (
                isinstance(base, ast.Subscript)
                and isinstance(base.value, ast.Name)
                and base.value.id == "rows"
                and "rows" not in bound
                and not isinstance(base.slice, ast.Slice)
                and not -len(names) <= node.slice.value < len(names)
            ):
                fail(node, "IndexError", "rows")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            key = node.func.id
            if (
                key in tools
                and key not in bound
                and not node.keywords
                and not any(isinstance(a, ast.Starred) for a in node.args)
            ):
                arity = tools[key].arity
                if len(node.args) != arity:
                    fail(
                        node,
                        "TypeError",
                        key,
                        function=key,
                        expected_arguments=arity,
                        provided_arguments=len(node.args),
                    )
        if (
            names
            and isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Name)
            and node.value.id == "df"
            and "df" not in bound
            and isinstance(node.ctx, ast.Load)
            and not any(
                isinstance(n, ast.Subscript) and isinstance(n.ctx, ast.Store)
                for n in ast.walk(tree)
            )
        ):
            keys = node.slice.elts if isinstance(node.slice, ast.List) else [node.slice]
            for key in keys:
                if isinstance(key, ast.Constant) and key.value not in names:
                    fail(node, "KeyError", "df")
    # Only reject a provably invalid final literal. Dynamic results are checked
    # by the same output validator after isolated execution.
    last = tree.body[-1] if tree.body else None
    if isinstance(last, ast.Assign) and any(
        isinstance(t, ast.Name) and t.id == "result" for t in last.targets
    ):
        value = last.value
        if isinstance(value, ast.Dict) and all(isinstance(k, ast.Constant) for k in value.keys):
            keys = [k.value for k in value.keys]
            if not 1 <= len(set(keys)) <= 80 or any(
                not isinstance(k, str) or not 0 < len(k.strip()) <= 64 for k in keys
            ):
                fail(value, "ValueError", "result")
            for v in dict(zip(keys, value.values)).values():
                if isinstance(v, (ast.List, ast.Dict, ast.Tuple, ast.Set)):
                    fail(v, "TypeError", "result")
    if "result" not in bound:
        raise error("NameError", "output", len(code.splitlines()) + 1, 1, "result")
