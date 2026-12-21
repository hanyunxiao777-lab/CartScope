"""Natural-language tools over one immutable table. Only summaries leave the worker."""

import time
from typing import Literal
from pydantic import create_model

from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
from openai import APITimeoutError
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..agents.prompts import PROMPT
from ..modeling import adaptive
from ..agents.harness import Limits
from .registry import ToolRegistry
from ..agents import autonomous, context, table_agent
from ..datasets import table_sessions
from ..agents.context import (
    table_history as history,
    planning_memory,
    focus_suggestions,
)
from ..agents import table_verifier as verifier, tool_protocol
from ..config import api_key
from ..datasets.frame_lab import TransformFrame, FrameLab, clean, selection
from ..tools.calculation import RunPython, SandboxError
from ..reports.visual_design import Design, design, series, descriptors
from ..agents.thinking_time import elapsed
from ..agents.experiment_agent import Planner
from ..agents.tool_outputs import Failure, observation
from ..analysis.discovery import PRIVATE, SENSITIVE, YES
from ..store import digest, table_checkpoints

class UnsupportedRequest(Exception):
    pass


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ProfileDataset(Action):
    """读取本次文件的规模、角色和缺失概况。"""


class InspectDataQuality(Action):
    """检查重复、缺失、常量列和实体唯一性。"""


class PrepareDataset(Action):
    """构造工作副本。仅在确认重复记录无业务含义时去重，排除指定列。"""

    exclude: list[int] = Field(default_factory=list, max_length=128)
    categorical: list[int] = Field(
        default_factory=list,
        max_length=128,
        description="语义为类别的数字编码列，例如活动批次",
    )
    deduplicate: bool = False


class Aggregate(Action):
    """按类别、数值区间或日期聚合。连续列分组提供递增 cuts，默认右闭，二元数值平均值即正例占比。op=metrics 一次计算 requirements.metrics 的全部基表指标，保留总体与条件，不修改表。"""

    op: Literal["sum", "mean", "count", "metrics"]
    metric: int = -1
    group: int = -1
    period: Literal["day", "month", "category"] = "category"
    cuts: list[float] = Field(default_factory=list,max_length=32)
    right_closed: bool = True


class Analysis(Action):
    target: int = -1
    positive: str = Field("", max_length=80)
    time: int = -1
    entity: int = -1
    history: int = -1
    task: Literal["auto", "classification", "regression", "cluster", "stats"] = "auto"


class InferAnalysisTask(Analysis):
    """检查指定目标和切分方案能否用于分类、回归、分群或统计。"""


class StatisticalAnalysis(Analysis):
    """统计画像、关联及分组规律的发现和留出复验。"""


class GenerateFeatures(Analysis):
    """在完成关联后锁定训练分区，拟合特征，开放训练子集给 Python；此后不可变更切分或原表。"""


class TrainModels(Analysis):
    """按目标执行一次建模，含特征工程、模型对照、留出评估、解释与预算决策。"""

    deep: bool = False
    min_recall: float | None = Field(None, gt=0, le=1)
    objective: Literal[
        "precision", "default", "recall", "profit", "accuracy", "rmse", "pareto"
    ] = "default"
    strategy: Literal["off", "rank", "stack", "both"] = "off"
    rank_group: int = -1
    budget: float = 20
    tolerance: float = 1
    reward: float = 10
    cost: float = 3
    miss: float = 0


class Reference(Action):
    ref: int = Field(ge=1)


class EvaluateModels(Reference):
    """读取本轮模型验证对照及选定指标。"""


class EvaluateFeatures(Reference):
    """读取本轮已训练模型的特征消融记录与保留情况。"""


class ExplainModel(Reference):
    """查看已有模型的特征重要性。"""


class OptimizeDecision(TrainModels):
    """按业务成本或预算目标建模，锁定阈值或帕累托配额，仅限二分类。"""

    objective: Literal["recall", "profit", "pareto", "accuracy"]
    deep: bool = True


class BuildVisualization(Reference):
    """依据问题与结果选择序列和呈现方案。用 plan 指定形式、排序、标题和设计理由。无需填数值。"""

    view: Literal[
        "auto",
        "comparison",
        "importance",
        "diagnostic",
        "error_distribution",
        "items",
        "stats0",
        "stats1",
        "stats2",
        "stats3",
        "stats4",
    ] = "auto"
    plan: Design = Field(default_factory=Design)


class ValueReview(Action):
    decision: Literal["submit"] = "submit"
    finding: str = Field(
        min_length=1,
        max_length=180,
        description="主要发现及对用户问题的意义，避免复述工具",
    )
    alternatives: str = Field(
        min_length=1, max_length=180, description="替代解释、反例或证据局限"
    )
    reason: str = Field(
        min_length=1, max_length=180, description="说明本轮结论边界和停止理由"
    )
    refs: list[int] = Field(
        default_factory=list, max_length=8, description="支撑发现的其他结果编号"
    )


class CheckResult(Action):
    ref: int = Field(ge=0, description="本轮同版本证据编号，未验证填0")
    basis: str = Field(
        min_length=1,
        max_length=500,
        description="用一句话说明计算口径或缺口。数值由 ref 引用，不要复述原始表格。",
    )


def repair_coverage(args):
    """Shorten only excessive prose, retain references and revalidate the entire payload."""
    rows = args.get("coverage")
    if not isinstance(rows, list):
        return args
    repaired = []
    for row in rows:
        if isinstance(row, dict) and isinstance(row.get("basis"), str) and len(row["basis"]) > 500:
            text = row["basis"]
            row = dict(row, basis=text[:300] + "…（中间省略）…" + text[-180:])
        repaired.append(row)
    return dict(args, coverage=repaired)


def check_results(work, results):
    checks = work.req.checks
    if len(results) != len(checks):
        raise ValueError(
            "按 requirements.checks 顺序逐项填写 coverage，无法验证填 ref=0 并说明缺口"
        )
    rows = []
    for goal, result in zip(checks, results):
        if result.ref and work.get(result.ref)["preparation"] != work.preparation:
            raise ValueError("核验结果必须引用当前数据版本")
        rows.append(dict(goal=goal, **result.model_dump()))
    return rows


class GenerateReport(Reference):
    """选择主结果编号。可通过 plan 指定首图形式、标题、排序和选择理由，数值来自证据。"""

    coverage: list[CheckResult] = Field(
        default_factory=list,
        max_length=5,
        description="依 requirements.checks 顺序逐项提供证据或缺口",
    )

    plan: Design | None = None
    review: ValueReview | None = None


class AskUser(autonomous.AskUser):
    """仅当外部业务事实或用户授权缺失且无法继续时提问。技术选型、执行失败和工具限制交由团队处理。"""

    decision: Literal["business", "permission", "technical"] = Field(
        description="只有用户掌握的业务事实用 business，需明确授权用 permission，可由数据与验证决定的用 technical")
    missing_fact: str = Field(min_length=1, max_length=120, description="数据与原问题均无法确定的事实")
    impact: str = Field(min_length=1, max_length=160, description="不同回答如何改变业务目标或权限，而非技术步骤")

    def check_blocker(self):
        if self.decision == "technical":
            raise ValueError("技术选择由专业角色基于数据验证。委派剩余目标或交付现有证据。")
        if not self.missing_fact.strip() or not self.impact.strip() or self.missing_fact.strip() == self.impact.strip():
            raise ValueError("请分开说明业务信息缺口和对结论的影响")

Unsupported = autonomous.Unsupported


def always(work):
    return True


def unlocked(work):
    return not work.trained


def supported(tool):
    return lambda w: any(
        r["preparation"] == w.preparation and w.supports(tool, r["report"])
        for r in w.records
    )


REGISTRY = ToolRegistry(
    {
        ProfileDataset: ("_profile", always),
        InspectDataQuality: ("_profile", always),
        PrepareDataset: ("_prepare", lambda w: unlocked(w) and not w.lab and not w.sealed_split),
        TransformFrame: ("_transform", lambda w: unlocked(w) and not w.req.keep_all and not w.sealed_split),
        Aggregate: ("_aggregate", always),
        RunPython: ("_python", lambda w: w.can_compute()),
        InferAnalysisTask: ("_analysis", unlocked),
        StatisticalAnalysis: ("_analysis", always),
        GenerateFeatures: ("_analysis", unlocked),
        TrainModels: ("_analysis", unlocked),
        EvaluateModels: ("_reference", supported(EvaluateModels)),
        EvaluateFeatures: ("_reference", supported(EvaluateFeatures)),
        ExplainModel: ("_reference", supported(ExplainModel)),
        OptimizeDecision: ("_analysis", unlocked),
        BuildVisualization: ("_reference", supported(BuildVisualization)),
        GenerateReport: (None, supported(GenerateReport)),
        AskUser: (None, unlocked),
        Unsupported: (None, always),
    }
)
TOOLS = REGISTRY.schemas


def computation_key(work, action):
    """Canonicalize only equivalent inputs, scoped to the active revision."""
    import ast
    from .python_context import resolve_columns

    params = action.model_dump()
    if isinstance(action, TransformFrame):
        params.pop("purpose", None)
        if action.base is None:
            params["base"] = work.lab.current if work.lab else 0
    elif isinstance(action, Aggregate) and action.op == "count":
        params["metric"] = -1
    elif isinstance(action, RunPython):
        view = work.python_view(action.scope)
        try:
            params.pop("purpose", None)
            params["columns"] = resolve_columns(view.df, view.roles, action.columns)
            params["code"] = ast.dump(ast.parse(action.code), include_attributes=False)
        except (ValueError, SyntaxError, RecursionError):
            return action.model_dump()
    return params


def evidence_review(work):
    """Expose evidence coverage, not a prescribed sequence of methods."""
    seen = []
    for ref, record in enumerate(work.records, 1):
        if record["preparation"] != work.preparation:
            continue
        report = record["report"]
        task = report["task"]
        if task == "aggregate":
            opts = record["options"]
            detail = {
                k: opts[k] for k in ("group", "metric", "period", "op") if k in opts
            }
            detail.update(used=report.get("used"), groups=report.get("groups"))
        elif task == "python":
            detail = {"columns": report["columns"], "metrics": len(report["items"])}
        elif task == "stats":
            detail = {
                "replicated": sum(
                    bool(link.get("stable"))
                    for link in report["stats"].get("links", [])
                )
            }
        else:
            detail = {}
        seen.append([ref, task, detail])
    return {
        "current_refs": seen[-16:],
        "count": len(seen),
        "failed": sum(bool(t.get("feedback")) for t in work.trace),
        "repeated": sum(bool(t.get("repeat")) for t in work.trace),
    }


