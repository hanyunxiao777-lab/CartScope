"""Fit a derived view against an immutable, pre-transform split."""

import pandas as pd

from ..modeling import adaptive
from ..analysis.discovery import AFTER, SENSITIVE
from ..datasets.recipe import Transform, numeric, transform


def training_view(work, opt, task):
    lab = work.lab
    raw = lab.frames[0][0]
    if task not in ("classification", "regression", "cluster"):
        raise ValueError("请先选择建模任务")
    if (
        not raw.index.equals(work.df.index)
        or list(raw) != list(work.df)[: len(raw.columns)]
    ):
        raise ValueError("派生表改变了样本粒度或原始列，请切回 V0 并只追加特征")
    for i in (opt.target, opt.entity, opt.time, opt.history, opt.rank_group):
        if i >= len(raw.columns):
            raise ValueError("目标和切分字段必须来自原始主表")
    if opt.time >= 0 and AFTER.search(raw.columns[opt.time]):
        raise ValueError("切分时间疑似事后字段，请核实预测时点")
    base_opt = opt.model_copy(update={"roles": opt.roles[: len(raw.columns)]})
    y = raw.iloc[:, opt.target] if opt.target >= 0 else pd.Series(1, index=raw.index)
    if task == "regression":
        y = adaptive.numeric(y)
    parts, method = adaptive.partition(raw, base_opt, y)
    fit = parts[0]
    if not len(fit):
        raise ValueError("训练分区为空")
    target = raw.columns[opt.target] if opt.target >= 0 else None
    blocked = {c for c, r in zip(work.df, opt.roles) if r == "忽略" or AFTER.search(c)}
    blocked.add(target)
    tables = lab.frames[0].copy()
    fitted = []
    static = False
    numeric_outputs = set()
    for spec in lab.logs[lab.current]["steps"]:
        step = Transform.model_validate(spec)
        x, y, out = step.x, step.y, step.out
        if step.source:
            if not work.static_lookup:
                raise ValueError(
                    "辅表未确认在预测前可用，请使用原表或由用户确认静态辅表"
                )
            static = True
            if any(AFTER.search(c) or c == target for c in tables[step.source]):
                raise ValueError("辅表包含同名目标或事后信息，不能用于训练")
            if step.op == "join" and blocked.intersection([x, *step.by]):
                raise ValueError("禁止使用目标或事后字段关联")
            transform(tables, step)
            continue
        if step.op == "fill":
            before = tables[0][x].astype("string")
            transform(tables, step)
            if not before.equals(tables[0][x].astype("string")):
                raise ValueError("填充改变了数据，请保留缺失值并在训练分区处理")
            continue
        if step.op not in {
            "add",
            "difference",
            "product",
            "ratio",
            "month",
            "group_delta",
            "group_share",
        }:
            raise ValueError(
                "该步骤不能保证样本隔离，请切回 V0 后用逐行派生或训练组统计"
            )
        if any(c in blocked or SENSITIVE.search(c) for c in (x, *step.by, y) if c):
            raise ValueError("派生依赖标签、标识、排除列或事后信息，请更换输入")
        if step.op != "month":
            numeric_outputs.add(out)
        if step.op not in {"group_delta", "group_share"}:
            transform(tables, step)
            continue
        df = tables[0]
        values = numeric(df[y])
        keys = [x, *step.by]
        grouped = values.loc[fit].groupby([df.loc[fit, c] for c in keys], sort=False, observed=True)
        means = step.op == "group_delta"
        lookup = grouped.mean() if means else grouped.sum(min_count=1)
        index = pd.MultiIndex.from_frame(df[keys]) if step.by else pd.Index(df[x])
        reference = lookup.reindex(index).set_axis(df.index)
        result = (
            values - reference if means else values / reference.where(reference.ne(0))
        )
        tables[0] = df.assign(**{out: result})
        fitted.append(
            dict(
                column=out,
                operation=step.op,
                groups=len(lookup),
                unseen=int((~index.isin(lookup.index)).sum()),
            )
        )
    safe = tables[0].astype("string")
    if not safe.columns.equals(work.df.columns) or not safe.index.equals(raw.index):
        raise ValueError("训练重放后的样本或列不一致")
    from ..datasets.tables import describe

    roles = list(opt.roles)
    for i, c in enumerate(safe):
        if i >= len(raw.columns) and roles[i] != "忽略":
            roles[i] = (
                "数值"
                if c in numeric_outputs
                else describe(c, safe.loc[fit, c])["role"]
            )
    proof = dict(
        frame=lab.current,
        fit_rows=len(fit),
        fitted=fitted,
        static_lookup=static,
        split_before_transform=True,
    )
    return safe, opt.model_copy(update={"roles": roles}), (parts, method), proof
