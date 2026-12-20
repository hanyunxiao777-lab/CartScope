"""Stateless, bounded local preparation. All joins preserve the anchor grain."""

import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

import pandas as pd
from fastapi import APIRouter, Form, UploadFile
from openpyxl import load_workbook
from pydantic import BaseModel, ConfigDict, Field

from ..datasets.ingest import inspect_file
from ..datasets.tables import LIMIT, dates, describe, frame, numeric

router = APIRouter()


class Measure(BaseModel):
    model_config = ConfigDict(extra="forbid")
    column: str
    op: Literal["sum", "mean", "min", "max", "nunique", "first", "earliest", "latest"]


class Join(BaseModel):
    model_config = ConfigDict(extra="forbid")
    table: int = Field(ge=0)
    cutoff: str = ""
    event_time: str = ""
    left: list[str] = Field(min_length=1, max_length=3)
    right: list[str] = Field(min_length=1, max_length=3)
    mode: Literal["lookup", "aggregate"] = "lookup"
    measures: list[Measure] = Field(default_factory=list, max_length=32)


class Recipe(BaseModel):
    model_config = ConfigDict(extra="forbid")
    main: int = Field(ge=0)
    calendar: str = ""
    bucket: Literal["day", "week", "month"] = "day"
    joins: list[Join] = Field(default_factory=list, max_length=7)
    grain: list[str] = Field(default_factory=list, max_length=3)
    measures: list[Measure] = Field(default_factory=list, max_length=32)


def keys(df, names):
    if len(set(names)) != len(names) or not set(names) <= set(df):
        raise ValueError("请核对关联列，不能缺失或重复")


def aggregate(df, by, measures):
    keys(df, by)
    if df[by].isna().any().any():
        raise ValueError("汇总键含空值，请先补齐，避免合并无关记录")
    groups = [df[c] for c in by]
    out = df.groupby(by, sort=False).size().rename("明细行数").to_frame()
    if "明细行数" in by:
        raise ValueError("请更换分组列名称")
    for item in measures:
        col, op = item.column, item.op
        if col not in df:
            raise ValueError("汇总字段不存在")
        x = df[col]
        label = f"{col}·{op}"
        if label in by or label in out:
            raise ValueError("请勿重复汇总相同字段和方法")
        if op in ("sum", "mean", "min", "max", "earliest", "latest"):
            x = dates(x) if op in ("earliest", "latest") else numeric(x)
            if (x.isna() & df[col].notna()).any():
                raise ValueError(f"{col} 存在无法转换的数值或日期")
        grouped = x.groupby(groups, sort=False)
        if op == "first" and grouped.nunique().max() > 1:
            raise ValueError(f"{col} 在组内不唯一，请更换汇总方式")
        if op == "sum":
            values = grouped.sum(min_count=1)
        elif op in ("earliest", "latest"):
            values = (grouped.min() if op == "earliest" else grouped.max()).astype(
                "string"
            )
        else:
            values = grouped.agg(op)
        out[label] = values
    return out.reset_index().astype("string")