def completion_status(work):
    """Expose verified candidates without treating a successful call as goal completion."""
    ready, gaps = [], {}
    for ref, record in enumerate(work.records, 1):
        if record["preparation"] != work.preparation:
            continue
        problems = verifier.verify(work.req, record, list(work.df.columns))
        if problems:
            gaps[ref] = problems[:3]
        else:
            ready.append(ref)
    contract = verifier.acceptance(work.req)
    sources = {"aggregate": "Aggregate", "stats": "StatisticalAnalysis", "python": "RunPython",
               "features": "GenerateFeatures", "profile": "ProfileDataset"}
    contract["producers"] = ["TrainModels" if k in verifier.MODEL_TASKS else sources[k]
                             for k in contract["kinds"]]
    return dict(contract=contract, primary_candidates=ready, gaps=gaps, checks=work.req.checks,
                objectives=work.req.objectives, charts=[chart["ref"] for chart in work.charts if chart["ref"] in ready or chart["ref"] in gaps])


def planning_tools(work, tools, body):
    """Publish a revision-specific schema. Execution always rechecks canonical tools."""
    context_data = {}
    body["tool_context"] = context_data
    numbers = [i for i, r in enumerate(work.roles) if r in ("数值", "金额")]
    groups = [i for i, r in enumerate(work.roles) if r in ("类别", "时间")]
    current = {
        i: r
        for i, r in enumerate(work.records, 1)
        if r["preparation"] == work.preparation
    }
    result = []
    for tool in tools:
        fields = {}
        if tool is TrainModels and work.req.task == "cluster":
            # Unsupervised training has no label, ranking or marketing parameters.
            result.append(create_model("TrainModels", __config__=ConfigDict(extra="forbid"),
                __doc__="在当前表训练并验证聚类模型，使用全部可用特征，无需目标列。默认自动切分。",
                task=(Literal["cluster"], "cluster"), time=(int, -1), entity=(int, -1)))
            continue
        if tool is Aggregate:
            dates = [i for i in groups if work.roles[i] == "时间"]
            context_data["aggregate"] = {
                "time_groups": dates, "interval_groups": numbers,
                "period": "时间列用 day/month，其他用 category。count 可省略 metric；-1 不分组。",
            }
            fields.update(
                group=(Literal[tuple([-1] + groups + numbers)], -1),
                metric=(Literal[tuple([-1] + numbers)], -1),
            )
            if not dates:
                fields["period"] = (Literal["category"], "category")
            ops = ["count", "sum", "mean"] if numbers else ["count"]
            if (work.req.metrics and work.req.task in ("python", "aggregate") and not work.trained
                    and (not work.lab or not work.lab.current) and work.req.group < 0
                    and not work.preparation.get("deduplicate")):
                ops.append("metrics")
            fields["op"] = (Literal[tuple(ops)], ...)
        elif tool is RunPython:
            scopes = ["auto"]
            if work.training_view is not None:
                scopes.append("training")
            if work.validation_frame is not None:
                scopes.append("validation_summary")
            if work.population_view is not None:
                scopes.append("population")
            fields["scope"] = (Literal[tuple(scopes)], "auto")
            py = body["python_context"]
            choices = list(py["fields"])
            if "validation_fields" in py:
                choices.extend(py["validation_fields"])
            cap = min(len(choices), py["max_columns"])
            if not cap:
                continue
            # Both positional IDs and exact names are valid; avoid duplicating wide schemas.
            allowed = tuple(r[0] for r in choices) + tuple(r[1] for r in choices)
            column = Literal[allowed] if len(choices) <= 64 else int | str
            fields["columns"] = (
                list[column],
                Field(
                    min_length=1,
                    max_length=cap,
                    description="不重复。df 只含所选列，按名称访问；位置用 .iloc，结果写入 result。",
                ),
            )
        elif issubclass(tool, Reference):
            refs = [i for i, r in current.items() if work.supports(tool, r["report"])]
            if not refs:
                continue
            fields["ref"] = (Literal[tuple(refs)], ...)
            if tool is BuildVisualization:
                from ..reports.visual_design import chart_schema

                schema = chart_schema(work, {i: current[i] for i in refs}, context_data)
                if schema:
                    result.append(schema)
                continue
            checks = getattr(getattr(work, "req", None), "checks", [])
            if tool is GenerateReport:
                candidates = completion_status(work)["primary_candidates"]
                if not candidates and work.req.task not in ("unknown", "exploration"):
                    continue
                if candidates:
                    fields["ref"] = (Literal[tuple(candidates)], ...)
                if checks:
                    evidence = create_model("CheckEvidence", __base__=CheckResult,
                        ref=(Literal[tuple([0, *refs])], ...))
                    fields["coverage"] = (list[evidence], Field(
                        min_length=len(checks), max_length=len(checks),
                        description="按顺序核验，缺证据填0：" + context.encode(checks)))
                if work.req.task == "exploration":
                    fields["review"] = (ValueReview, ...)
                result.append(create_model("GenerateReport",
                    __config__=ConfigDict(extra="forbid", strict=True),
                    __doc__="引用已有主结果提交报告。只填列出的字段。", **fields))
                continue
        if fields:
            tool = create_model(
                tool.__name__, __base__=tool, __doc__=tool.__doc__, **fields
            )
        result.append(tool)
    return result


def catalog(info):
    columns = []
    for i, f in enumerate(info["fields"]):
        name = f["name"]
        if f["role"] in ("忽略", "空列"):
            continue
        if PRIVATE.search(name) or SENSITIVE.search(name):
            name = "标识或敏感列" + str(i)
        entry = {
            "i": i,
            "name": name,
            "role": f["role"],
            "unique": f["unique"],
            "missing": f["missing"],
        }
        # Never send arbitrary category strings from uploaded rows.
        labels = [v for v in f.get("levels", []) if v.lower() in YES]
        if len(labels) == 1:
            entry["positive_hint"] = labels[0]
        columns.append(entry)
    if context.cost(columns) > 8000:
        from os.path import commonprefix

        prefix = commonprefix([c["name"] for c in columns])
        return {
            "name_prefix": prefix,
            "layout": [
                "列号",
                "去前缀列名(最多24字符)",
                "角色",
                "不同值",
                "缺失",
                "可选正类提示",
            ],
            "columns": [
                [
                    c["i"],
                    c["name"][len(prefix) :][:24],
                    c["role"],
                    c["unique"],
                    c["missing"],
                    *([c["positive_hint"]] if "positive_hint" in c else []),
                ]
                for c in columns
            ],
        }
    return columns


