"""Resolve a presentation intent against local evidence. No model-supplied data."""

import math
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class Design(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    style: Literal[
        "auto", "bar", "line", "dot", "table", "scatter", "histogram", "heatmap"
    ] = "auto"
    columns: list[int] = Field(default_factory=list, max_length=8)
    bins: int = Field(12, ge=2, le=50)
    method: Literal["pearson", "spearman"] = "pearson"
    order: Literal["source", "ascending", "descending"] = "source"
    title: str = Field("", max_length=60)
    rationale: str = Field("", max_length=160)


def series(report):
    result = {}
    for view in ("comparison", "importance", "diagnostic", "error_distribution", "items"):
        rows = report.get(view) or []
        if rows:
            result[view] = rows
    for i, chart in enumerate((report.get("stats") or {}).get("charts", [])[:5]):
        if chart.get("bars"):
            result["stats" + str(i)] = chart["bars"]
    return result


def descriptors(record):
    """Only structural metadata is needed for layout decisions."""
    return [
        {
            "view": name,
            "points": len(rows),
            "time_axis": name == "items"
            and record["options"].get("period") in ("day", "month"),
        }
        for name, rows in series(record["report"]).items()
    ]


def design(record, ref, view, plan, work=None):
    if plan.style in ("scatter", "heatmap", "histogram"):
        return field_chart(record, ref, plan, work)
    if plan.columns:
        raise ValueError("字段图请选择 scatter、heatmap 或 histogram")
    report = record["report"]
    source = series(report)
    if view == "auto":
        view = next(iter(source), "")
    if view not in source:
        raise ValueError("请选择本条证据中已有的图表序列")
    points = []
    for row in source[view]:
        if isinstance(row, dict):
            label, value = row.get("key", row.get("label")), row.get("value")
        elif isinstance(row, (list, tuple)) and len(row) >= 2:
            label, value = row[:2]
        else:
            continue
        if label is None or type(value) not in (float, int) or not math.isfinite(value):
            continue
        points.append({"label": str(label), "value": value})
    if not points:
        raise ValueError("当前序列缺少可绘制的数值")
    temporal = view == "items" and record["options"].get("period") in ("day", "month")
    style = plan.style
    reason = plan.rationale
    if style == "auto":
        if len(points) < 2:
            style = "table"
        elif temporal:
            style = "line"
        elif len(points) > 20:
            style = "dot"
        else:
            style = "bar"
        reason = (
            reason
            or {
                "table": "单项数值直接展示",
                "line": "按时间顺序查看变化",
                "dot": "点较多，展示各项位置",
                "bar": "按共同零点比较大小",
            }[style]
        )
    if style == "line" and (
        len(points) < 2
        or plan.order != "source"
        or view in ("importance", "comparison")
        or (view == "items" and report["task"] == "aggregate" and not temporal)
    ):
        raise ValueError("折线需有序多点序列，请改用条形图或点图")
    if view == "error_distribution" and plan.order != "source":
        raise ValueError("误差区间必须按原始顺序展示")
    if plan.order != "source":
        points.sort(key=lambda p: p["value"], reverse=plan.order == "descending")
    elif temporal:
        points.sort(key=lambda p: p["label"])
    title = plan.title or {
        "comparison": "模型对比",
        "importance": "特征重要性",
        "diagnostic": report.get("diagnostic_title") or "模型诊断",
        "error_distribution": "测试集绝对误差分布（样本数）",
        "items": "计算结果" if report["task"] == "python" else "分组统计",
    }.get(view, "统计分析")
    return {
        "ref": ref,
        "view": view,
        "rows": source[view],
        "style": style,
        "title": title,
        "order": plan.order,
        "rationale": reason,
        "points": points,
    }


def field_chart(record, ref, plan, work):
    import numpy as np
    from ..tools.calculation import numeric_frame

    report = record["report"]
    ids = plan.columns
    if (
        not work
        or work.trained
        or record["preparation"] != work.preparation
        or report["task"] not in ("profile", "python")
        or not set(ids).issubset(report.get("columns", ids))
    ):
        raise ValueError("请在训练前引用当前数据概览或 Python 输入列")
    style = plan.style
    if (
        plan.order != "source"
        or not ({"scatter": 2, "heatmap": len(ids), "histogram": 1}[style] == len(ids))
        or (style == "heatmap" and len(ids) < 2)
    ):
        raise ValueError("请使用 source 顺序，散点需两列、热图2至8列、直方图一列")
    data = (
        numeric_frame(work.df, work.roles, ids)
        .replace([np.inf, -np.inf], np.nan)
        .dropna()
    )
    axes = list(data.columns)
    n = len(data)
    if n < 2:
        raise ValueError("完整样本不足两行")
    if (data.nunique() < 2).any():
        raise ValueError("完整样本存在常量列，请改选字段或使用汇总表")
    review = dict(complete=n, omitted=len(work.df) - n, sampled=False)
    if style == "scatter":
        sample = data.sample(600, random_state=42) if n > 600 else data
        points = [
            dict(label=str(float(x)), x=float(x), value=float(y))
            for x, y in sample.values
        ]
        review.update(
            sampled=len(sample) < n, overlapping_points=int(sample.duplicated().sum())
        )
        title = "散点图"
    elif style == "histogram":
        counts, edges = np.histogram(data.values.astype(float), bins=plan.bins)
        points = [
            dict(
                label=f"[{lower:.6g}, {upper:.6g}" + ("]" if i == len(counts) - 1 else ")"),
                value=int(c),
                low=float(lower),
                high=float(upper),
            )
            for i, (c, lower, upper) in enumerate(zip(counts, edges, edges[1:]))
        ]
        review.update(empty_bins=int((counts == 0).sum()))
        title = "频数分布"
    else:
        matrix = data.corr(method=plan.method)
        points = [
            dict(label=f"{a} × {b}", i=i, j=j, value=float(matrix.iloc[i, j]))
            for i, a in enumerate(axes)
            for j, b in enumerate(axes)
        ]
        title = plan.method.title() + " 相关矩阵"
    if not all(math.isfinite(p["value"]) for p in points):
        raise ValueError("统计值未定义，请排除常量或检查数值范围")
    return dict(
        ref=ref,
        view="fields",
        axes=axes,
        review=review,
        style=style,
        points=points,
        used=n,
        omitted=len(work.df) - n,
        title=plan.title or title,
        rationale=plan.rationale,
        plan=plan.model_dump(),
    )

def chart_options(work, current):
    """Bind each series to a compatible encoding, without enumerating column pairs."""
    from ..tools.python_context import eligible
    from ..tools.calculation import numeric_frame
    import numpy as np

    targets = {}
    fields = {}
    valid = None
    for ref, rec in current.items():
        report = rec["report"]
        for desc in descriptors(rec):
            view = desc["view"]
            try:
                points = design(rec, ref, view, Design(style="table"))["points"]
            except ValueError:
                continue
            styles = ["table", "bar", "dot"]
            if desc["time_axis"] and len(points) > 1:
                styles.append("line")
            for style in styles:
                targets[f"{ref}/{view}/{style}"] = (ref, view, style)
        if work.trained or report["task"] not in ("profile", "python"):
            continue
        if valid is None:
            valid = []
            for i in eligible(work.df, work.roles):
                try:
                    col = numeric_frame(work.df,work.roles,[i]).iloc[:,0]
                    col = col.replace([np.inf,-np.inf],np.nan).dropna()
                    if col.nunique() > 1:
                        valid.append(i)
                except (ValueError, TypeError, OverflowError):
                    continue
        ids = [i for i in valid if i in report.get("columns",valid)]
        width = min(len(ids), 150000 // max(1,len(work.df)))
        if width:
            fields[ref] = ids
            for style in (["histogram"] if width == 1 else ["histogram","scatter","heatmap"]):
                targets[f"{ref}/fields/{style}"] = (ref,"fields",style)
    return targets, fields


def chart_schema(work, current, context):
    from pydantic import create_model
    targets, fields = chart_options(work, current)
    if not targets:
        return None
    context["visual"] = {"field_ids":fields,
        "usage":"ref 直接复制候选字符串。仅 fields 用 columns，histogram 一列、scatter 两列、heatmap 多列。其他候选无需列。Python 自定义统计用 RunPython 返回同量纲指标后选 items。"}
    args = dict(ref=(Literal[tuple(targets)], ...),
                title=(str,Field("",max_length=60)), rationale=(str,Field("",max_length=160)),
                order=(Literal["source","ascending","descending"],"source"))
    if fields:
        ids = tuple(sorted({i for group in fields.values() for i in group}))
        args.update(columns=(list[Literal[ids]], Field(default_factory=list,max_length=8)),
                    bins=(int,Field(12,ge=2,le=50)),method=(Literal["pearson","spearman"],"pearson"))
    return create_model("BuildVisualization", __config__=ConfigDict(extra="forbid",strict=True),
                        __doc__="从当前证据选择可绘制的 ref，说明图表能回答的问题。字段图与时间线使用 source。", **args)


def chart_args(work, args):
    target = args["ref"]
    try:
        ref = int(target.split("/",1)[0])
        rec = work.get(ref)
    except (ValueError,IndexError):
        raise ValueError("请使用当前图表候选") from None
    if rec["preparation"] != work.preparation:
        raise ValueError("图表证据版本已变更")
    options, fields = chart_options(work,{ref:rec})
    if target not in options:
        raise ValueError("该图表不适用于当前证据，请重新选择候选")
    _,view,style = options[target]
    plan = Design.model_validate({**{k:v for k,v in args.items() if k!="ref"},"style":style})
    if view=="fields" and not set(plan.columns).issubset(fields[ref]):
        raise ValueError("请使用该证据的 field_ids")
    return dict(ref=ref,view="auto" if view=="fields" else view,plan=plan)