def blend(tables, recipe):
    if recipe.main >= len(tables):
        raise ValueError("主表不存在")
    data = tables[recipe.main].copy()
    seen = {recipe.main}
    audit = []
    # Optional anchor rollup happens before lookup to prevent summing repeated lookup values.
    if recipe.calendar:
        if recipe.calendar not in recipe.grain or recipe.calendar not in data:
            raise ValueError("时间归并字段必须是主表分组键")
        if any(m.column == recipe.calendar for m in recipe.measures):
            raise ValueError("日期分组键不能同时作为原始日期汇总")
        t = dates(data[recipe.calendar]).dt.normalize()
        if t.isna().any():
            raise ValueError("日期归并遇到无效日期或空值")
        if recipe.bucket == "week":
            t = t - pd.to_timedelta(t.dt.day_of_week, unit="D")
        if recipe.bucket == "month":
            t = t - pd.to_timedelta(t.dt.day - 1, unit="D")
        data[recipe.calendar] = t.dt.strftime("%Y-%m-%d")
        mode = {"day": "日", "week": "周一", "month": "月初"}[recipe.bucket]
        audit.append(f"{recipe.calendar} 归并至{mode}（UTC）")
    if recipe.grain:
        n = len(data)
        data = aggregate(data, recipe.grain, recipe.measures)
        audit.append(f"主表按 {' + '.join(recipe.grain)} 汇总 · {n} → {len(data)} 行")
    for j in recipe.joins:
        if j.table in seen or j.table >= len(tables):
            raise ValueError("关联表重复或不存在")
        seen.add(j.table)
        right = tables[j.table]
        keys(data, j.left)
        keys(right, j.right)
        if len(j.left) != len(j.right):
            raise ValueError("两侧关联键数量不一致")
        raw = len(right)
        right = right.dropna(subset=j.right)
        valid = len(right)
        if not valid:
            raise ValueError("关联表没有有效键")
        if j.cutoff or j.event_time:
            if (
                j.cutoff not in data
                or j.event_time not in right
                or j.mode != "aggregate"
            ):
                raise ValueError("按时点汇总需指定主表截止时间和明细发生时间")
            anchors = data.dropna(subset=j.left)
            if anchors.duplicated(j.left).any():
                raise ValueError("时点汇总要求主表键唯一，请添加复合键或先转换主表粒度")
            when = dates(anchors[j.cutoff])
            event = dates(right[j.event_time])
            if when.isna().any() or event.isna().any():
                raise ValueError("时点字段存在空值或非法日期，无法判断先后")
            left_idx = pd.MultiIndex.from_frame(anchors[j.left])
            idx = left_idx.get_indexer(pd.MultiIndex.from_frame(right[j.right]))
            if not len(when):
                raise ValueError("主表无有效关联键")
            earlier = (idx >= 0) & (event.to_numpy() < when.to_numpy()[idx])
            audit.append(
                f"T{j.table + 1} · 严格早于 {j.cutoff} · 过滤未来或同一时刻 {int(((idx >= 0) & ~earlier).sum())} 行，未对应主表 {int((idx < 0).sum())} 行"
            )
            right = right.loc[earlier]
            if right.empty:
                raise ValueError("截止时点前无匹配明细")
        many = right.duplicated(j.right).any()
        if j.mode == "aggregate":
            right = aggregate(right, j.right, j.measures)
        elif many:
            raise ValueError(
                f"表 {j.table + 1} 关联键重复，请先按键汇总或添加复合键，避免行数膨胀"
            )
        payload = [c for c in right if c not in j.right]
        if not payload:
            raise ValueError("关联表除键外没有可用列")
        if (len(data.columns) + len(payload)) * len(data) > LIMIT or len(
            data.columns
        ) + len(payload) > 128:
            raise ValueError("关联结果超过表格上限，请先汇总")
        rename = {c: f"T{j.table + 1}·{c}" for c in payload}
        if set(rename.values()) & set(data) or max(map(len, rename.values())) > 256:
            raise ValueError("合并列名重复或过长")
        indexed = right.set_index(j.right).rename(columns=rename)
        joined = data.join(indexed, on=j.left, validate="many_to_one", how="left")
        matches = pd.MultiIndex.from_frame(data[j.left]).isin(
            pd.MultiIndex.from_frame(right[j.right])
        )
        hit = int(matches.sum())
        if not hit:
            raise ValueError("没有匹配行，请核对键和编码")
        if len(joined) != len(data):
            raise ValueError("关联改变了主表粒度")
        audit.append(
            f"T{j.table + 1} · {raw} 行，空键 {raw - valid}，有效键 {len(indexed)} · 匹配 {hit}/{len(data)}（{hit / len(data):.1%}），未匹配 {len(data) - hit} 行保留为空"
        )
        data = joined
    if (
        data.size > LIMIT
        or len(data.columns) > 128
        or max(map(len, data.columns)) > 256
    ):
        raise ValueError("分析表超过行列或表头长度限制，请减少汇总字段")
    return data, audit


def catalog(df):
    cols = []
    for c in df:
        f = describe(c, df[c])
        cols.append(
            {"name": c, "role": f["role"], "unique": f["unique"], "null": f["missing"]}
        )
    return cols


@router.post("/tables/blend")
def prepare(files: list[UploadFile], recipe: str = Form("")):
    if not 1 <= len(files) <= 8:
        raise ValueError("一次可选择 1 至 8 个文件")
    tables = []
    names = []
    total = 0
    cells = 0
    hashes = []
    with TemporaryDirectory() as folder:
        for i, f in enumerate(files):
            ext = Path(f.filename or "").suffix.lower()
            if ext not in (".csv", ".xlsx"):
                raise ValueError("只接受 XLSX 或 UTF-8 CSV")
            path = Path(folder) / f"source{i}{ext}"
            with path.open("wb") as stream:
                while buf := f.file.read(1024**2):
                    total += len(buf)
                    if total > 100 * 1024**2:
                        raise ValueError("文件合计超过 100 MiB")
                    stream.write(buf)
            with path.open("rb") as src:
                hashes.append(hashlib.file_digest(src, "sha256").hexdigest())
            sheets = [""]
            if ext == ".xlsx":
                inspect_file(path)
                book = load_workbook(path, read_only=True, keep_links=False)
                try:
                    sheets = [
                        ws.title
                        for ws in book.worksheets
                        if ws.sheet_state == "visible"
                    ]
                finally:
                    book.close()
            if not sheets or len(sheets) + len(tables) > 8:
                raise ValueError("请提供 1 至 8 张可见数据表")
            for sheet in sheets:
                df = frame(path, sheet=sheet)
                cells += df.size
                if cells > 2 * LIMIT:
                    raise ValueError("输入合计超过 200 万单元格")
                tables.append(df)
                names.append(f"{f.filename}" + (f" / {sheet}" if sheet else ""))
        if not recipe:
            return {
                "tables": [
                    {"name": n, "rows": len(d), "cols": catalog(d)}
                    for n, d in zip(names, tables, strict=True)
                ]
            }
        plan = Recipe.model_validate_json(recipe)
        result, audit = blend(tables, plan)
        if len(result) > 100000:
            raise ValueError("请先按业务粒度汇总至 10 万行以内")
        return {
            "csv": result.to_csv(index=False),
            "audit": audit,
            "rows": len(result),
            "names": names,
            "hashes": hashes,
            "recipe": plan.model_dump(),
        }