class Investigation:
    def __init__(self, df, info, emit):
        self.req = verifier.Requirements(task="unknown")
        self.raw = self.df = df
        self.info = info
        self.roles = [f["role"] for f in info["fields"]]
        self.emit = emit
        self.records = []
        self.trace = []
        self.preparation = {}
        self.trained = False
        self.planner = None
        self.cache = {}
        self.charts = []
        self.allow_code = False
        self.code_calls = 0
        self.limits = Limits()
        self.training_view = None
        self.population_view = None
        self.sealed_split = None
        self.validation_frame = None
        self.static_lookup = False
        self.aux = []
        self.lab = None
        self.prepared = None

    def safe_name(self, name):
        if PRIVATE.search(name) or SENSITIVE.search(name):
            return "已隐藏字段"
        return name[:48]

    def metric_items(self):
        if (not self.req.metrics or self.req.task not in ("aggregate", "python")
                or self.req.group >= 0 or self.trained or (self.lab and self.lab.current)
                or self.preparation.get("deduplicate")):
            raise ValueError("请使用未改变总体的基表和无分组指标")
        if len({m.label for m in self.req.metrics}) != len(self.req.metrics):
            raise ValueError("指标名称重复")
        roles = ["忽略" if i in self.req.exclude or self.safe_name(c) == "已隐藏字段" else self.roles[i]
                 for i, c in enumerate(self.df)]
        return [dict(key=m.label, value=m.compute(self.df, roles)) for m in self.req.metrics]

    def canonical_metrics(self, ref, team, budget):
        """Generate a separately audited answer. Never relabel an arbitrary matching number."""
        req = self.req
        record = self.get(ref)
        report = record["report"]
        if (not req.metrics_only or req.task != "aggregate" or req.checks or not req.metrics
                or req.compare_fields or req.feature_ablation or req.feature_mode != "auto"
                or not 0 < len(req.objectives) <= len(req.metrics)
                or record["preparation"] != self.preparation or self.sealed_split
                or report.get("input_scope", "current_frame") != "current_frame"
                or report.get("task") not in ("aggregate", "python")
                or record.get("metric_audit", {}).get("verified")):
            return None
        try:
            action = REGISTRY.validate(self, "Aggregate", {"op": "metrics"})
            team.authorize("Aggregate")
            budget.charge_tool()
            return team.execute("Aggregate", lambda: self.execute(action), arguments={"op": "metrics"})
        except ValueError:
            return None

    def audit_metrics(self, report):
        import math
        try:
            expected = self.metric_items()
        except ValueError as exc:
            return dict(verified=False, error=str(exc))
        items = report.get("items", [])
        actual = {item["key"]: item["value"] for item in items}
        missing = [m["key"] for m in expected if m["key"] not in actual or not
                   math.isclose(actual[m["key"]], m["value"], rel_tol=1e-9, abs_tol=1e-10)]
        if missing or len(actual) != len(items):
            return dict(verified=False, error="需核对指标名、单位和数值：" + "、".join(missing))
        return dict(verified=True, rows=len(self.df), contract=[m.model_dump() for m in self.req.metrics])

    def record(self, report, summary, options=None):
        if self.lab and self.lab.current:
            report["frame_columns"] = list(self.df.columns)
        if report.get("task") == "python":
            for old in self.records:
                if old["preparation"] != self.preparation or old["options"] != (options or {}):
                    continue
                if old["report"]["task"] != "python":
                    continue
                # Keep provenance and scope. Equivalent labels alone are insufficient.
                if ({k:v for k,v in old["report"].items() if k != "purpose"} ==
                        {k:v for k,v in report.items() if k != "purpose"}):
                    return dict(old["summary"])
        ref = len(self.records) + 1
        self.records.append(
            {
                "report": report,
                "options": options or {},
                "summary": dict(ref=ref, **summary),
                "preparation": self.preparation,
            }
        )
        if report["task"] == "aggregate":
            report.update(input_scope="current_frame", scope_rows=len(self.df))
            self.records[-1]["summary"]["scope_rows"] = len(self.df)
        if self.req.metrics and report["task"] in ("python", "aggregate"):
            self.records[-1]["metric_audit"] = self.audit_metrics(report)
        return self.records[-1]["summary"]

    def get(self, ref):
        if not 1 <= ref <= len(self.records):
            raise ValueError("请引用本轮已返回的 ref")
        return self.records[ref - 1]

    def supports(self, tool, report):
        if tool is BuildVisualization:
            return (
                not self.trained and report["task"] in ("profile", "python")
            ) or any(len(rows) > 1 for rows in series(report).values())
        key = {
            EvaluateFeatures: "experiments",
            ExplainModel: "importance",
            EvaluateModels: "comparison",
        }.get(tool)
        return key is None or bool(report.get(key))

    def available(self):
        return REGISTRY.available(self)

    def can_compute(self):
        if not self.allow_code or self.code_calls >= (
            self.limits.python_calls or self.limits.tools
        ):
            return False
        if self.trained or self.sealed_split:
            return self.validation_frame is not None or self.training_view is not None
        # Raw numeric rows cannot be exposed before a supervised holdout is sealed.
        return (
            self.req.task not in ("classification", "regression")
            and self.req.target < 0
        )

    def view_key(self):
        return digest([self.preparation, self.sealed_split, self.trained,
                       [(len(v.df), list(v.df.columns)) if v is not None else None
                        for v in (self.training_view, self.population_view)],
                       list(self.validation_frame.columns) if self.validation_frame is not None else None])

    def python_view(self, scope="auto"):
        if scope == "population" and self.population_view is None:
            raise ValueError("当前没有已锁定的全量分群结果")
        if scope in ("auto", "population") and self.population_view is not None:
            return self.population_view
        if scope == "validation_summary" and self.validation_frame is None:
            raise ValueError("当前没有验证摘要")
        if scope == "training" and self.training_view is None:
            raise ValueError("尚未固定训练分区")
        if not self.trained and not self.sealed_split:
            return self
        if scope != "validation_summary" and self.training_view is not None:
            return self.training_view
        if self.validation_frame is None:
            raise ValueError("缺少可用的验证摘要")
        from types import SimpleNamespace

        frame = self.validation_frame
        return SimpleNamespace(
            df=frame, roles=["数值"] * len(frame.columns), preparation=self.preparation
        )

    def validation_summary(self, report):
        import pandas as pd

        values = []
        for trial in (report.get("search") or {}).get("experiments", []):
            if trial.get("status") != "ok":
                continue
            metrics = dict(validation=trial.get("validation"), gain=trial.get("gain"))
            constraint = trial.get("constraint") or {}
            metrics.update(
                {k: constraint.get(k) for k in ("precision", "recall", "fp", "missed")}
            )
            values.append(
                {k: float(v) for k, v in metrics.items() if type(v) in (float, int)}
            )
        if values:
            frame = pd.DataFrame(values).dropna(axis=1, how="all")
            if not frame.empty:
                self.validation_frame = frame

    def requested_charts(self, ref):
        """Resolve declared chart goals against this revision, never substitute unrelated data."""
        missing = []
        for view in dict.fromkeys(self.req.chart_views):
            candidates = [n for n, r in enumerate(self.records, 1)
                          if r["preparation"] == self.preparation and view in series(r["report"])]
            if any(c["ref"] in candidates and c["view"] == view for c in self.charts):
                continue
            if ref in candidates:
                target = ref
            elif len(candidates) == 1:
                target = candidates[0]
            else:
                missing.append(view)
                continue
            try:
                self.charts.append(design(self.get(target), target, view, Design()))
            except ValueError:
                missing.append(view)
        return missing

    def finish(self, run, usage, ref=None, reason=None):
        if ref is None:
            candidates = [
                i
                for i, r in enumerate(self.records, 1)
                if r["report"]["task"]
                in (
                    "aggregate",
                    "stats",
                    "classification",
                    "regression",
                    "cluster",
                    "python",
                )
                and r["preparation"] == self.preparation
            ]
            if not candidates and self.req.task in ("profile", "unknown", "exploration"):
                candidates = [i for i,r in enumerate(self.records, 1)
                              if r["preparation"] == self.preparation and r["report"]["task"] == "profile"]
            if not candidates:
                raise ValueError("当前数据版本没有可交付的分析结果")
            def priority(i):
                record = self.get(i)
                return (not verifier.verify(self.req, record, list(self.df.columns)),
                        record["report"]["task"] == self.req.task, i)
            ref = max(candidates, key=priority)
            reason = reason or "按当前版本的证据恢复"
        chosen = self.get(ref)
        if chosen["preparation"] != self.preparation:
            raise ValueError("清洗口径已变更，请重新计算结果")
        gaps = verifier.verify(
            self.req, chosen, self.df.columns if self.df is not None else []
        )
        if chosen["report"]["task"] == "profile" and self.req.task not in ("profile", "unknown", "exploration"):
            raise ValueError("仅有数据概览，缺少主任务证据：" + self.req.task)
        goals = []
        if hasattr(self, "goals"):
            self.goals.bind(digest([self.scope, self.preparation]))
            goals = self.goals.snapshot()
        self.emit("verify", {"ref": ref, "gaps": gaps})
        wrong_model = self.req.task in verifier.MODEL_TASKS and not verifier.matches(self.req, chosen["report"])
        if gaps and (not reason or wrong_model):
            raise ValueError("证据不匹配，请修正或改选ref：" + "，".join(gaps))
        report = chosen["report"]
        task = report["task"]
        missing_views = self.requested_charts(ref)
        if not self.req.chart_views and chosen["options"].get("op") != "metrics" and not any(chart["ref"] == ref for chart in self.charts) and series(report):
            for view in series(report):
                try:
                    self.charts.append(design(chosen, ref, view, Design()))
                    break
                except ValueError:
                    continue
        method = {
            "aggregate": "分组聚合",
            "python": "自定义 Python 计算 · 请核对算法及输入",
            "profile": "数据质量检查",
            "features": "训练分区特征预览",
            "stats": "统计分析",
            "classification": "分类",
            "regression": "回归",
            "cluster": "无监督聚类",
        }.get(task, task)
        if report.get("winner"):
            method += f" · {report['winner']}"
        if report.get("metric"):
            method += f" · {report['metric']}"
            for key, label in (("validation", "验证集"), ("score", "测试集")):
                value = report.get(key)
                if isinstance(value, (float, int)):
                    method += f" · {label} {value:.4g}"
        if report.get("search"):
            report["analysis_contract"] = dict(
                requirements=self.req.model_dump(), rows=len(self.df), roles=self.roles
            )
        coverage = getattr(self, "coverage", [])
        missing = [
            goal
            for i, goal in enumerate(self.req.checks)
            if i >= len(coverage) or not coverage[i]["ref"]
        ]
        for goal in goals:
            if goal["state"] in ("partial", "missing", "blocked") or (
                goal["state"] == "pending" and (len(goals) > 1 or self.req.constraints or self.req.checks) and self.req.task != "profile"
                and not self.req.metrics_only):
                missing.append(goal["objective"])
        missing.extend("缺少图表：" + view for view in missing_views)
        if missing:
            reason = reason or "未验证：" + "、".join(missing)
        if reason and gaps:
            # Relax only the task match. Keep integrity and data restrictions.
            basic = self.req.model_copy(update={"task": "unknown", "checks": [], "group": -1, "op": None, "target": -1})
            if verifier.verify(basic, chosen, list(self.df.columns)):
                raise ValueError("无法独立核验恢复结果")
            coverage = []
            missing = list(dict.fromkeys([*self.req.checks, *missing]))
        if reason:
            method = f"部分结果（{reason}，未确认覆盖全部需求） · " + method
            self.trace.append(
                dict(
                    step=len(self.trace) + 1,
                    tool="GenerateReport",
                    ref=ref,
                    recovery=reason,
                )
            )
            self.emit("recovery", dict(reason=reason, ref=ref))
        data = dict(
            verification={
                "requirements": self.req.model_dump(),
                "gaps": gaps + missing,
                "issues": verifier.delivery_issues(gaps + missing, goals, coverage, reason),
                "coverage": coverage,
                "goals": goals,
                "constraints": self.req.constraints,
                "partial": bool(reason),
                "recovery_reason": reason,
                "current_refs": [i for i, record in enumerate(self.records, 1)
                                 if record["preparation"] == self.preparation],
            },
            version=run["v"],
            method=method,
            trace=self.trace,
            usage=usage,
            charts=self.charts,
            frames=self.lab.logs if self.lab else {},
            frame_input=self.lab.original[2] if self.lab else {},
            records=self.records,
            main=ref,
            **{k: chosen[k] for k in ("summary", "options", "preparation")},
        )
        return "succeeded", {"result_id": run["id"]}, data

    def execute(self, a):
        try:
            return observation(type(a).__name__, REGISTRY.dispatch(self, a))
        except ValidationError as exc:
            if exc.title == adaptive.AutoOptions.__name__:
                raise
            raise RuntimeError("工具输出未通过结构校验") from exc

    def _transform(self, a):
        lab = self.lab or FrameLab(self)
        result = lab.apply(self, a)
        self.lab = lab
        return result

    def _prepare(self, a):
        if self.req.keep_all and (a.exclude or a.deduplicate):
            raise ValueError("用户锁定全部可用字段和原样本，请跳过清洗或仅声明类别编码")
        if (
            self.req.split_field >= 0
            and self.req.split_field in a.exclude + a.categorical
        ):
            raise ValueError("切分字段禁止排除或改变角色")
        excluded = set(a.exclude) | set(self.req.exclude)
        if excluded.intersection(self.req.join_keys):
            raise ValueError("关联键需保留到关联完成，已禁止用作模型特征")
        if any(i < 0 or i >= len(self.roles) for i in excluded):
            raise ValueError("排除列越界")
        cats = set(a.categorical)
        if any(
            i in excluded
            or i < 0
            or i >= len(self.roles)
            or self.info["fields"][i]["role"] not in ("数值", "类别")
            for i in cats
        ):
            raise ValueError("只能将有效的数字编码列作为类别")
        self.roles = [
            "忽略" if i in excluded else "标识" if i in self.req.join_keys else "类别" if i in cats else f["role"]
            for i, f in enumerate(self.info["fields"])
        ]
        self.df = (
            self.raw.drop_duplicates().reset_index(drop=True)
            if a.deduplicate
            else self.raw
        )
        self.preparation = dict(a.model_dump(), exclude=sorted(excluded))
        self.charts.clear()
        self.cache.clear()
        self.prepared = None
        return {"rows": len(self.df), "excluded": sorted(excluded)}

    def _profile(self, a):
        from ..tools.science import distribution_evidence

        def field_stats(item):
            i, role = item
            col = self.df.iloc[:, i]
            return dict(i=i, role=role, missing=int(col.isna().sum()), unique=int(col.nunique()))

        fields = [(i, role) for i, role in enumerate(self.roles) if role != "忽略"]
        if len(fields) > 1 and len(self.df) >= 10000:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=min(4, len(fields))) as pool:
                stats = list(pool.map(field_stats, fields))
        else:
            stats = list(map(field_stats, fields))
        quality = {
            "rows": len(self.df),
            "duplicates": int(self.df.duplicated().sum()),
            "fields": stats,
        }
        return self.record(
            dict(task="profile", **quality),
            {
                "rows": len(self.df),
                "duplicates": quality["duplicates"],
                "distribution": distribution_evidence(self.df, self.roles)
                if not self.trained
                else [],
                "constants": [f["i"] for f in quality["fields"] if f["unique"] <= 1],
                "missing": [
                    [f["i"], f["missing"]] for f in quality["fields"] if f["missing"]
                ],
            },
        )

    def _python(self, a):
        from ..tools.calculation import numeric_frame, compute_numeric

        view = self.python_view(a.scope)
        data = numeric_frame(view.df, view.roles, a.columns)

        def charge():
            self.code_calls += 1

        report = compute_numeric(data, a, charge)
        if self.trained or self.sealed_split:
            report["input_scope"] = ("population" if view is self.population_view else
                                     "training" if view is self.training_view else "validation_summary")
            report["scope_rows"] = len(view.df)
        return self.record(
            report,
            dict(
                input_scope=report.get("input_scope", "current_frame"),
                used=report["used"],
                missing=report["missing"],
                count=len(report["items"]),
                charts=["items"],
            ),
            {"columns": report["columns"]},
        )

    def _aggregate(self, a):
        for col in (a.group, a.metric):
            if col >= 0 and (col >= len(self.roles) or col in self.req.exclude
                             or self.safe_name(self.df.columns[col]) == "已隐藏字段"):
                raise ValueError("请选择授权的统计字段")
        if a.cuts:
            from ..datasets.tables import numeric
            import math
            import pandas as pd
            if (a.period != "category" or a.op == "metrics" or a.group < 0
                    or a.group >= len(self.roles) or self.roles[a.group] not in ("数值", "金额")
                    or not all(map(math.isfinite, a.cuts)) or sorted(set(a.cuts)) != a.cuts):
                raise ValueError("cuts 需要数值分组列和严格递增的有限分界点")
            if a.op != "count" and (a.metric < 0 or a.metric >= len(self.roles)
                                    or self.roles[a.metric] not in ("数值", "金额")):
                raise ValueError("请选择数值或金额指标列")
            values = numeric(self.df.iloc[:,a.group])
            bins = pd.cut(values, [-math.inf,*a.cuts,math.inf], right=a.right_closed, precision=12)
            measure = values if a.op == "count" else numeric(self.df.iloc[:,a.metric])
            grouped = measure.groupby(bins, observed=True)
            counts = grouped.count()
            result = grouped.agg(a.op)
            items = [dict(key=str(k), value=float(v)) for k,v in result.items()
                     if counts[k] and math.isfinite(v)]
            if not items:
                raise ValueError("区间内没有有效指标")
            used = int(counts.sum())
            return self.record(dict(task="aggregate", items=items, used=used,
                excluded=len(values)-used, groups=len(items), dimension=self.safe_name(self.df.columns[a.group]),
                measure=a.op if a.op=="count" else self.safe_name(self.df.columns[a.metric]),
                sql="",input_fields={}, group_sizes={str(k):int(v) for k,v in counts.items()}),
                dict(used=used,groups=len(items),input_scope="current_frame",
                     scope_rows=len(self.df),group_sizes={str(k):int(v) for k,v in counts.items()}),a.model_dump())
        if a.op == "metrics":
            if a.group != -1 or a.metric != -1 or a.period != "category":
                raise ValueError("metrics 直接使用需求中的列和条件，请省略其他参数")
            items = self.metric_items()
            return self.record(dict(task="aggregate", items=items, used=len(self.df),
                                    excluded=0, groups=len(items), dimension="指标", measure="各指标原单位",
                                    sql="", input_fields={}),
                               dict(used=len(self.df), groups=len(items)), a.model_dump())

        def role(i):
            return self.roles[i] if 0 <= i < len(self.roles) else None

        if a.group != -1 and role(a.group) not in ("类别", "时间"):
            raise ValueError("分组需为可用类别或时间")
        if (role(a.group) == "时间") != (a.period != "category"):
            raise ValueError("时间分组需选择日或月")
        if a.op != "count" and role(a.metric) not in ("数值", "金额"):
            raise ValueError("请选择数值或金额列")
        r = table_agent.query(self.df, a.metric, a.group, a.op, a.period)
        return self.record(
            dict(
                task="aggregate",
                **r,
                input_fields={
                    k: self.safe_name(self.df.columns[j])
                    for k, j in (("metric", a.metric), ("group", a.group))
                    if 0 <= j < len(self.df.columns)
                },
            ),
            {"used": r["used"], "groups": r["groups"]},
            a.model_dump(),
        )

    def _reference(self, a):
        record = self.get(a.ref)
        if record["preparation"] != self.preparation:
            raise ValueError("清洗口径已变更，请重新计算结果")
        report = record["report"]
        if not self.supports(type(a), report):
            raise ValueError("所选结果不支持该操作")
        if isinstance(a, BuildVisualization):
            chart = design(record, a.ref, a.view, a.plan, self)
            if "axes" in chart:
                self.charts[:] = [
                    c
                    for c in self.charts
                    if not (
                        c["ref"] == a.ref
                        and c.get("axes") == chart["axes"]
                        and c["style"] == chart["style"]
                    )
                ]
            self.charts.append(chart)
            return {
                "view": chart["view"],
                "count": len(chart["points"]),
                "review": chart.get("review"),
            }
        if isinstance(a, EvaluateFeatures):
            return {
                "groups": [
                    {"index": i, "used": b.get("used"), "count": len(b["fields"])}
                    for i, b in enumerate(report.get("experiments", []))
                ]
            }
        if isinstance(a, ExplainModel):
            return {
                "importance": [
                    {"label": self.safe_name(k), "value": v}
                    for k, v in report.get("importance", [])
                ]
            }
        if isinstance(a, EvaluateModels):
            return {
                "metric": report.get("metric"),
                "maximize": report["higher"],
                "comparison": [
                    {"label": k, "value": v} for k, v in report["comparison"]
                ],
            }
        raise ValueError("请提交有效结果")

    def _analysis(self, a):
        params = verifier.locked_params(self.req, a.model_dump())
        a = a.model_copy(update=params)
        if isinstance(a, StatisticalAnalysis):
            params["task"] = "stats"
        if isinstance(a, TrainModels):
            if self.req.objective == "precision" and self.req.min_recall is None:
                raise ValueError("请先明确召回率下限")
            if a.min_recall is not None and a.min_recall != self.req.min_recall:
                raise ValueError("请严格使用requirements.min_recall或省略")
            if self.req.min_recall is not None:
                if self.req.budget is not None or self.req.objective not in (
                    "default",
                    "recall",
                    "precision",
                    "profit",
                ):
                    raise ValueError("召回率下限暂不与预算或其他优化目标组合")
                req = self.req
                if req.priority == "profit" and (
                    req.unit_reward is None or req.unit_cost is None
                ):
                    raise ValueError(
                        "净收益优化需要明确每次命中收益和每次触达成本，请先询问用户"
                    )
                params.update(
                    priority=req.priority,
                    reward=req.unit_reward or 10,
                    cost=req.unit_cost if req.unit_cost is not None else 3,
                    miss=req.unit_miss or 0,
                )
                params.update(
                    objective="precision",
                    min_recall=self.req.min_recall,
                    strategy="off",
                    rank_group=-1,
                    deep=True,
                )
            if a.strategy != "off" or a.objective != "default":
                params["deep"] = True
            if a.task in ("classification", "regression") and a.target < 0:
                raise ValueError("必须选择目标列")
            if self.req.task in (
                "classification",
                "regression",
                "cluster",
            ) and a.task not in ("auto", self.req.task):
                raise ValueError("任务不符：" + self.req.task)
            if self.req.target >= 0 and a.target != self.req.target:
                raise ValueError(f"目标应为列{self.req.target}")
            if self.req.budget is not None and a.budget != self.req.budget:
                raise ValueError(f"预算应为{self.req.budget}%")
            if (
                self.req.min_recall is None
                and self.req.objective != "default"
                and a.objective != self.req.objective
            ):
                raise ValueError("优化目标应为" + self.req.objective)
        opt = adaptive.AutoOptions(roles=self.roles, **params)
        task = adaptive.route(self.df, opt)
        if (
            isinstance(a, TrainModels)
            and self.req.task in ("classification", "regression")
            and task != self.req.task
        ):
            raise ValueError("自动推断与目标不符，请显式指定" + self.req.task)
        if isinstance(a, InferAnalysisTask):
            return {"task": task, "target": opt.target}
        key = (task, opt.target, opt.time, opt.entity, opt.history)
        if self.sealed_split and isinstance(a, (GenerateFeatures, TrainModels)) and key != self.sealed_split:
            raise ValueError("训练分区已锁定，复用已选任务、目标和切分字段")
        training_df = self.df
        partitions = None
        audit = {}
        if (
            self.lab
            and self.lab.current
            and isinstance(a, (GenerateFeatures, TrainModels))
            and task != "stats"
        ):
            from ..modeling.frame_training import training_view

            training_df, opt, partitions, audit["frame_training"] = training_view(
                self, opt, task
            )
        if isinstance(a, GenerateFeatures):
            if task == "stats":
                raise ValueError("请指定目标或使用统计工具")
            evidence = audit
            inputs = adaptive.build_features(
                training_df, opt, task, evidence, partitions=partitions
            )
            self.prepared = (key, evidence, inputs)
            if task in ("classification", "regression") and training_df.index.is_unique:
                from types import SimpleNamespace
                self.sealed_split = key
                self.training_view = SimpleNamespace(df=training_df.loc[inputs[3][0]].copy(),
                    roles=list(opt.roles), preparation=self.preparation)
                self.python_scope = "training"
            return self.record(
                dict(task="features", **evidence),
                {
                    "task": task,
                    "sizes": evidence["sizes"],
                    "derived": [self.safe_name(v) for v in evidence["derived"][:15]],
                    "skipped": len(evidence["skipped"]),
                },
                params,
            )
        if isinstance(a, TrainModels):
            if task == "stats":
                raise ValueError("无可用监督目标或分群条件，请澄清或使用统计工具")
            if (
                opt.objective in ("profit", "pareto")
                and not {"cost", "reward"} <= a.model_fields_set
            ):
                raise ValueError("请先向用户确认收益和触达成本")
        prepared = self.prepared if self.prepared and self.prepared[0] == key else None
        planner = (
            self.planner
            if isinstance(a, TrainModels) and task in ("classification", "regression")
            else None
        )
        try:
            if partitions is not None and prepared is None:
                inputs = adaptive.build_features(
                    training_df, opt, task, audit, partitions=partitions
                )
                prepared = (key, audit, inputs)
            groups = {}
            report = adaptive.run(training_df, opt, prepared=prepared, planner=planner,
                                  training_groups=groups)
        finally:
            if planner and planner.started:
                self.trained = True
        if isinstance(a, TrainModels):
            self.trained = True
            self.validation_summary(report)
            if report["task"] == "cluster" and "cluster" in groups:
                from types import SimpleNamespace
                labels = groups["cluster"]
                frame = training_df.loc[labels.index].copy()
                name = "cluster_id_numeric"
                while name in frame:
                    name = "_" + name
                frame[name] = labels
                self.training_view = SimpleNamespace(df=frame, roles=[*opt.roles, "数值"],
                                                     preparation=self.preparation)
                self.python_scope = "training"
                population = groups.get("population")
                if population is not None and population.index.equals(training_df.index):
                    full = training_df.copy()
                    full[name] = population
                    self.population_view = SimpleNamespace(df=full, roles=[*opt.roles, "数值"],
                                                           preparation=self.preparation)
                    self.python_scope = "population"
                    report["output_view"] = dict(scope="population", rows=len(full), column=name,
                        groups=int(population.nunique()), access="RunPython auto，按该列分组，仅用于选型后描述")
            if task in ("classification", "regression") and report.get("task") == task:
                from types import SimpleNamespace
                if partitions is None:
                    labels = training_df.iloc[:, opt.target]
                    if task == "regression":
                        labels = adaptive.numeric(labels)
                    partitions = adaptive.partition(training_df, opt, labels)
                if self.req.compare_fields:
                    from ..modeling.field_contrast import compare
                    try:
                        report["field_contrast"] = compare(
                            training_df, opt, task, self.req.compare_fields, partitions)
                    except (ValueError, TypeError, OverflowError):
                        report["field_contrast"] = {"error": "无法进行同分区数值字段对照"}
                fit = partitions[0][0]
                if training_df.index.is_unique and len(fit):
                    self.training_view = SimpleNamespace(
                        df=training_df.loc[fit].copy(), roles=list(opt.roles),
                        preparation=self.preparation)
                    self.python_scope = "training"
        return self.record(
            report,
            {
                "task": report["task"],
                "metric": report.get("metric"),
                "winner": report.get("winner"),
                "field_contrast": report.get("field_contrast"),
                "validation": report.get("validation"),
                "findings": len(report.get("stats", {}).get("findings", [])),
                "charts": [
                    k
                    for k in ("importance", "diagnostic", "comparison", "error_distribution")
                    if report.get(k)
                ],
            },
            params,
        )


