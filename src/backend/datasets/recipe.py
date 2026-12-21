"""Portable CartScope recipe runtime. No model, database or dynamic code execution."""

from typing import Literal
import json
from pathlib import Path

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field


class Transform(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    op: Literal[
        "trim",
        "fill",
        "drop_missing",
        "unique",
        "rename",
        "number",
        "month",
        "filter",
        "ratio",
        "difference",
        "product",
        "sum",
        "mean",
        "count",
        "distinct",
        "lag",
        "rolling_mean",
        "join",
        "pivot",
        "add",
        "group_share",
        "group_delta",
    ]
    x: str = Field(
        min_length=1,
        max_length=256,
        description="主列。聚合时分组键，窗口时实体键，关联时左键",
    )
    y: str = Field("", max_length=256, description="第二列、聚合指标或右键")
    out: str = Field("", max_length=256, description="结果列名，关联时为右表列前缀")
    value: str = Field("", max_length=256, description="填充值或筛选值")
    by: list[str] = Field(
        default_factory=list, max_length=5, description="追加分组键或左键，不含x"
    )
    right_by: list[str] = Field(
        default_factory=list, max_length=5, description="对应追加右键，不含y"
    )
    pivot_value: str = Field("", max_length=256, description="透视度量列")
    reducer: Literal["sum", "mean", "count", "min", "max", "nunique"] = "sum"
    condition: Literal["eq", "ne", "gt", "lt", "ge", "le"] = "eq"
    order: str = Field("", max_length=256, description="窗口排序时间列")
    window: int = Field(3, ge=1, le=365)
    source: int = Field(
        0, ge=0, le=4, description="0 主表，1–4 辅表。关联时表示要接入的辅表"
    )


class Recipe(BaseModel):
    model_config = ConfigDict(extra="forbid")
    steps: list[Transform] = Field(default_factory=list, max_length=24)


class RecipeError(ValueError):
    """A safe validation message without uploaded values or library details."""


def numeric(col):
    values = pd.to_numeric(col, errors="coerce").astype(float)
    if (col.notna() & (values.isna() | values.abs().eq(float("inf")))).any():
        raise RecipeError("存在非数值或无限值，请先清洗")
    return values


def transform(tables, step):
    a = step
    key = 0 if a.op == "join" else a.source
    if key >= len(tables) or a.source >= len(tables):
        raise RecipeError("请检查来源表编号")
    df = tables[key]
    x, y, out = a.x, a.y, a.out
    # Validate against the intermediate schema, including preceding joins.
    if a.op in {"sum", "mean", "distinct", "ratio", "difference", "product", "add",
                "lag", "rolling_mean", "group_share", "group_delta", "pivot"} and y not in df:
        raise RecipeError(f"表{key} 的 y 需要已有列名，当前可选 {list(df.columns[:12])}")
    if a.op in {"lag", "rolling_mean"} and a.order not in df:
        raise RecipeError(f"表{key} 的 order 需要已有时间列")
    keys = [x, *a.by]
    if len(set(keys)) != len(keys) or not set(keys) <= set(df):
        raise RecipeError(f"表{key} 的 x、by 必须存在且不重复，可选 {list(df.columns[:12])}")
    if (a.by and a.op not in ("join", "sum", "mean", "count", "distinct", "group_delta", "group_share")) or (
        a.right_by and a.op != "join"
    ):
        raise RecipeError("by 仅用于关联、汇总或组内派生，right_by 仅用于关联")
    before = len(df)
    audit = {
        "op": a.op,
        "table": key,
        "before": before,
        "missing_before": int(df.isna().sum().sum()),
    }
    if out.startswith("="):
        raise RecipeError("列名不能以等号开头")
    if a.op in {"trim", "fill", "drop_missing", "unique", "filter", "number"}:
        if a.op == "trim":
            df = df.assign(**{x: df[x].astype("string").str.strip().replace("", pd.NA)})
        elif a.op == "fill":
            if not a.value:
                raise RecipeError("需要填充值")
            df = df.assign(**{x: df[x].astype(object).fillna(a.value)})
        elif a.op == "drop_missing":
            df = df.dropna(subset=[x])
        elif a.op == "unique":
            df = df.drop_duplicates(subset=[x])
        elif a.op == "number":
            df = df.assign(**{x: numeric(df[x])})
        else:
            if a.condition in ("eq", "ne"):
                col, v = df[x].astype("string"), a.value
            else:
                col, v = numeric(df[x]), numeric(pd.Series([a.value])).iloc[0]
            df = df.loc[getattr(col, a.condition)(v).fillna(False)]
    elif a.op == "join":
        right = tables[a.source]
        if not a.source or y not in right:
            raise RecipeError("需选择辅表和右键")
        rkeys = [y, *a.right_by]
        if (
            len(keys) != len(rkeys)
            or len(set(rkeys)) != len(rkeys)
            or not set(rkeys) <= set(right)
        ):
            raise RecipeError("请按顺序提供数量一致、不重复且存在的左右键")
        if right[rkeys].isna().any().any() or right.duplicated(rkeys).any():
            raise RecipeError("右键须唯一且非空，可先在辅表按键聚合")
        names = {c: (out or f"T{a.source}_") + c for c in right if c not in rkeys}
        if set(names.values()) & set(df):
            raise RecipeError("关联列名冲突，请更换前缀")
        if len(df) * (len(df.columns) + len(names)) > 1000000:
            raise RecipeError("关联结果过大")
        lookup = right.set_index(rkeys).rename(columns=names)
        idx = pd.MultiIndex.from_frame(df[keys]) if len(keys) > 1 else df[x]
        audit.update(
            left_keys=keys, right_keys=rkeys, matched=int(idx.isin(lookup.index).sum())
        )
        audit["unmatched"] = len(df) - audit["matched"]
        if not audit["matched"]:
            raise RecipeError("关联键没有匹配，请核实类型与口径")
        df = df.join(lookup, on=keys, validate="many_to_one")
    else:
        if not out or (a.op != "pivot" and out in df):
            raise RecipeError("请提供未占用的结果列名")
        if a.op == "rename":
            df = df.rename(columns={x: out})
        elif a.op == "month":
            df = df.assign(
                **{
                    out: pd.to_datetime(df[x], format="ISO8601", utc=True).dt.strftime(
                        "%Y-%m"
                    )
                }
            )
        elif a.op == "pivot":
            if x == y or y not in df or df[[x, y]].isna().any().any():
                raise RecipeError("透视需两个不同且非空的行列维度")
            width = df[y].nunique()
            if width > 64 or df[x].nunique() * (width + 1) > 1000000:
                raise RecipeError("透视结果过宽，请先过滤或归并维度")
            if a.reducer == "count":
                values = df.groupby([x, y], sort=False).size()
            else:
                if a.pivot_value not in df:
                    raise RecipeError("请指定透视度量列 pivot_value")
                v = df[a.pivot_value]
                if a.reducer != "nunique":
                    v = numeric(v)
                groups = v.groupby([df[x], df[y]], sort=False)
                values = (
                    groups.sum(min_count=1)
                    if a.reducer == "sum"
                    else groups.agg(a.reducer)
                )
            wide = values.unstack(sort=True).sort_index(axis=1)
            labels = [f"{out}_{i + 1}" for i in range(len(wide.columns))]
            if x in labels:
                raise RecipeError("透视列名冲突，请更换前缀")
            audit["pivot_labels"] = dict(zip(labels, map(str, wide.columns)))
            wide.columns = labels
            df = wide.reset_index()
        elif a.op in {"group_share", "group_delta"}:
            if y not in df or df[keys].isna().any().any():
                raise RecipeError("组内派生需要有效度量 y 和完整的 x、by 键，请先明确处理缺失键")
            v = numeric(df[y])
            g = v.groupby([df[c] for c in keys], sort=False, observed=True)
            sizes = g.size()
            audit.update(group_keys=keys, groups=len(sizes), singleton_groups=int(sizes.eq(1).sum()),
                         valid_rows=int(v.notna().sum()), measure=y, output=out)
            if a.op == "group_share":
                total = g.transform("sum", min_count=1)
                audit["zero_denominator"] = int(total.eq(0).sum())
                result = v / total.where(total.ne(0))
            else:
                result = v - g.transform("mean")
            df = df.assign(**{out: result})
        elif a.op in {"sum", "mean", "count", "distinct"}:
            g = df.groupby(keys, dropna=False, sort=False)
            if a.op == "count":
                result = g.size()
            elif a.op == "distinct":
                result = g[y].nunique()
            else:
                m = numeric(df[y]).groupby(
                    [df[c] for c in keys], dropna=False, sort=False
                )
                result = m.sum(min_count=1) if a.op == "sum" else m.mean()
            df = result.rename(out).reset_index()
        elif a.op in {"lag", "rolling_mean"}:
            time = pd.to_datetime(df[a.order], format="ISO8601", utc=True)
            if (
                time.isna().any()
                or df[x].isna().any()
                or pd.DataFrame({"x": df[x], "t": time}).duplicated().any()
            ):
                raise RecipeError("实体和时间须非空且组合唯一")
            idx = time.sort_values(kind="stable").index
            val = numeric(df.loc[idx, y])
            prev = val.groupby(df.loc[idx, x]).shift(1)
            if a.op == "rolling_mean":
                prev = (
                    prev.groupby(df.loc[idx, x])
                    .rolling(a.window, min_periods=1)
                    .mean()
                    .droplevel(0)
                )
            df = df.assign(**{out: prev})
        else:
            left, right = numeric(df[x]), numeric(df[y])
            if a.op == "ratio":
                audit["zero_denominator"] = int(right.eq(0).sum())
                result = left / right.where(right.ne(0))
            elif a.op == "add":
                result = left + right
            elif a.op == "product":
                result = left * right
            else:
                result = left - right
            df = df.assign(**{out: result})
    if (
        not len(df)
        or df.size > 1000000
        or len(df.columns) > 128
        or max(map(len, df.columns)) > 256
    ):
        raise RecipeError("结果为空或超过数据规模限制")
    if df.select_dtypes("number").isin([float("inf"), float("-inf")]).any().any():
        raise RecipeError("结果数值溢出")
    tables[key] = df.reset_index(drop=True)
    return dict(
        audit,
        after=len(df),
        columns=list(df.columns),
        missing=int(df.isna().sum().sum()),
    )


def run_recipe(frames, recipe):
    plan = Recipe.model_validate(recipe)
    tables = [f.reset_index(drop=True) for f in frames]
    audit = []
    for i, step in enumerate(plan.steps, 1):
        try:
            audit.append(transform(tables, step))
        except (KeyError, ValueError, TypeError, OverflowError, IndexError) as exc:
            reason = str(exc) if isinstance(exc, RecipeError) else "请核对日期、字段与类型"
            raise ValueError(f"第 {i} 步 {step.op}：{reason}") from None
    return tables[0], audit


if __name__ == "__main__":
    root = Path(__file__).parent
    spec = json.loads((root / "recipe.json").read_text("utf8"))
    inputs = [
        pd.DataFrame(json.loads((root / f"input_{i}.json").read_text("utf8"))).replace(
            {None: pd.NA}
        )
        for i in range(len(spec["sources"]))
    ]
    result, audit = run_recipe(inputs, spec["recipe"])
    (root / "output.json").write_text(
        result.to_json(orient="records", force_ascii=False), encoding="utf8"
    )
    print(json.dumps(audit, ensure_ascii=False))
