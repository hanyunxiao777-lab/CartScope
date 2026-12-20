"""Local, read-only exploration of the first sheet. Queries use a fixed aggregate vocabulary."""

import csv
import hashlib
import re
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd
from fastapi import APIRouter, Form, UploadFile
from openpyxl import load_workbook

from ..datasets.ingest import inspect_file, string

router = APIRouter()
LIMIT = 1000000


@contextmanager
def rows(path, sheet=""):
    if path.suffix == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as stream:
            yield csv.reader(stream)
    else:
        inspect_file(path)
        book = load_workbook(path, read_only=True, keep_links=False, data_only=False)
        try:
            yield (book[sheet] if sheet else book.worksheets[0]).iter_rows(
                values_only=True
            )
        finally:
            book.close()


def frame(path, sheet=""):
    with rows(path, sheet) as source:
        names = [string(v) for v in next(source, [])]
        if (
            not names
            or not all(names)
            or len(set(names)) != len(names)
            or len(names) > 128
            or max(map(len, names)) > 256
        ):
            raise ValueError("首行需包含 1–128 个唯一且非空的列名，每列最多 256 字")
        data = []
        for row in source:
            values = [string(v) for v in row]
            if not any(values):
                continue
            if len(values) > len(names):
                raise ValueError("明细列数超过表头，请检查分隔符")
            if (len(data) + 1) * len(names) > LIMIT:
                raise ValueError("通用分析限 100 万个数据单元格，请拆分文件")
            if any(v.startswith("=") for v in values):
                raise ValueError("请先将公式粘贴为值")
            data.append(values + [""] * (len(names) - len(values)))
    if not data:
        raise ValueError("表格只有表头，没有明细")
    return pd.DataFrame(data, columns=names).replace("", pd.NA)


def numeric(col):
    values = pd.to_numeric(col, errors="coerce").astype(float)
    return values.where(values.abs() < float("inf"))


def dates(col):
    return pd.to_datetime(col, format="ISO8601", errors="coerce", utc=True)


def describe(name, col):
    valid = col.dropna()
    unique = valid.nunique()
    item = dict(
        name=name,
        missing=int(col.isna().sum()),
        unique=int(unique),
        role="类别",
        detail="",
    )
    if not len(valid):
        return dict(item, role="空列")
    if re.search(
        r"(^id$|_id$|uid$|编号|编码|订单号|手机|电话|邮箱|身份证|用户id|客户id|会员id|访客id|订单id|userId|customerId|sku|邮编|账号)",
        name,
        re.I,
    ):
        return dict(item, role="标识")
    if valid.str.match(r"^\d{4}-\d\d-\d\d").mean() >= 0.9:
        ts = dates(valid).dropna()
        if len(ts) >= len(valid) * 0.9:
            return dict(
                item,
                role="时间",
                detail=f"{ts.min().date()} 至 {ts.max().date()} · 无效 {len(valid) - len(ts)}",
            )
    nums = numeric(valid).dropna()
    if len(nums) >= len(valid) * 0.9:
        role = (
            "金额"
            if re.search(r"金额|实付|销售额|amount|amt|revenue|sales", name, re.I)
            else "数值"
        )
        return dict(
            item,
            role=role,
            detail=f"最小 {nums.min():.5g} · 均值 {nums.mean():.5g} · 最大 {nums.max():.5g} · 无效 {len(valid) - len(nums)}",
        )
    return item


def analyze(df, metric, group, op, period):
    from ..agents.table_agent import query

    return query(df, metric, group, op, period)


@router.post("/tables")
def explore(
    file: UploadFile,
    metric: int = Form(-1),
    group: int = Form(-1),
    op: str = Form("profile"),
    period: str = Form("category"),
    options: str = Form("{}"),
):
    ext = Path(file.filename or "").suffix.lower()
    if ext not in (".csv", ".xlsx"):
        raise ValueError("请选择 CSV 或 XLSX")
    with TemporaryDirectory() as folder:
        path = Path(folder) / ("input" + ext)
        with path.open("wb") as out:
            while chunk := file.file.read(1024**2):
                if out.tell() + len(chunk) > 100 * 1024**2:
                    raise ValueError("文件超过 100 MiB")
                out.write(chunk)
        try:
            df = frame(path)
        except UnicodeDecodeError:
            raise ValueError("CSV 需要 UTF-8 编码")
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError("无法读取明细，请检查表格格式") from exc
        from ..analysis.discovery import Options, discover

        if op == "adaptive":
            from ..modeling.adaptive import AutoOptions, run

            return run(df, AutoOptions.model_validate_json(options))
        if op == "discover":
            if len(df) > 100000:
                raise ValueError("自主探索最多支持 10 万行，请按分析单位拆分")
            return discover(df, Options.model_validate_json(options))
        if op != "profile":
            return analyze(df, metric, group, op, period)
        with path.open("rb") as stream:
            key = hashlib.file_digest(stream, "sha256").hexdigest()
        return profile(df, key)


def profile(df, key):
    from ..analysis.discovery import suggest

    fields = [describe(name, df[name]) for name in df]
    proposal = suggest(df, fields)
    candidates = [
        i
        for i, f in enumerate(fields)
        if re.fullmatch(
            r"(?:T\d+·)?(?:target|outcome|class|label|目标|标签|是否购买|是否逾期)(?:·first)?",
            f["name"],
            re.I,
        )
        and f["role"] in ("类别", "金额", "数值")
        and f["unique"] > 1
    ]
    proposal["model_target"] = (
        candidates[0] if len(candidates) == 1 else proposal["target"]
    )
    return dict(
        proposal=proposal,
        key=key,
        rows=len(df),
        duplicates=int(df.duplicated().sum()),
        fields=fields,
    )