def investigate(db, run, emit):
    from ..agents.harness import Harness

    team = Harness(run, emit, db.cfg)
    return team.attach(_investigate(db, run, emit, team))


def _investigate(db, run, emit, team):
    payload = run["payload"]
    cfg = db.cfg
    if payload.get("local_9b"):
        cfg, key = cfg.local_session()
    else:
        key = api_key(cfg)
    if not (payload.get("explore") or {}).get("workflow") and (
        not payload.get("allow_hosted") or not key
    ):
        raise ValueError("需要本轮模型授权与有效密钥")
    df, info = table_sessions.load(db, run["sid"], run["v"])
    work = Investigation(team.workspace.bind_view(df, {}), info, emit)
    sources = list(zip(payload.get("auxiliary", []), payload.get("aux_versions", []), strict=True))

    def load_aux(source):
        right, meta = table_sessions.load(db, *source)
        return clean(right, [f["role"] for f in meta["fields"]])

    if len(sources) > 1:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(4, len(sources))) as pool:
            work.aux.extend(pool.map(load_aux, sources))
    else:
        work.aux.extend(map(load_aux, sources))
    work.static_lookup = payload.get("static_lookup") is True
    if payload.get("frame_version"):
        from ..datasets.frame_lab import restore

        prior = db.result(run["parent"], run["sid"], table=True)
        if prior["version"] != run["v"]:
            raise ValueError("父轮表格版本不匹配")
        restore(work, prior["frames"], payload["frame_version"], prior["frame_input"])
        from ..datasets.tables import describe

        df = work.df
        info = dict(
            fields=[
                dict(describe(c, df[c]), role=work.roles[i]) for i, c in enumerate(df)
            ]
        )
    work.allow_code = payload.get("allow_code") is True
    answers = payload.get("answers", {})
    question = payload["question"]
    if PRIVATE.search(question) or any(PRIVATE.search(v) for v in answers.values()):
        raise ValueError("问题或答案可能含敏感信息，请改用本地分析")
    if payload.get("explore"):
        from ..analysis.explore import investigate as deep_investigate

        active = [
            f["name"] for f in info["fields"] if f["role"] not in ("忽略", "空列")
        ]
        return deep_investigate(db, run, emit, df[active], cfg, key, team)
    from ..agents.case_rag import references, POLICY

    body = {
        "reviewed_examples": references(db, payload, emit),
        "question": question,
        "allow_code": work.allow_code,
        "active_frame": work.lab.current if work.lab else 0,
        "static_lookup": work.static_lookup,
        "answers": answers,
        "rows": len(df),
        "auxiliary_fields": [list(table.columns) for table in work.aux],
        "fields": catalog(info),
        "history": history(db, run),
    }

    prior_turns = body["history"]
    if prior_turns:
        body["history"] = planning_memory(prior_turns)
        # Keep the immediate choices available when fit trims older messages.
        prior_report = prior_turns[-1]["prior_report"]
        body["previous_suggestions"] = prior_report.pop("suggestions", [])
        work.previous_suggestions = body["previous_suggestions"]
    messages = [
        SystemMessage(content=PROMPT + POLICY),
        HumanMessage(content=context.encode(body)),
    ]
    model = autonomous.llm(cfg, key)
    usage = {"tokens": team.token_ledger(), "calls": 0, "input_tokens": 0, "output_tokens": 0, "context": []}
    remaining = cfg.timeout
    started = time.monotonic() - elapsed(model)
    saved = None
    retry = payload.get("retry_of")
    if retry:
        import json

        try:
            snapshot = db.get(table_checkpoints, retry)
        except LookupError:
            snapshot = None
        if snapshot:
            if (
                snapshot["sid"] != run["sid"]
                or digest(snapshot["body"]) != snapshot["checksum"]
            ):
                raise ValueError("实验断点校验失败")
            saved = json.loads(snapshot["body"])
            if saved["version"] != run["v"] or saved["model"] != cfg.model:
                raise ValueError("数据或模型已变更，请新建实验")
    work.req = (
        verifier.Requirements.model_validate(saved["requirements"])
        if saved
        else verifier.extract(model, body, cfg, usage, team)
    )
    remaining -= time.monotonic() - elapsed(model) - started
    from ..agents.goals import GoalManager
    req = work.req
    team.begin_analysis(GoalManager(req.objectives, req.dependencies))
    work.goals = team.goals
    seen_measurements = {}
    similar_runs = {}
    from ..agents.evidence import novelty
    work.scope = team.workspace.scope
    work.coordinated = True
    if req.compare_fields and req.task == "features" and req.target >= 0:
        options = adaptive.AutoOptions(roles=work.roles, target=req.target)
        req.task = adaptive.route(work.df, options)
    if req.suggestion_ids:
        work.previous_suggestions = focus_suggestions(body, req.suggestion_ids)
    if req.keep_all and req.exclude:
        raise ValueError("保留所有字段与禁止访问的列冲突")
    if req.split_mode in ("time", "entity"):
        role = "时间" if req.split_mode == "time" else "标识"
        choices = [i for i, r in enumerate(work.roles) if r == role]
        named = [i for i in choices if str(work.df.columns[i]) in question]
        if len(named) == 1:
            req.split_field = named[0]
        elif req.split_field < 0 and len(choices) == 1:
            req.split_field = choices[0]
        if req.split_field not in choices or req.split_field in req.exclude:
            raise ValueError("切分字段不明确或与排除条件冲突，请指定有效切分列")
    else:
        req.split_field = -1
    if any(
        i < 0 or i >= len(work.roles) for i in req.exclude + req.nominal_indices
    ) or max(req.target, req.group) >= len(work.roles):
        raise ValueError("需求字段越界，请确认目标或分组列")
    if req.join_keys:
        for idx in req.join_keys:
            if idx < 0 or idx >= len(work.roles) or idx in req.exclude or idx == req.target:
                raise ValueError("关联键与目标或排除字段冲突，请确认字段用途")
            if work.roles[idx] in ("忽略", "空列") or PRIVATE.search(work.df.columns[idx]):
                raise ValueError("关联键不可用")
            work.roles[idx] = "标识"
    if req.exclude:
        if work.lab:
            raise ValueError("排除字段口径已变，请选择原表重新分析")
        work.execute(PrepareDataset(exclude=req.exclude))
    if work.lab:
        body["available_frames"] = list(work.lab.frames)
    if work.aux or any(r == "标识" for r in work.roles):
        names = selection(work.df, work.roles)
        body["frame_sources"] = [
            {
                "source": 0,
                "aliases": [
                    [i, names[c]]
                    for i, c in enumerate(work.df)
                    if c in names and names[c] != c
                ],
            }
        ] + [
            dict(
                source=i,
                rows=len(f),
                columns=[[c, int(f[c].nunique()), int(f[c].isna().sum())] for c in f],
            )
            for i, f in enumerate(
                work.lab.frames[work.lab.current][1:] if work.lab else work.aux, 1
            )
        ]
    if req.task in ("unknown", "exploration"):
        from ..tools.science import distribution_evidence

        body["distribution"] = distribution_evidence(work.df, work.roles)
    exploring = req.task == "exploration"
    if exploring:
        messages[0] = SystemMessage(
            content=PROMPT
            + POLICY
            + """
开放探索时自主提出可检验的问题，依据反馈决定是否继续。提交前对照问题与 evidence_review 自检：哪些发现已有证据、哪些仍有替代解释或样本局限？已有结果直接复用，完成当前要求所需的核验后提交。未请求的新方向只留作后续建议，不自行开展。"""
        )
    body["requirements"] = req.model_dump(exclude_defaults=True)
    if req.metrics:
        body["requirements"]["metrics"] = [m.model_dump(exclude_none=True) for m in req.metrics]
    original_body = body.copy()
    messages[1] = HumanMessage(content=context.encode(body))
    emit("requirements", body["requirements"])
    if req.task in ("classification", "regression"):
        work.planner = Planner(model, cfg, usage, question, emit, run["v"])
        if body["history"]:
            work.planner.previous = prior_turns[-1]["validation_experiments"]
        work.planner.nominal_fields = [work.df.columns[i] for i in req.nominal_indices]
        work.planner.semantic = True
        work.planner.reverse_ablation = req.feature_ablation and not req.compare_fields
        work.planner.require_feature = (
            (req.feature_ablation or req.feature_mode != "auto") and not req.compare_fields
        )
        work.planner.batch = req.feature_mode == "batch" or (
            req.feature_ablation and req.feature_mode == "auto"
        )
        work.planner.display_field = work.safe_name
        work.planner.auto_metric = req.objective == "default" and req.budget is None

    def bind_checkpoint(action):
        checkpoint = {
            "requirements": req.model_dump(mode="json"),
            "version": run["v"],
            "frames": work.lab.logs if work.lab else {},
            "frame_input": work.lab.original[2] if work.lab else {},
            "preparation": work.preparation,
            "args": action.model_dump(exclude_unset=True),
            "model": cfg.model,
            "steps": [],
        }

        def save_step(step):
            checkpoint["steps"].append(step)
            emit("table_checkpoint", checkpoint)

        work.planner.save_step = save_step
        return checkpoint

    if saved:
        emit(
            "recovery",
            {
                "reason": "恢复训练结果"
                if saved.get("records")
                else "恢复实验方案并重新拟合"
            },
        )
        if saved["preparation"].get("frame"):
            from ..datasets.frame_lab import restore

            if work.lab:
                work.df, work.roles, work.preparation = work.lab.original
                work.lab = None
            restore(
                work,
                saved["frames"],
                saved["preparation"]["frame"],
                saved["frame_input"],
            )
        elif saved["preparation"]:
            work.execute(PrepareDataset.model_validate(saved["preparation"]))
        if saved.get("records"):
            work.records = saved["records"]
            work.trace = saved["trace"]
        else:
            action = TrainModels.model_validate(saved["args"])
            work.planner.replay = saved["steps"].copy()
            checkpoint = bind_checkpoint(action)
            work.trace.append(
                {"tool": "TrainModels", "step": 1, "source": "checkpoint"}
            )
            work.execute(action)
            emit(
                "table_checkpoint",
                dict(checkpoint, records=work.records, trace=work.trace),
            )
        for ref, record in enumerate(work.records, 1):
            source = next(
                (t["tool"] for t in work.trace if t.get("ref") == ref), "TrainModels"
            )
            team.workspace.publish(
                ref, source, record, record["summary"], revision=record["preparation"]
            )
        return work.finish(run, usage, len(work.records))

    calls = team.calls
    final_only = False
    from ..agents.batch_plan import batch, WRITE
    from ..reports.exploration_report import compose, card as evidence_card

    local = payload.get("local_9b")
    from ..agents.reviewer import verified_delivery, review_once
    work.limits = team.limits
    budget = team.budget
    usage["budget"] = budget.usage

    def python_left():
        return min(
            budget.remaining("tools"),
            (work.limits.python_calls or work.limits.tools) - work.code_calls,
        )

    def close_report(ref=None, reason=None):
        if exploring:
            work.goal_snapshot = team.goals.snapshot()
            return compose(work, run, usage, model, cfg, question, local, ref, reason)
        return work.finish(run, usage, ref, reason)

    from ..tools.python_context import (
        describe as describe_python,
        eligible as numeric_ids,
    )

    def recovery_stop(event):
        reason = f"分析停止：{event['operation']} 未取得新证据（{event['code']}）"
        if not work.records:
            raise ValueError(reason)
        # Do not spend another model request after a terminal breaker.
        return work.finish(run, usage, reason=reason)

    python_schema = None
    queue = []
    blocked = False
    repair = False
    from ..agents.harness import ExecutionLoop, TokenLimit

    # Each tick consumes a tool, a plan or a correction. Drain valid batches
    # even when the last plan has been spent.
    cycle = ExecutionLoop(
        work.limits.tools + work.limits.plans + work.limits.corrections,
        remaining=lambda: len(queue) if queue else budget.slots,
        seconds=lambda: remaining,
    )
    i = -1
    for _ in cycle:
        if not queue:
            team.goals.bind(digest([team.workspace.scope, work.preparation]))
            completion = completion_status(work)
            body["goals"] = team.board.progress(work.preparation)
            if budget.slots <= 0 or remaining <= 0:
                break
            slots = budget.slots
            if exploring and final_only:
                break
            team.recovery.bind_scope(work.preparation)
            body["data_scope"] = work.lab.scope() if work.lab else dict(
                root_rows=len(work.df), active=0, active_rows=len(work.df))
            team.recovery.bind_views(work.view_key())
            body["data_scope"]["aggregate"] = "当前全表受控统计，使用 Aggregate。分组均值附 group_sizes，分组条件只填必要分界点。"
            body["unavailable_until_input_changes"] = sorted(team.recovery.blocked)
            facts = team.board.snapshot(work.preparation)["facts"]
            tools = [t for t in work.available()
                     if t.__name__ not in team.recovery.blocked and t.__name__ not in facts]
            reserve = min(work.limits.report, max(1, work.limits.plans // 4))
            if not exploring and completion["primary_candidates"] and (slots <= reserve or remaining <= min(cfg.tool_timeout, cfg.timeout / 5)):
                final_only = True
            if final_only and not exploring:
                if not budget.remaining("report"):
                    return close_report(reason="报告请求预算耗尽")
                budget.usage["report"] += 1
            if final_only or (slots == 1 and not exploring):
                tools = [GenerateReport, Unsupported] if completion["primary_candidates"] else [Unsupported]
            emit("replan" if team.requests else "plan", {"remaining": slots})
            start = time.monotonic() - elapsed(model)
            charge_repair = repair
            before = team.requests
            blocked = False
            try:
                work.df = team.workspace.bind_view(work.df, work.preparation)
                if RunPython in tools:
                    if python_schema is None:
                        python_schema = describe_python(work.python_view())
                    if work.training_view is not None and work.validation_frame is not None:
                        python_schema["validation_fields"] = describe_python(work.python_view("validation_summary"))["fields"]
                    body["python_context"] = dict(
                        python_schema,
                        attempts_left=python_left(),
                        scope=getattr(work, "python_scope", "validation_summary") if work.trained or work.sealed_split else "current_frame",
                    )
                else:
                    body.pop("python_context", None)
                if exploring and work.records:
                    body["evidence_review"] = evidence_review(work)
                tools = planning_tools(work, tools, body)
                body["handoff"] = {
                    "version": work.lab.current if work.lab else 0,
                    "join_keys": work.req.join_keys,
                    "excluded": work.preparation.get("exclude", []),
                    "remaining": {"plans": slots, "tools": budget.remaining("tools")},
                    "completion": completion,
                    "transform_feedback": getattr(work, "transform_feedback", None),
                    "objectives": req.objectives,
                    "final_only": final_only,
                    "last_error": bool(work.trace and work.trace[-1].get("feedback")),
                    "evidence": [[i, record["report"]["task"], context.encode(team.workspace.cards.get(i) and team.workspace.read(i) or record["summary"])[:480]] for i, record in
                                 enumerate(work.records, 1) if record["preparation"] == work.preparation][-10:],
                    "failures": [[t["tool"], str(t["feedback"].get("error", t["feedback"].get("error_code", "")))[:140]]
                                 for t in work.trace if isinstance(t.get("feedback"), dict)][-4:],
                }
                messages[1] = HumanMessage(content=context.encode(body))
                team.current = {
                    "preparation": work.preparation,
                    "trained": work.trained,
                    "handoff": body["handoff"],
                    "scope": lambda: (work.preparation, work.lab.scope() if work.lab else
                                      dict(active=0, active_rows=len(work.df))),
                }
                if "recovery" in body:
                    team.current["recovery"] = body["recovery"]
                msg = team.select(
                    model,
                    messages,
                    tools,
                    cfg,
                    usage,
                    lambda: min(
                        remaining - (time.monotonic() - elapsed(model) - start),
                        cfg.tool_timeout,
                    ),
                    slots - 1,
                    local,
                )
                capacity = budget.remaining("tools")
                if work.records and not exploring and not final_only:
                    capacity = max(1, capacity - reserve)
                queue = batch(msg, tools, capacity)
                messages.append(msg)
                repair = False
            except tool_protocol.ProtocolError as exc:
                issue = tool_protocol.feedback(exc, team.authorized_tools or tools)
                operation = team.active_operation
                event = team.recover(operation, issue["code"], handoff=True, detail=issue["hint"])
                issue["recovery"] = event
                body["recovery"] = event
                emit("tool_repair", issue)
                if event["action"] == "stop" or (
                    event["action"] == "replan" and operation in ("Delegate", "supervisor")
                ):
                    return recovery_stop(event)
                work.trace.append(dict(step=i + 2, tool="Protocol", feedback=issue))
                messages.append(
                    HumanMessage(content=context.encode({"correction": issue}))
                )
                repair = True
                continue
            except TokenLimit as exc:
                if not work.records:
                    raise
                return close_report(reason=str(exc))
            except (APITimeoutError, TimeoutError):
                if not work.records:
                    raise
                return close_report(reason="模型超时")
            except ValueError:
                if not work.records:
                    raise
                return close_report(reason="规划上下文不足")
            finally:
                remaining -= time.monotonic() - elapsed(model) - start
                budget.charge_plan(team.requests - before, before and charge_repair)
        i += 1
        messages_pending = []
        call, issue = queue.pop(0)
        name = call["name"]
        budget.charge_tool()
        emit("tool", {"tool": name, "index": i + 1})
        trace = {"step": i + 1, "tool": name}
        work.trace.append(trace)
        revision = work.lab.current if work.lab else 0
        signature = digest([name, call["args"], work.preparation, revision])
        try:
            if issue:
                raise ValueError(issue)
            if blocked:
                raise ValueError("依赖的数据变换未成功，请按当前字段重新规划")
            if name in team.recovery.blocked:
                raise ValueError("当前操作已熔断，请改用其他方法")
            args = dict(call["args"])
            if name == "GenerateReport":
                if not work.req.checks:
                    args.pop("coverage", None)
                args.pop("method", None)  # Ignore legacy free-form claims.
            if name == "BuildVisualization" and isinstance(args.get("ref"), str):
                from ..reports.visual_design import chart_args

                args = chart_args(work, args)
            team.authorize(name)
            if name == "GenerateReport":
                args = repair_coverage(args)
            action = REGISTRY.validate(work, name, args)
            normalized = computation_key(work, action)
            signature = digest([name, normalized, work.preparation, revision,
                                work.trained, work.view_key() if isinstance(action, RunPython) else None,
                                len(work.records) if isinstance(action, Reference) else None])
            calls.check(signature)
            if isinstance(action, Unsupported):
                raise UnsupportedRequest(action.missing)
            if isinstance(action, AskUser):
                action.check_blocker()
                if work.trained:
                    raise ValueError("已训练，请提交已有结果，后续在新一轮澄清")
                choices = action.options
                if (
                    len(answers) >= 3
                    or len(set(choices)) != len(choices)
                    or any(not x.strip() or len(x) > 70 for x in choices)
                ):
                    raise ValueError("请提供互异的简短选项，最多澄清三次")
                return (
                    "needs_input",
                    {
                        "field": "choice_" + str(len(answers)),
                        "question": action.question,
                        "options": choices,
                    },
                    None,
                )
            if isinstance(action, GenerateReport):
                if team.requires_delegation() and action.plan and getattr(team.job, "role", None) != "report":
                    raise ValueError("图表设计请委派 report，主控仅引用已提交结果")
                primary = work.get(action.ref)
                if primary["preparation"] != work.preparation:
                    raise ValueError("请引用当前版本的证据")
                # Keep chart and supporting refs intact. Only resolve an unambiguous,
                # independently verified primary in this exact revision.
                ready = completion_status(work)["primary_candidates"]
                if (action.ref not in ready and len(ready) == 1 and not action.plan and not exploring
                        and primary["report"]["task"] == "python"
                        and req.task in verifier.MODEL_TASKS and work.get(ready[0])["report"]["task"] == req.task):
                    trace["support_ref"] = action.ref
                    action = action.model_copy(update={"ref": ready[0]})
                    primary = work.get(action.ref)
                    trace["ref"] = action.ref
                coverage = check_results(work, action.coverage)
                if not verifier.verify(req, primary, list(work.df)):
                    review_start = time.monotonic() - elapsed(model)
                    work.requested_charts(action.ref)
                    review_once(work, team, question, model, cfg, usage, remaining, local)
                    team.board.reconcile(work.preparation)
                    remaining -= time.monotonic() - elapsed(model) - review_start
                unresolved = [g["objective"] for g in team.goals.snapshot()
                              if g["state"] in ("partial", "missing", "blocked")]
                unresolved.extend(item["goal"] for item in coverage if not item["ref"])
                if unresolved and not final_only and budget.slots > reserve:
                    raise ValueError("仍缺当前版本证据，请继续委派：" + "、".join(unresolved))
                work.coverage = coverage
                if exploring:
                    work.get(action.ref)
                    if action.review:
                        review = action.review.model_dump()
                        for idx in [action.ref, *action.review.refs]:
                            if work.get(idx)["preparation"] != work.preparation:
                                raise ValueError("请引用当前版本的证据")
                        trace["value_review"] = dict(review, primary_ref=action.ref)
                        work.value_review = trace["value_review"]
                    if action.plan:
                        try:
                            work.charts.insert(
                                0,
                                design(
                                    work.get(action.ref),
                                    action.ref,
                                    "auto",
                                    action.plan,
                                    work,
                                ),
                            )
                        except ValueError as exc:
                            trace["chart_error"] = str(exc)
                    return close_report(action.ref)
                if not action.plan:
                    return work.finish(run, usage, action.ref)
                chart = design(
                    work.get(action.ref), action.ref, "auto", action.plan, work
                )
                work.charts.insert(0, chart)
                try:
                    return work.finish(run, usage, action.ref)
                except ValueError:
                    work.charts.pop(0)
                    raise
            cache = digest(
                [
                    name,
                    normalized,
                    work.view_key() if name == "RunPython" else None,
                    work.preparation,
                    sorted(action.model_fields_set & {"reward", "cost"}),
                ]
            )
            if cache in work.cache and not isinstance(action, TransformFrame):
                obs = dict(work.cache[cache], reused=True)
                trace["cached"] = True
            else:
                if work.planner:
                    work.planner.remaining = remaining
                    spent = work.planner.llm_seconds
                try:
                    training = work.planner and isinstance(action, TrainModels)
                    if training:
                        checkpoint = bind_checkpoint(action)
                    obs = team.execute(name, lambda: work.execute(action), arguments=args)
                    if isinstance(action, (GenerateFeatures, TrainModels)):
                        python_schema = None
                        team.recovery.bind_views(work.view_key())
                    if obs.get("ref"):
                        ref = obs["ref"]
                        if ref in team.workspace.cards:
                            trace["cached"] = True
                            obs = dict(obs, reused=True)
                        card = dict(obs, visual_evidence=descriptors(work.get(ref)))
                        view = work.get(ref)["report"].get("output_view")
                        if view:
                            team.board.remember(work.preparation, "output_view", dict(ref=ref, **view))
                        if name == "Aggregate":
                            items = work.get(ref)["report"]["items"][:12]
                            card["metrics"] = (items if action.op == "metrics" or action.cuts else
                                               [{"value": x["value"]} for x in items])
                        if name == "RunPython":
                            card = dict(metrics=work.get(ref)["report"]["items"][:12], **card)
                        team.workspace.publish(
                            ref,
                            name,
                            work.get(ref),
                            card,
                            ([team.board.snapshot(work.preparation)["facts"]["output_view"]["ref"]]
                             if name == "RunPython" and work.get(ref)["report"].get("input_scope") == "population"
                             else [action.ref] if hasattr(action, "ref") and action.ref in team.workspace.cards else ()),
                            work.preparation, task=team.task,
                        )
                    if training:
                        emit(
                            "table_checkpoint",
                            dict(checkpoint, records=work.records, trace=work.trace),
                        )
                finally:
                    if work.planner:
                        remaining -= work.planner.llm_seconds - spent
                if not isinstance(action, TransformFrame):
                    work.cache[cache] = obs
            if name in WRITE:
                work.coverage = []
                work.prepared = None
                work.transform_feedback = None
                python_schema = None
                # A write invalidates the schema used when the model drafted the batch.
                # Satisfy the provider protocol without running stale actions.
                for pending, _ in queue:
                    deferred = dict(
                        tool=pending["name"],
                        status="deferred",
                        reason="数据版本已改变，本次未执行。请按新字段重新选择操作。",
                    )
                    messages_pending.append(
                        ToolMessage(
                            content=context.encode(deferred), tool_call_id=pending["id"]
                        )
                    )
                    trace.setdefault("deferred", []).append(pending["name"])
                queue.clear()
            if isinstance(action, PrepareDataset):
                body.pop("distribution", None)
                body.update(
                    rows=len(work.df),
                    fields=dict(
                        layout=["列号", "列名", "角色"],
                        columns=[
                            [j, work.safe_name(c), work.roles[j]]
                            for j, c in enumerate(work.df.columns)
                            if work.roles[j] not in ("忽略", "空列")
                        ],
                    ),
                )
            if isinstance(action, TransformFrame):
                body = original_body.copy()
                if obs["version"] == 0 and original_body.get("active_frame"):
                    body.pop("distribution", None)
                    body.update(rows=len(work.df), fields=dict(layout=["列号","列名","角色"],
                                columns=[[f["i"], f["name"], f["role"]] for f in obs["fields"]]))
                if obs["version"]:
                    body.pop("distribution", None)
                    body["rows"] = len(work.df)
                    body["fields"] = dict(
                        layout=["列号", "列名", "角色"],
                        columns=[[f["i"], f["name"], f["role"]] for f in obs["fields"]],
                    )
                    body["frame_sources"] = [
                        dict(
                            source=s["source"], columns=[f["name"] for f in s["fields"]]
                        )
                        for s in obs["sources"][1:]
                    ]
                body["active_frame"] = obs["version"]
                body["available_frames"] = obs["available"]
                messages[1] = HumanMessage(content=context.encode(body))
                trace.update(frame=obs["version"], reused=obs["reused"])
                # The active schema and available versions are already in the pinned body.
                obs = {
                    k: v
                    for k, v in obs.items()
                    if k not in ("fields", "sources", "available")
                }
            trace["ref"] = obs.get("ref")
            if isinstance(action, Analysis):
                trace["task"] = obs.get("task")
                trace["target"] = action.target
        except ValidationError as exc:
            obs = {
                "suggestion": context.encode(tool_protocol.feedback(exc, tools)),
                "invalid": [
                    {"field": e["loc"], "type": e["type"]} for e in exc.errors()[:4]
                ],
            }
        except adaptive.Insufficient as exc:
            obs = {"insufficient": str(exc), "suggestion": "可改用统计分析"}
        except ValueError as exc:
            obs = {
                "error": str(exc)[:140]
                if type(exc) is ValueError
                else "输入不适用于此工具"
            }
            if name == "TransformFrame":
                work.transform_feedback = dict(
                    version=work.lab.current if work.lab else 0,
                    error=obs["error"], committed=False,
                    sources=[dict(source=i, columns=list(frame.columns[:32]))
                             for i, frame in enumerate(work.lab.frames[work.lab.current] if work.lab
                                                       else [clean(work.df, work.roles), *work.aux])])
                obs["suggestion"] = "本次变换未提交。按 transform_feedback 核对来源、键和列名，修正后重交完整步骤。"
            if name == "TrainModels":
                diagnostic = dict(task=work.req.task, rows=len(work.df), roles=work.roles,
                                  version=revision, static_lookup=work.static_lookup,
                                  split=work.req.split_mode, error=obs["error"])
                emit("training_diagnostic", diagnostic)
                obs["suggestion"] = context.encode(diagnostic)
            if name == "RunPython" and not issue and not blocked and work.can_compute():
                view = work.python_view()
                eligible = numeric_ids(view.df, view.roles)
                ids = call["args"].get("columns", [])
                if not isinstance(ids, list) or not all(
                    type(j) in (str, int) for j in ids
                ):
                    ids = []
                positions = {view.df.columns[k]: k for k in eligible}
                ids = [positions.get(j, j if type(j) is int else -1) for j in ids[:12]]
                info = (
                    exc.diagnostic
                    if isinstance(exc, SandboxError)
                    else dict(phase="contract", kind="ValueError")
                )
                obs["diagnostic"] = dict(
                    **info,
                    input_rows=len(view.df),
                    eligible_columns=eligible[:128],
                    selected_columns=ids,
                    missing_by_position=[
                        int(view.df.iloc[:, j].isna().sum()) if j in eligible else None
                        for j in ids
                    ],
                    attempts_left=python_left(),
                )
                if isinstance(exc, SandboxError):
                    obs["error"] = str(exc)
                obs["suggestion"] = (
                    "结合错误位置、上次代码与列映射自行修正，rows 内下标从0按 selected_columns 排列。"
                    "保留原计算目标，不得填造值。有额度可提交修改后的完整代码，否则改用其他证据。"
                )
                if info.get("phase") == "infrastructure":
                    work.allow_code = False
                    obs["diagnostic"]["attempts_left"] = 0
                    obs["suggestion"] = "本轮 Python 隔离进程不可用，请改用其他工具或提交已核验证据。"
                    if info["kind"] == "NestedAppContainer":
                        obs["error"] = "当前进程已在 Windows AppContainer 内，无法嵌套启动。请使用普通用户终端启动 CartScope。"
        except UnsupportedRequest as exc:
            if not exploring and work.records:
                return close_report(reason="仍有未完成项目：" + str(exc)[:100])
            raise ValueError("当前数据无法完成需求：" + str(exc)[:100]) from None
        if "invalid" in obs or "error" in obs or "insufficient" in obs:
            obs = Failure(
                **obs,
                schema_version=1,
                status="error",
                tool=name,
                error_code="invalid_arguments"
                if "invalid" in obs
                else "insufficient_data"
                if "insufficient" in obs
                else "execution_error",
            ).model_dump(mode="json", exclude_none=True)
            trace["feedback"] = obs
            repair = True
            blocked = blocked or name in WRITE
            if not issue and (not blocked or name in WRITE):
                calls.failed.add(signature)
        if not obs.get("error_code"):
            if name == "ProfileDataset" and obs.get("ref"):
                profile = work.get(obs["ref"])["report"]
                team.board.remember(work.preparation, name, dict(
                    ref=obs["ref"], rows=profile["rows"], duplicates=profile["duplicates"],
                    fields=profile["fields"][:32]))
            elif isinstance(action, InferAnalysisTask):
                team.board.remember(work.preparation, name, dict(task=obs["task"], target=obs["target"]))
            elif name in WRITE:
                team.backlog.clear()
                team.recovery.bind_scope(work.preparation)
        # A new result number alone is not evidence of progress.
        error = obs.get("error_code")
        proof = None
        if not error and not trace.get("cached") and not obs.get("reused"):
            if name in WRITE:
                proof = digest(["view", work.preparation, work.lab.current if work.lab else 0])
            elif isinstance(action, InferAnalysisTask):
                proof = digest([name, work.preparation, obs["task"], obs["target"]])
            elif obs.get("ref"):
                proof = digest([work.preparation, revision, context.encode(work.get(obs["ref"])["report"])])
        candidate = obs.get("ref") if not error and name in ("Aggregate", "RunPython") else None
        if (candidate and budget.remaining("tools") and team.job and team.job.role == "analysis"
                and "Aggregate" not in team.recovery.blocked and work.req.metrics_only
                and not work.get(candidate).get("metric_audit", {}).get("verified")):
            canonical = work.canonical_metrics(candidate, team, budget)
            if canonical:
                candidate = canonical["ref"]
                rec = work.get(candidate)
                team.workspace.publish(candidate, "Aggregate", rec,
                    dict(canonical, metrics=rec["report"]["items"]), revision=work.preparation, task=team.task)
                work.trace.append(dict(step=len(work.trace)+1, tool="Aggregate", ref=candidate,
                                       source="independent_recalculation", trigger=obs["ref"]))
        if candidate and verified_delivery(work, team, candidate):
            obs = dict(obs, ref=candidate)
            team.yield_control("数值交付目标已通过本地核验", work.preparation, [candidate])
            work.trace.append(dict(step=len(work.trace)+1, tool="GenerateReport", ref=obs["ref"],
                                   source="metric_contract", skipped=len(queue)))
            emit("observe", {"tool": name, "ref": obs["ref"]})
            return work.finish(run, usage, obs["ref"])
        # A new ref or differently worded purpose does not prove new information.
        if not error and name == "RunPython" and obs.get("ref") and proof:
            result = work.get(obs["ref"])["report"]
            delta = novelty(seen_measurements, [work.preparation, revision, work.view_key()], result, obs["ref"])
            trace["measurements"] = {k: delta[k] for k in ("new", "total", "overlap", "previous")}
            if team.task:
                key = team.task.id
                similar_runs[key] = similar_runs.get(key, 0) + 1 if delta["similar"] else 0
                if delta["similar"]:
                    obs = dict(obs, suggestion="与已有引用的数值高度重合。核对口径，保留差异，优先推进缺失目标。")
                    trace["review_overlap"] = similar_runs[key] >= team.limits.repeat_limit - 1
            obs = dict(obs, measurements=trace["measurements"])
            proof = delta["fingerprint"] if delta["new"] else None
            if not delta["new"]:
                trace["redundant"] = True
                obs["suggestion"] = "同口径下没有新增指标，请按引用复用并检查剩余目标。"
        duplicate = trace.get("redundant") or (proof is not None and proof in team.recovery.evidence)
        event = team.recover(name, error, evidence=proof, signature=signature,
                             reuse=bool(trace.get("cached") or obs.get("reused")),
                             detail=obs.get("error") or obs.get("suggestion") or "")
        if (not queue and not error and (trace.get("cached") or duplicate or obs.get("reused"))
                and team.pending_job and not (event and event["action"] in ("replan", "stop"))):
            obs = dict(obs, reused=True, hint="已复用当前版本成果，可直接引用或继续补充缺失证据")
        if event:
            trace["recovery"] = body["recovery"] = event
            obs = dict(obs, recovery=event)
            if event["repeats"] > 1 or trace.get("cached"):
                trace["repeat"] = obs["repeat"] = True
            if event["action"] == "stop":
                return recovery_stop(event)
            if event["action"] == "replan":
                for pending, _ in queue:
                    messages_pending.append(ToolMessage(
                        content=context.encode(dict(status="deferred", reason="需重新规划")),
                        tool_call_id=pending["id"]))
                queue.clear()
        else:
            body.pop("recovery", None)
        if work.planner and work.trained and obs.get("status") == "ok":
            if isinstance(action, TrainModels):
                audit = work.get(obs["ref"])["report"].get("search")
                if (audit and audit["locked"] and audit["submit_report"] and not work.req.checks
                        and len(req.objectives) <= 1 and not req.constraints and obs["ref"] in completion_status(work)["primary_candidates"]):
                    trace["handoff"] = "GenerateReport"
                    emit("observe", {"tool": name, "ref": obs["ref"]})
                    work.trace.append(
                        {
                            "step": i + 2,
                            "tool": "GenerateReport",
                            "ref": obs["ref"],
                            "source": "FinalizeExperiment",
                        }
                    )
                    return work.finish(run, usage, obs["ref"])
                if audit and audit["locked"]:
                    obs = dict(
                        obs,
                        experiments_locked=True,
                        stop_code=audit["stop_code"],
                        experiment_count=len(audit["experiments"]),
                        included_views=obs["charts"],
                        report_available=True,
                    )
            elif isinstance(action, Reference):
                obs = dict(obs, source_ref=action.ref, report_available=True)
        if not queue and not error and team.pending_job and obs.get("ref"):
            delivered = work.get(obs["ref"])
            if delivered["report"].get("output_view"):
                team.hand_back(work.preparation, "模型已锁定，分组视图可供下游直接分析。")
            elif trace.get("review_overlap"):
                team.hand_back(work.preparation, "连续计算的数值高度重合，已保留全部结果。请核对新增证据并重新分工。",
                               stalled=True, cause="measurement_overlap")
            elif (duplicate or trace.get("cached")) and (not event or event["action"] in ("correct", "change_method")):
                artifact = team.workspace.artifacts.get(obs["ref"])
                if artifact and team.task and artifact.task_id == team.task.id:
                    team.hand_back(work.preparation, "已有等价结果，请核对证据并调度尚未完成的工作。", stalled=True)
        if isinstance(obs.get("ref"), int):
            obs = dict(obs, report_available=True)
            if exploring:
                obs["evidence"] = evidence_card(work, obs["ref"])
            views = descriptors(work.get(obs["ref"]))
            if views:
                obs["visual_evidence"] = views
        emit("observe", {"tool": name, "ref": obs.get("ref")})
        messages.append(
            ToolMessage(
                content=context.encode(
                    dict(
                        obs,
                        remaining=budget.remaining("plans"),
                        tools_left=budget.remaining("tools"),
                    )
                ),
                tool_call_id=call["id"],
            )
        )
        messages.extend(messages_pending)
    return close_report(
        reason="规划时间耗尽" if remaining <= 0 else "规划结束，汇总已有证据"
    )
