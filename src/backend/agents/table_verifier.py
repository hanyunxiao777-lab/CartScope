"""Extract user constraints independently of tool results and check local evidence."""

import math
from typing import Annotated, Literal

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict, Field, create_model

from .prompts import REQUIREMENTS
from ..agents import context
from ..analysis.discovery import AFTER


class Predicate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    column: int = Field(ge=0)
    comparison: Literal["eq", "ne", "lt", "le", "gt", "ge"]
    value: float


class Metric(BaseModel):
    """在本轮基表独立复算的数值指标。where 各条件取交集，share 分母为全表行数。"""
    model_config = ConfigDict(extra="forbid", strict=True)
    label: str = Field(min_length=1, max_length=48)
    op: Literal["count", "share", "sum", "mean", "min", "max", "quantile"]
    column: int = Field(-1, ge=-1)
    q: float | None = Field(None, ge=0, le=1)
    where: list[Predicate] = Field(default_factory=list, max_length=6)

    def compute(self, frame, roles):
        from ..datasets.tables import numeric

        def values(i):
            if not 0 <= i < len(roles) or roles[i] not in ("数值", "金额"):
                raise ValueError("指标需引用基表可用数值列")
            return numeric(frame.iloc[:, i])

        if not len(frame):
            raise ValueError("基表为空")
        mask = None
        for clause in self.where:
            series = values(clause.column)
            valid = series.notna() & getattr(series, clause.comparison)(clause.value)
            mask = valid if mask is None else mask & valid
        n = len(frame) if mask is None else int(mask.sum())
        if self.op in ("count", "share"):
            return n if self.op == "count" else n / len(frame)
        series = values(self.column)
        if mask is not None:
            series = series[mask]
        series = series.dropna()
        if series.empty or (self.op == "quantile" and self.q is None):
            raise ValueError("缺少有效样本或分位参数")
        v = float(series.quantile(self.q) if self.op == "quantile" else getattr(series, self.op)())
        if not math.isfinite(v):
            raise ValueError("指标非有限值")
        return v


