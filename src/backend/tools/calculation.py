"""Restricted Python for custom numeric analysis. Bounded numeric callbacks, no files or mounts."""

import ast
import json
import math
import subprocess
from threading import BoundedSemaphore

from pydantic import BaseModel, ConfigDict, Field

POOL = BoundedSemaphore(2)


class RunPython(BaseModel):
    """常规工具不足时做自定义描述统计。columns 选 python_context 中的列名或编号，df 是 Pandas DataFrame，缺失 NaN，按位置用 .iloc，预加载 pd、np、stats、scipy，可导入 sklearn，rows按选择顺序排列，缺失None。变换表后先观察再调用。result 支持标量、分组字典、Series、数值 DataFrame、数组、[[名,值]] 或 [{key:名,value:值}]，展开后最多80项。支持函数、循环、math、statistics；无需导入即可调用 np_mean/np_median/np_std(总体)/np_diff/pd_rank(x)、np_quantile(x,q)、pd_rolling_mean(x,w)仅完整窗口、pearson/spearman/paired_t(x,y)返回[统计量,p值]、linear_fit(x,y)返回[斜率,截距,r,p,标准误]。group_mean/group_median/group_sum/group_size(值列表,数值组码列表)按原行返回组统计，可求组内偏差和占比；welch_t(x,y)独立两组可不等长，返回[t,p]。传有限数列表，成对去缺失，单列最多10万，累计60万元素32次。无文件网络或 print。不用于训练或测试集选模。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    scope: str = Field("auto", pattern="^(auto|training|validation_summary|population)$")
    columns: list[int | str] = Field(min_length=1, max_length=12)
    code: str = Field(min_length=1, max_length=4000)
    purpose: str = Field(min_length=1, max_length=120)


class SandboxError(ValueError):
    """Only structured location and metadata cross the worker boundary."""

    def __init__(self, kind, phase, line=None, column=None, symbol=None):
        super().__init__(f"隔离计算失败 {kind}")
        self.diagnostic = {
            "kind": kind,
            "phase": phase,
            "line": line,
            "column": column,
            "symbol": symbol,
        }


ALLOWED_MODULES = ("math", "statistics", "scipy", "pandas", "numpy", "sklearn")


def calculate(code, rows, audit=None, *, names=None, on_start=None):
    from ..tools.local_sandbox import NestedContainerError, run
    from ..tools.science import numeric_tools

    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        raise SandboxError("SyntaxError", "parse", exc.lineno, exc.offset) from None
    except (ValueError, RecursionError):
        raise ValueError("Python 语法错误，请检查缩进和括号") from None
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            modules = (
                [n.name for n in node.names]
                if isinstance(node, ast.Import)
                else [node.module]
            )
            if any(
                not m
                or m.split(".")[0]
                not in ALLOWED_MODULES
                for m in modules
            ):
                raise ValueError("仅支持数学与数据科学模块")
        if isinstance(node, ast.Attribute) and (
            node.attr.startswith(("__", "read_"))
            or node.attr
            in {
                "to_csv",
                "to_pickle",
                "to_excel",
                "to_parquet",
                "to_sql",
                "to_file",
                "tofile",
                "save",
                "savez",
                "load",
                "fromfile",
                "memmap",
                "system",
                "popen",
            }
        ):
            raise ValueError("仅允许内存计算，请使用已提供的 df")
        if isinstance(node, ast.Name) and node.id in {
            "open",
            "print",
            "exec",
            "eval",
            "__import__",
            "input",
            "compile",
        }:
            raise ValueError("仅允许内存计算，请将数值写入 result")
    from ..tools.python_context import preflight

    tools = numeric_tools({} if audit is None else audit)
    if names is not None:
        preflight(code, tree, names, tools, SandboxError)
    if not POOL.acquire(blocking=False):
        raise ValueError("计算资源占用中，请稍后重试")
    try:
        if on_start:
            on_start()
        payload = json.dumps({"code": code, "rows": rows, "names": names}).encode()
        message = json.loads(run(payload))
        if not isinstance(message, dict):
            raise TypeError()
    except TimeoutError:
        raise SandboxError("TimeoutError", "runtime") from None
    except NestedContainerError as exc:
        raise SandboxError("NestedAppContainer", "infrastructure") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        code = getattr(exc, "winerror", None) or getattr(exc, "errno", None)
        kind = "SandboxLaunchError" if code is None else f"SandboxLaunchError({code})"
        raise SandboxError(kind, "infrastructure") from exc
    except (ValueError, TypeError, RecursionError):
        raise SandboxError("WorkerError", "runtime") from None
    finally:
        POOL.release()
    if "kind" in message:
        kind = message["kind"]
        if kind not in (
            "NameError",
            "TypeError",
            "ValueError",
            "IndexError",
            "KeyError",
            "ZeroDivisionError",
            "AttributeError",
            "OverflowError",
            "RecursionError",
            "MemoryError",
            "ImportError",
        ):
            kind = "RuntimeError"
        line = message.get("line")
        phase = "output" if message.get("phase") == "output" else "runtime"
        if type(line) is not int or not 1 <= line <= len(code.splitlines()):
            line = len(code.splitlines()) + 1 if phase == "output" else None
        symbol = message.get("symbol")
        if not isinstance(symbol, str) or symbol not in {
            n.id for n in ast.walk(tree) if isinstance(n, ast.Name)
        } | {"result"}:
            symbol = None
        error = SandboxError(kind, phase, line, None, symbol)
        fn = message.get("function")
        lengths = message.get("argument_lengths")
        if (
            isinstance(fn, str)
            and fn in tools
            and isinstance(lengths, list)
            and len(lengths) <= 4
            and all(x is None or type(x) is int and 0 <= x <= 10**8 for x in lengths)
        ):
            error.diagnostic.update(function=fn, argument_lengths=lengths)
        raise error
    raw = message.get("raw")
    if not isinstance(raw, str) or len(raw) > 12000:
        raise ValueError("请返回有限数值")
    if audit is not None and isinstance(message.get("audit"), dict):
        audit.update(
            {
                k: v
                for k, v in message["audit"].items()
                if k in tools and type(v) is int and 1 <= v <= 32
            }
        )
    return normalize_result(raw)


def normalize_result(raw):
    """Validate worker JSON in the parent. Never evaluate user-defined objects here."""
    def unique(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError("result 含重复字段，请为各指标使用唯一名称")
        return dict(pairs)

    if not raw or len(raw) > 12000:
        raise ValueError("result 为空或过长，请仅返回汇总指标")
    try:
        values = json.loads(raw, object_pairs_hook=unique)
    except (json.JSONDecodeError, RecursionError):
        raise ValueError("result 无法解析，请返回结构简单的数值汇总") from None
    result, seen = [], set()

    def walk(obj, path):
        if len(path) > 8:
            raise ValueError("result 嵌套过深，请减少分组层级")
        if isinstance(obj, (dict, list)):
            if not obj or len(obj) > 80:
                raise ValueError("result 各层不得为空，展开后最多80项，请先聚合")
            if isinstance(obj, dict):
                if set(obj) == {"key", "value"} and isinstance(obj["key"], str):
                    walk(obj["value"], [*path, obj["key"]])
                else:
                    for k, v in obj.items():
                        walk(v, [*path, k])
            elif len(obj) == 2 and isinstance(obj[0], str):
                walk(obj[1], [*path, obj[0]])
            else:
                for i, child in enumerate(obj):
                    pair = isinstance(child, list) and len(child) == 2 and isinstance(child[0], str)
                    record = isinstance(child, dict) and set(child) == {"key","value"} and isinstance(child["key"], str)
                    walk(child, path if pair or record else [*path, str(i)])
            return
        label = " / ".join(k.strip() for k in path) if path else "result"
        if len(result) >= 80:
            raise ValueError("result 展开后超过80项，请先聚合或拆分")
        if len(label) > 64 or any(not k.strip() for k in path) or label in seen:
            raise ValueError(f"result 第{len(result)+1}项名称为空、重复或超过64字符")
        if type(obj) not in (int, float) or not math.isfinite(obj):
            raise ValueError(f"result 第{len(result)+1}项不是有限数值，类别放在索引中，处理缺失和无穷值")
        seen.add(label)
        result.append({"key": label, "value": obj})

    try:
        walk(values, [])
    except (OverflowError, RecursionError):
        raise ValueError("result 数值过大或嵌套过深") from None
    return result


def numeric_frame(frame, roles, ids):
    from ..tools.python_context import resolve_columns
    from ..datasets.tables import numeric

    ids = resolve_columns(frame, roles, ids)
    if len(frame) * len(ids) > 150000:
        raise ValueError("输入超过15万个单元格，请减少列或先汇总")
    data = frame.iloc[:, ids].apply(numeric)
    if (frame.iloc[:, ids].notna() & data.isna()).any().any():
        raise ValueError("存在非数值，请先清洗")
    data.attrs["column_ids"] = ids
    return data


def compute(frame, roles, action):
    return compute_numeric(numeric_frame(frame, roles, action.columns), action)


def compute_numeric(data, action, on_start=None):
    ids = list(data.attrs["column_ids"])
    audit = {}
    rows = data.astype(object).where(data.notna(), None).values.tolist()
    return {
        "task": "python",
        "items": calculate(
            action.code, rows, audit, names=list(data.columns), on_start=on_start
        ),
        "methods": audit,
        "columns": ids,
        "code": action.code,
        "purpose": action.purpose,
        "used": len(rows),
        "missing": int(data.isna().sum().sum()),
    }