class Requirements(BaseModel):
    """记录本轮用户的主任务和明确约束。字段均使用从0开始的列号。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    task: Literal[
        "aggregate",
        "classification",
        "regression",
        "cluster",
        "stats",
        "profile",
        "features",
        "exploration",
        "unknown",
        "python",
    ]
    objectives: list[Annotated[str, Field(min_length=1, max_length=160)]] = Field(
        default_factory=list, max_length=8,
        description="按依赖顺序拆分为可分别验收的专业子目标。单一问题只填一项，不指定工具或算法。")

    chart_views: list[Literal["comparison","importance","diagnostic","error_distribution","items"]] = Field(
        default_factory=list, max_length=5,
        description="用户明确要画的图。模型比较 comparison，误差分布 error_distribution，模型诊断 diagnostic，特征重要性 importance，计算指标 items。未要求则留空。")
    constraints: list[Annotated[str, Field(min_length=1, max_length=120)]] = Field(
        default_factory=list, max_length=12, description="逐字摘录用户指定的范围、阈值、分组、方法或对照条件，不推测")
    metrics_only: bool = Field(False, description="仅当 metrics 完整表达所有目标、只需这些数值且没有指定工具、图表、解释或额外验证时为 true")
    dependencies: list[list[int]] = Field(default_factory=list, max_length=20,
        description="可选目标依赖边，每项为[前置目标序号,后续目标序号]，从1开始，前者较小。独立目标无依赖。")
    compare_fields: list[str] = Field(default_factory=list, max_length=6,
        description="用户要求验证预测增益的原始字段名，不含关联前缀；此类任务按预测目标选择分类或回归，features 只用于特征预览")
    suggestion_ids: list[int] = Field(
        default_factory=list,
        max_length=3,
        description="用户明确选取的 previous_suggestions 序号，从1开始。无关或未指定留空",
    )
    checks: list[Annotated[str, Field(min_length=1, max_length=160)]] = Field(
        default_factory=list,
        max_length=5,
        description="仅对复杂分析提取需分别验证的条件或对照，包括指定控制变量。每项一句，不添加用户未要求的目标",
    )
    target: int = Field(-1, ge=-1, description="训练标签或明确指定的统计目标列；描述性计算的输入写入指标，不能推测为预测标签")
    positive: str = Field("", max_length=80, description="仅抄录明确指定的正类值")
    split_mode: Literal["auto", "default", "time", "entity"] = Field(
        "auto",
        description="明确默认切分用default，按时间切分用time，按实体隔离用entity",
    )
    split_field: int = Field(-1, ge=-1, description="切分列编号，不能排除")
    keep_all: bool = Field(False, description="要求保留所有可用预测字段")
    join_keys: list[int] = Field(default_factory=list, max_length=16, description="仅用作关联的主表列号，不作为预测特征，不得与目标、禁用列重叠")
    exclude: list[int] = Field(default_factory=list, max_length=128, description="完全禁止访问的列号，包括关联操作；仅禁止入模的键不填此项")
    nominal_indices: list[int] = Field(
        default_factory=list,
        max_length=128,
        description="列目录中明确表示无序类别的数字编码列号。排除算术组合但仍可预测。不要包含次数、时长、金额、比例。",
    )
    feature_mode: Literal["auto", "single", "batch"] = Field(
        "auto",
        description="明确要求逐个单特征对照填single，组合搜索、多特征联合或成组消融填batch",
    )
    feature_ablation: bool = Field(
        False, description="用户明确要求消融或构造新特征并进行对照验证"
    )
    priority: Literal["robust", "precision", "contacts", "profit", "coverage"] = Field(
        "robust",
        description="有召回下限时按用户主目标排序。强调跨期保障用robust，最大化查准率或减少误报用precision，最少触达用contacts，明确单位收益成本并要求净收益用profit，优先提高召回用coverage。",
    )
    unit_reward: float | None = Field(None, gt=0, le=1e8)
    unit_cost: float | None = Field(None, ge=0, le=1e8)
    unit_miss: float | None = Field(None, ge=0, le=1e8)
    min_recall: float | None = Field(None, gt=0, le=1)
    budget: float | None = Field(None, gt=0, le=100)
    objective: Literal[
        "precision", "recall", "profit", "pareto", "accuracy", "rmse", "default"
    ] = "default"
    group: int = Field(-1, ge=-1)
    op: Literal["sum", "count", "mean"] | None = None
    metrics: list[Metric] = Field(default_factory=list, max_length=12,
        description="仅单表无分组且能完整表达的数值需求，逐项给出指标及原表列号。条件写入where，share返回0到1，quantile指定q。复杂分析留空。")
    fallback_stats: bool = False


def locked_params(req, params):
    result = params.copy()
    if req.task == "cluster":
        result.update(task="cluster", target=-1, positive="")
    if req.task in ("classification", "regression"):
        if req.target >= 0:
            result["target"] = req.target
        if req.positive:
            result["positive"] = req.positive
        if req.split_mode != "auto":
            result.update(time=-1, entity=-1)
            if req.split_mode != "default":
                result[req.split_mode] = req.split_field
    return result


# Require an explicit routing decision only at inference. Stored records still
# deserialize through Requirements with their original defaults.
RoutingRequest = create_model(
    "Requirements", __base__=Requirements,
    objectives=(list[Annotated[str, Field(min_length=1, max_length=160)]],
                Field(min_length=1, max_length=8, description=Requirements.model_fields["objectives"].description)),
)


def extract(model, body, cfg, usage, team=None):
    messages = [
        SystemMessage(
            content=REQUIREMENTS
        ),
        HumanMessage(content=context.encode(body)),
    ]
    from ..agents.harness import Limits, invoke_tools
    from ..agents import tool_protocol
    from pydantic import ValidationError

    limits = team.limits if team else Limits.for_config(cfg)
    for attempt in range(1 + limits.corrections):
        inputs, stats = context.fit(messages, [RoutingRequest], cfg.context_budget)
        try:
            msg = invoke_tools(model, [RoutingRequest], inputs, stats, usage, "understanding",
                               min(cfg.timeout, cfg.tool_timeout), getattr(cfg, "using_local", False))
            args = tool_protocol.read_call(msg, [RoutingRequest])["args"]
            req = RoutingRequest.model_validate(args)
            # An optional quote must never overwrite the original request or abort parsing.
            question = body.get("question", "")
            req.constraints = list(dict.fromkeys(x.strip() for x in req.constraints
                                                  if x.strip() and x.strip() in question))
            overlap = set(req.join_keys).intersection(req.exclude)
            if overlap or req.target in req.join_keys or (req.keep_all and req.exclude):
                raise tool_protocol.ProtocolError(
                    "field_conflict",
                    f"关联键 {req.join_keys}、禁用列 {req.exclude}、目标 {req.target} 用途冲突。"
                    "按原始授权重新区分。完全禁用的列不可关联；仅禁止入模的关联键只填 join_keys；keep_all 与禁用互斥。")
            if any(len(edge) != 2 or not 1 <= edge[0] < edge[1] <= len(req.objectives)
                   for edge in req.dependencies) or not all(x.strip() for x in req.objectives):
                raise tool_protocol.ProtocolError("invalid_goal", "请核对目标文本和依赖序号")
            if req.metrics_only and (not req.metrics or req.task != "aggregate" or req.group >= 0 or req.checks):
                raise tool_protocol.ProtocolError("invalid_goal", "仅纯数值聚合可设 metrics_only")
            break
        except (ValidationError, tool_protocol.ProtocolError) as exc:
            issue = tool_protocol.feedback(exc, [RoutingRequest])
            event = team.recover("Requirements", issue["code"], handoff=True) if team else {}
            if attempt >= limits.corrections or event.get("action") in ("replan", "stop"):
                raise ValueError("需求解析失败：" + issue["code"]) from None
            if team:
                team.budget.usage["corrections"] += 1
            messages[2:] = [HumanMessage(content=context.encode(dict(
                correction=issue, attempt=attempt+1, instruction="重新提交完整的 Requirements 参数")))]
    if team:
        team.recover("Requirements", evidence="validated_requirements")
    req.objectives = [x.strip() for x in req.objectives]
    if req.min_recall is not None and req.budget == 100:
        req = req.model_copy(update={"budget": None})
    return req


MODEL_TASKS = frozenset(("classification", "regression", "cluster"))


def delivery_issues(gaps, goals, coverage, reason):
    """Explain only outstanding work, using the same review as final acceptance."""
    if not reason and not gaps:
        return []
    reviewed = {g["objective"]: g for g in goals if g["state"] != "supported"}
    unmet = {c["goal"]: c.get("basis") for c in coverage if not c["ref"]}
    pending = {g["id"]: g["objective"] for g in reviewed.values()}
    issues = []
    for name in dict.fromkeys(gaps or ["整体验收"]):
        goal = reviewed.get(name, {})
        deps = [pending[i] for i in goal.get("dependencies", []) if i in pending]
        why = goal.get("basis") or unmet.get(name) or reason or "当前结果缺少对应证据。"
        if deps:
            why = "前置目标尚未完成：" + "、".join(deps)
            action = "先补充「" + deps[0] + "」的结果，再继续这一项。"
        elif goal.get("refs"):
            action = "沿用结果 " + "、".join("#" + str(i) for i in goal["refs"]) + "，仅补充上述缺口。"
        elif name == "整体验收":
            action = "核对已交付内容，单独追问尚未回答的部分。"
        else:
            action = "单独追问这一项，并明确要使用的字段和分析范围。"
        issues.append(dict(goal=name, reason=why, next_step=action))
    return issues


def acceptance(req):
    """Describe admissible evidence before delegation, independent of the producing role."""
    kinds = [req.task]
    if req.task in ("unknown", "exploration"):
        kinds = []
    if req.metrics and req.task in ("python", "aggregate") and req.group == -1:
        kinds = ["aggregate", "python"]
    return dict(kinds=kinds, evaluated_model=req.task in MODEL_TASKS,
                audited_metrics=bool(req.metrics and req.task in ("python", "aggregate") and req.group == -1),
                fallback_stats=req.fallback_stats)


def matches(req, report):
    contract = acceptance(req)
    return (not contract["kinds"] or report["task"] in contract["kinds"]
            or (contract["fallback_stats"] and report["task"] == "stats"
                and report.get("fallback_from") == req.task))


def verify(req, record, columns):
    report = record["report"]
    task = report["task"]
    opts = record["options"]
    gaps = []
    if (
        task == "python"
        and req.target >= 0
        and req.target not in report.get("columns", [])
    ):
        gaps.append("自定义计算未使用指定输入列")
    checked = False
    if acceptance(req)["audited_metrics"]:
        audit = record.get("metric_audit", {})
        checked = (task in ("aggregate", "python") and audit.get("verified") is True
                   and audit.get("contract") == [m.model_dump() for m in req.metrics])
        if not checked:
            gaps.append(audit.get("error", "指标缺少独立复算证据"))
    if not matches(req, report):
        gaps.append("缺少主成果 " + req.task + "，当前为辅助证据 " + task)
    if checked:
        if req.op and not any(m.op == req.op for m in req.metrics):
            gaps.append("缺少指定聚合操作")
        if req.target >= 0 and not any(m.column == req.target or any(
                c.column == req.target for c in m.where) for m in req.metrics):
            gaps.append("指标未使用要求的基表列")
    if (
        req.target >= 0
        and task not in ("aggregate", "cluster", "python")
        and opts.get("target") != req.target
    ):
        gaps.append(f"目标应为列{req.target}")
    if task == "aggregate" and not checked:
        if req.group >= 0 and opts.get("group") != req.group:
            gaps.append(f"分组应为列{req.group}")
        if req.op and opts.get("op") != req.op:
            gaps.append("聚合方式应为" + req.op)
        if (
            req.target >= 0
            and opts.get("op") != "count"
            and opts.get("metric") != req.target
        ):
            gaps.append("聚合指标列不符")
    if task in ("classification", "regression", "cluster"):
        if any(
            not isinstance(report.get(k), (int, float)) or not math.isfinite(report[k])
            for k in ("validation", "score")
        ):
            gaps.append("缺少有效验证或测试指标")
        features = set(report.get("features", []))
        if any(
            c in features
            and (i == opts.get("target") or AFTER.search(c) or i in req.exclude)
            for i, c in enumerate(columns)
        ):
            gaps.append("特征包含目标、事后字段或排除列")
    if (
        req.min_recall is not None
        and report.get("recall_constraint", {}).get("floor") != req.min_recall
    ):
        gaps.append("未执行指定召回率约束")
    if req.budget is not None and task != "stats":
        decision = report.get("decision") or {}
        selected = decision.get("actual", {}).get("selected")
        sizes = report.get("sizes", [])
        if (
            decision.get("budget") != req.budget
            or selected is None
            or not sizes
            or selected > sizes[-1] * req.budget / 100
        ):
            gaps.append("预算或实际选取数量不符")
    if (
        req.min_recall is None
        and req.objective != "default"
        and task != "stats"
        and opts.get("objective") != req.objective
    ):
        gaps.append("优化目标应为" + req.objective)
    if task == "stats":
        stats = report.get("stats", {})
        if req.target >= 0 and stats.get("target") != columns[req.target]:
            gaps.append("未对指定目标执行统计检验")
        elif req.target >= 0 and not stats.get("test"):
            gaps.append("缺少统计留出样本")
    if task in ("stats", "classification", "regression", "cluster", "features"):
        if not set(req.exclude).issubset(record["preparation"].get("exclude", [])):
            gaps.append("排除列未在分析前生效")
    if task in ("classification", "regression", "cluster"):
        contrast = (report.get("field_contrast") or {}).get("trials")
        trials = [t["added"] for t in contrast or [] if isinstance(t.get("added"), list)
                  and isinstance(t.get("validation"), (int, float)) and math.isfinite(t["validation"])]
        individual = [cols[0] for cols in trials if len(cols) == 1]
        if req.compare_fields and ([] not in trials or any(
                sum(c.endswith(field) for c in individual) != 1 for field in req.compare_fields)):
            gaps.append("缺少指定字段的同口径对照：" + "、".join(req.compare_fields))
        elif (req.feature_ablation or req.feature_mode != "auto") and not contrast and not (report.get("search") or {}).get("ablations"):
            gaps.append("尚无有效特征对照")
    return gaps
