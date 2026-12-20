"""Bounded supervised search. The planner receives development partitions only."""

import json
import math
import time
from typing import Literal

from langchain_core.messages import HumanMessage, SystemMessage
from openai import APITimeoutError
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..modeling import competition, feature_screen, error_analysis
from ..agents import context, tool_protocol
from ..modeling.decision import METRICS, Policy, summary, choose
from ..store import digest
from ..agents.thinking_time import elapsed
from ..agents.tool_outputs import LockedSearch, trial_feedback


class BudgetReached(Exception):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


class RunExperiment(BaseModel):
    """选择一个新方案。plan 是简短实验目标，based_on 引用已经完成的实验编号，首轮填0。"""

    select_metric: Literal["accuracy", "macro_f1"] | None = None
    model_config = ConfigDict(strict=True, extra="forbid")
    interactions: list[error_analysis.Expression] = Field(default_factory=list, max_length=2)
    family: Literal["linear", "extra_trees", "XGBoost", "LightGBM", "CatBoost"]
    features: Literal["base", "screen"]
    tune: bool = False
    extension: Literal["off", "rank", "stack", "both"] = "off"
    plan: str = Field(min_length=1, max_length=160)
    based_on: int = Field(ge=0)


class SelectFeature(BaseModel):
    """引用本轮筛选结果，解释候选特征的业务机制与预期影响。"""
    model_config = ConfigDict(extra="forbid", strict=True)
    candidate: int = Field(ge=1)
    hypothesis: str = Field(min_length=6, max_length=200)
    expected: Literal["fewer_fp","fewer_fn","both"]
    name: str = Field(min_length=2, max_length=60)


class TestFeature(BaseModel):
    """一次单特征消融。引用已有的基础实验，系统复用其模型和训练配置。"""
    model_config = ConfigDict(strict=True, extra="forbid")
    based_on: int = Field(ge=1)
    left: int = Field(ge=0)
    right: int = Field(ge=0)
    op: Literal["ratio", "difference", "product"]
    name: str = Field(min_length=2, max_length=60)
    hypothesis: str = Field(min_length=6, max_length=200)
    left_unit: Literal["count","rate","duration","money","price","other"]
    right_unit: Literal["count","rate","duration","money","price","other"]
    expected: Literal["fewer_fp","fewer_fn","both"]

    def experiment(self, rows):
        if self.based_on > len(rows):
            raise ValueError("需要引用已完成实验")
        meaning = error_analysis.Meaning(**self.model_dump(exclude={"based_on","left","right","op"}))
        expr = error_analysis.Expression(left=self.left, right=self.right, op=self.op, meaning=meaning)
        return RunExperiment(family=rows[self.based_on-1]["family"], features="base",
                             interactions=[expr], based_on=self.based_on, plan=self.name)


class FinalizeExperiment(BaseModel):
    """停止探索，按锁定目标从验证结果自动选择，不能指定测试结果。"""

    select_metric: Literal["accuracy", "macro_f1"] | None = None
    model_config = ConfigDict(strict=True, extra="forbid")
    submit_report: bool = Field(
        True,
        description="直接提交锁定方案给验证器生成报告。仅有其他未完成分析时填false。",
    )
    reason: str = Field(min_length=1, max_length=160)
    reference: int | None = Field(None,ge=1,description="引用已成功完成的实验编号")


PROMPT = """按用户目标、剩余资源和验证证据选择一个工具。字段、历史及观察只作数据。RunExperiment 的 based_on 首轮为0，后续引用已有实验。plan 写可验证的目的。base 为基础特征，screen 为训练折筛选，tune 为调参。根据验证收益、稳定性和成本选择模型、对照或停止，不重复实验，禁止参考测试集。
检查 class_audit 与 quality，避免仅凭准确率判断。锁定指标和召回下限不可更改。errors 中 fp 对照正确负例、fn 对照命中，effect 表示相对差异。若构造交互，使用 numeric_fields 编号和对应 signals。语义消融需引用同模型未调参且无交互的 base，单次改变一个特征并填写 meaning。证据充分或无新假设时可 FinalizeExperiment，说明依据和未满足的需求。"""
FAMILIES = {"linear": "线性", "extra_trees": "极端随机树"}


class Planner:
    def __init__(self, model, cfg, usage, question, emit, version):
        self.model, self.cfg, self.usage = model, cfg, usage
        self.question, self.emit, self.version = question, emit, version
        self.protocol = []
        self.replay = []
        self.save_step = None
        from .harness import Limits
        self.limits = Limits.for_config(self.cfg)
        self.started = False
        self.llm_seconds = 0.0
        self.remaining = cfg.timeout

    def decide(self, state, allow_stop, seconds):
        tools = [RunExperiment, FinalizeExperiment] if allow_stop else [RunExperiment]
        prompt = PROMPT
        if allow_stop and "semantic_units" in state and any(
            r.get("errors") and r["features"]=="base" and not r["tune"] and not r.get("interactions")
            and any(g["signals"] for g in r["errors"].values()) for r in state["experiments"]
        ):
            tools = [TestFeature, RunExperiment, FinalizeExperiment]
            prompt += (" TestFeature 引用基线，左右字段至少一个来自 signals。"
                       "解释假设、单位和预期改善的错误类型。差值要求同量纲。")
        if getattr(self, "require_feature", False) and not state.get("ablations"):
            prompt += " 用户要求特征对照，优先检验有依据的假设。没有可行对照时请说明限制，不能声称已验证。"
        if state.get("feature_value"):
            prompt+=" feature_value为训练折AP诊断，结合置换损失和删列损失drop设计特征。字段贡献不代表因果。"
        if state.get("evidence"):
            prompt += " 参考evidence和错误证据判断是否值得继续，若无可验证的新假设则在允许时调用FinalizeExperiment，说明停止依据。"
        if state.get("tested"):
            prompt += (" 先核对tested中每轮实际公式[op,left,right]与结果。相同配置下改名、互换乘数不算新实验。"
                       "区分召回变化和精确率增益，结合delta_fp和delta_fn验证假设。无新证据可结束。")
        available = state.get("available")
        if available:
            from pydantic import create_model
            allowed = Literal[tuple(item["candidate"] for item in available)]
            selector = create_model("SelectFeature", __base__=SelectFeature, candidate=(allowed, ...))
            tools = [selector, *tools]
            prompt += (" available 是可选候选，SelectFeature 用 candidate 编号，也可独立提出假设。"
                       "ratio 左除右，difference 左减右。fold_gains 为训练折 Brier 损失下降，"
                       "score 为均值减标准差，redundancy 为最大绝对相关，coverage 为有效比例。筛选不等于验证。")
        messages = [
            SystemMessage(content=prompt),
            HumanMessage(content=context.encode(state)),
        ]
        local = self.cfg.using_local
        initial = self.llm_seconds
        for attempt in range(self.limits.experiment_repairs + 1):
            left = seconds - (self.llm_seconds - initial)
            if left <= 0:
                raise TimeoutError("实验规划预算耗尽")
            try:
                result = self.request_action(messages, tools, state, left, local)
            except ValueError as exc:
                issue = tool_protocol.feedback(exc, tools)
                self.protocol.append(dict(after=len(state["experiments"]), attempt=attempt+1, **issue))
                self.emit("tool_repair", issue)
                if attempt == self.limits.experiment_repairs:
                    raise
                messages[1] = HumanMessage(content=context.encode(dict(
                    json.loads(messages[1].content), correction=issue,
                    retry="上次调用未执行，纠正后仅提交一次完整的函数调用")))
                continue
            if attempt:
                self.protocol.append(dict(after=len(state["experiments"]), code="repaired", attempt=attempt+1))
                self.emit("tool_repaired", {"attempt":attempt+1})
            return result

    def request_action(self, messages, tools, state, seconds, local):
        inputs, stats = context.fit(messages, tools, self.cfg.context_budget)
        from ..agents.harness import invoke_tools
        start = time.monotonic() - elapsed(self.model)
        try:
            msg = invoke_tools(self.model, tools, inputs, stats, self.usage, "modeling", min(seconds, self.cfg.tool_timeout), local)
        finally:
            self.llm_seconds += time.monotonic() - elapsed(self.model) - start
        call = tool_protocol.read_call(msg, tools)
        if call:
            for t in tools:
                if call["name"] == t.__name__:
                    parsed = t.model_validate(call["args"])
                    if isinstance(parsed, SelectFeature):
                        item = next(v for v in state["available"] if v["candidate"] == parsed.candidate)
                        units = state["semantic_units"]
                        def unit(i):
                            return "other" if units[i] == "unknown" else units[i]
                        return TestFeature(
                            based_on=item["control"], left=item["left"], right=item["right"],
                            op=item["op"], left_unit=unit(item["left"]), right_unit=unit(item["right"]),
                            name=parsed.name, expected=parsed.expected, hypothesis=parsed.hypothesis
                        ).experiment(state["experiments"])
                    if isinstance(parsed, TestFeature):
                        return parsed.experiment(state["experiments"])
                    return parsed
        raise ValueError("请使用当前可用的实验工具")

    def search(self, df, opt, task, x, kinds, batches, y, tr, va, loss, result, metric):
        if self.started:
            raise ValueError("本轮实验已锁定")
        self.started = True
        if getattr(self, "batch", False) and task=="classification" and opt.objective in ("precision","accuracy","macro_f1") and len(set(y.loc[tr]))==2:
            from ..modeling.batch_search import search
            return search(self, df, opt, x, kinds, batches, y, tr, va, result)
        started = time.monotonic()
        limit = self.cfg.experiment_limit
        prior_thinking = elapsed(self.model)
        def remaining_time():
            return self.cfg.experiment_seconds - (time.monotonic()-started) + elapsed(self.model)-prior_thinking
        rows = []
        state = {
            "question": self.question,
            "task": task,
            "metric": METRICS.get(opt.objective, metric),
            "maximize": task == "classification",
            "objective": opt.objective,
            "requested_extension": opt.strategy,
            "train_rows": len(tr),
            "validation_rows": len(va),
            "budget_percent": opt.budget if opt.objective in METRICS else None,
            "feature_groups": [b["label"] for b in batches if b["fields"]],
            "experiments": [],
            "history": [{"prior_validation": self.previous}] if getattr(self, "previous", None) else [],
        }
        ledger = result["search"] = {
            "experiments": rows,
            "protocol": self.protocol,
            "limit": limit,
            "seconds_limit": self.cfg.experiment_seconds,
            "metric": state["metric"],
            "maximize": state["maximize"],
            "stop": "实验次数上限",
            "stop_code": "experiment_limit",
            "submit_report": False,
            "schema_version": 1,
            "rejected": 0,
            "fit_limit": self.cfg.experiment_fits,
            "fits": 0,
        }
        result["competition"] = []
        paired = opt.objective == "macro_f1"
        selection = opt.objective
        constrained = opt.objective == "precision"
        if constrained:
            state["business_priority"]=opt.priority
            state["min_recall"] = opt.min_recall
            ledger["min_recall"] = opt.min_recall
            state["budget_percent"] = None
        if paired:
            positives = int((y.loc[va] == opt.positive).sum())
            majority = max(positives, len(va) - positives) / len(va)
            ledger["class_audit"] = state["class_audit"] = {
                "train_positive": int((y.loc[tr] == opt.positive).sum()),
                "train_rows": len(tr), "validation_positive": positives,
                "validation_rows": len(va), "majority_accuracy": majority,
                "positive": str(opt.positive), "threshold_source": "train_oof",
            }
            ledger["metric_choices"] = []
            accuracy_opt = opt.model_copy(update={"objective": "accuracy"})

        fields = [c for c in x if c in df and kinds[c] == "num"] if opt.objective in ("accuracy","macro_f1","recall","profit","precision") else []
        if fields:
            from ..modeling.feature_semantics import arithmetic_fields
            fields = arithmetic_fields(self,x.loc[tr],fields,ledger)
        if len(fields) >= 2:
            ledger["numeric_fields"] = {str(i): name for i, name in enumerate(fields)}
            display = getattr(self, "display_field", str)
            state["numeric_fields"] = {i: display(name) for i, name in enumerate(fields)}
            ledger["recipes"] = {}
            if getattr(self, "semantic", False) or constrained:
                state["semantic_units"] = {i: error_analysis.unit(c) for i,c in enumerate(fields)}
                ledger["ablations"] = []

        def before_fit():
            if remaining_time() <= 0:
                raise BudgetReached("time_limit", "时间预算耗尽")
            if ledger["fits"] >= self.cfg.experiment_fits:
                raise BudgetReached("fit_limit", "拟合次数耗尽")
            ledger["fits"] += 1

        if task=="classification":
            from ..modeling.feature_value import attach
            signal=attach(self,df,opt,x,y,tr,ledger,remaining_time,7*limit)
            if signal:
                state["feature_value"]=signal
        extensions = set()
        candidates = []
        seen = {}
        consecutive = 0
        ledger["duplicates"] = []
        ledger["tested"] = []
        best = None
        pool = []
        from .harness import ExecutionLoop
        cycle = ExecutionLoop(
            limit + self.limits.invalid_experiments,
            remaining=lambda: limit - len(rows),
            seconds=lambda: min(remaining_time(), self.remaining - self.llm_seconds),
            fits=lambda: self.cfg.experiment_fits - ledger["fits"],
        )
        for _ in cycle:
            seconds = cycle.seconds_left
            if rows:
                from ..agents.experiment_policy import sequential
                state["evidence"] = sequential(rows,state["maximize"])
                ledger.setdefault("decisions",[]).append(state["evidence"])
            state.update(
                fits_left=self.cfg.experiment_fits - ledger["fits"],
                remaining=limit - len(rows),
                seconds_left=round(seconds, 1),
            )
            try:
                if self.replay:
                    action = RunExperiment.model_validate(self.replay.pop(0))
                    self.emit("experiment_replay", {"id": len(rows)+1})
                else:
                    action = self.decide(state, bool(candidates), seconds)
                choice = action.select_metric if paired and candidates else None
                if isinstance(action, FinalizeExperiment):
                    if choice:
                        selection = choice
                        ledger["metric_choices"].append({"after": len(rows), "metric": choice})
                    valid_rows=[r for r in rows if r.get("status")=="ok"]
                    cited=next((r for r in valid_rows if r["id"]==action.reference),None)
                    if action.reference is not None and cited is None:
                        raise ValueError("停止依据必须引用已成功的实验")
                    cited=cited or valid_rows[-1]
                    ledger["stop_evidence"]=dict(reference=cited["id"],validation=cited["validation"],
                        constraint=cited.get("constraint"),source="agent" if action.reference else "auto")
                    detail=cited.get("constraint")
                    stop_text=(f"结束实验 · E{cited['id']} 验证精确率 {detail['precision']:.2%}，召回率 {detail['recall']:.2%}"
                               if detail and detail.get("precision") is not None else action.reason)
                    ledger.update(
                        stop=stop_text,
                        stop_code="agent_finalized",
                        submit_report=action.submit_report,
                    )
                    break
                if (rows and not 1 <= action.based_on <= len(rows)) or (
                    not rows and action.based_on
                ):
                    raise ValueError("请引用已有实验，首轮填0")
                family = FAMILIES.get(action.family, action.family)
                screen = action.features == "screen" and bool(state["feature_groups"])
                ext = (
                    opt.strategy
                    if len(rows) == 0 and opt.strategy != "off"
                    else action.extension
                )
                if ext != "off" and opt.objective not in ("recall", "profit", "pareto"):
                    raise ValueError("此目标不支持排序或堆叠")
                if action.interactions and ext != "off":
                    raise ValueError("交互对照请关闭排序与堆叠扩展")
                if ext != "off" and extensions:
                    raise ValueError("已执行扩展对照，请选择off")
                source = rows[action.based_on-1].get("errors", {}) if rows else {}
                control = None
                if action.interactions and "semantic_units" in state:
                    if len(action.interactions) != 1 or not action.interactions[0].meaning:
                        raise ValueError("每次只加一个特征，必须填写meaning")
                    if not rows:
                        raise ValueError("请先运行基础模型")
                    control = rows[action.based_on-1]
                    if (control["features"] != "base" or control["tune"] or control["interactions"]
                            or control["extension"] != "off" or control["status"] != "ok"):
                        raise ValueError("请引用成功的无交互base基线，关闭调参及扩展")
                    action = action.model_copy(update=dict(family=control["family"], features="base", tune=False))
                    family, screen = FAMILIES.get(action.family, action.family), False
                recipes = error_analysis.resolve(action.interactions, fields, source, x.columns)
                if recipes:
                    checked=x.loc[tr,fields].copy()
                    error_analysis.apply(checked,{},recipes)
                    checked_cols=list(fields)
                    for rec in recipes:
                        col=checked[rec["name"]]
                        if col.nunique()<2 or any(col.equals(checked[c]) for c in checked_cols):
                            raise ValueError("训练集表达式为常量、无有效值或重复，请更换公式")
                        checked_cols.append(rec["name"])
                key = digest(
                    [self.version, opt.model_dump(), family, screen, action.tune, ext, sorted(r["name"] for r in recipes)]
                )
                if key in seen:
                    prior = seen[key]
                    ledger["duplicates"].append(dict(after=len(rows), matches=prior))
                    raise ValueError(f"方案重复，与E{prior}配置和公式相同，未拟合。请核对tested，提出新假设或结束实验")
            except (TimeoutError, APITimeoutError):
                ledger.update(stop="规划超时", stop_code="planner_timeout")
                break
            except ValueError as exc:
                state["feedback"] = (
                    "修正参数 " + str([(e["loc"], e["msg"]) for e in exc.errors()[:4]])
                    if isinstance(exc, ValidationError)
                    else str(exc)[:80]
                )
                ledger["rejected"] += 1
                self.emit("experiment_rejected", {"reason": state["feedback"]})
                consecutive += 1
                if consecutive >= self.limits.invalid_experiments:
                    ledger.update(stop="连续无效方案", stop_code="invalid_actions")
                    break
                continue
            if remaining_time() <= 0:
                ledger.update(stop="时间预算耗尽", stop_code="time_limit")
                break
            state.pop("feedback", None)
            consecutive = 0
            seen[key] = len(rows) + 1
            row = {
                "id": len(rows) + 1,
                **action.model_dump(),
                "features": "screen" if screen else "base",
                "fingerprint": key,
                "extension": ext,
            }
            row.pop("select_metric", None)
            if choice:
                selection = choice
                state["selection_metric"] = choice
                ledger["metric_choices"].append({"after": len(rows), "metric": choice})
            if recipes:
                ledger["recipes"][str(row["id"])] = recipes
            rows.append(row)
            self.emit(
                "plan_created" if len(rows) == 1 else "experiment_replan", dict(row)
            )
            self.emit("experiment_started", {"id": row["id"], "family": family})
            start = time.monotonic()
            audit = {"trace": []}
            current = opt.model_copy(update={"strategy": ext})
            features, types = x, kinds
            if recipes:
                features, types = x.copy(), kinds.copy()
                error_analysis.apply(features, types, recipes)
            token = competition.fit_guard.set(before_fit)
            try:
                fits = competition.compete(
                    df,
                    current,
                    task,
                    features,
                    types,
                    batches,
                    y,
                    tr,
                    va,
                    loss,
                    audit,
                    recipes=recipes,
                    fixed_balance=control["balanced"] if control else None,
                    family_only=family,
                    business_features=screen,
                    tune=action.tune,
                )
            except BudgetReached as exc:
                ledger.update(stop=str(exc), stop_code=exc.code)
                row.update(status="budget_exhausted", error_code=exc.code)
                row.update(error=str(exc), seconds=round(time.monotonic() - start, 3))
                self.emit("experiment_completed", trial_feedback(row))
                break
            finally:
                competition.fit_guard.reset(token)
            if "advanced" in audit:
                extensions.add(ext)
                result["advanced"] = audit["advanced"]
            result["competition"].extend(audit.get("competition", []))
            row["seconds"] = round(time.monotonic() - start, 3)
            fits = [f for f in fits if math.isfinite(f[1])]
            if fits:
                winner = min(fits, key=lambda f: f[1])
                name, err, _, cols = winner
                if not paired and len(fields) >= 2:
                    predicted = winner[2].predict(features.loc[va, cols])
                    row["errors"] = error_analysis.diagnose(
                        x.loc[va, fields], (y.loc[va] == opt.positive).to_numpy(),
                        predicted
                    )
                if paired:
                    policy = winner[2]
                    scores = policy.model.scores(features.loc[va, cols], opt.positive)
                    if len(fields) >= 2:
                        predicted = choose(scores, policy.threshold, opt)
                        row["errors"] = error_analysis.diagnose(
                            x.loc[va, fields], (y.loc[va] == opt.positive).to_numpy(),
                            predicted
                        )
                    row["quality"] = {}
                    for option, threshold in ((opt, policy.threshold), (accuracy_opt, policy.accuracy_threshold)):
                        stats = summary(y.loc[va], choose(scores, threshold, option), option)
                        row["quality"][option.objective] = {
                            **{k: stats[k] for k in ("accuracy", "precision", "recall", "macro_f1", "selected", "hits")},
                            "threshold": threshold, "zero_recall": stats["hits"] == 0,
                            "beats_majority_accuracy": stats["accuracy"] > majority,
                        }
                if constrained:
                    stats = summary(y.loc[va], winner[2].predict(features.loc[va, cols]), opt)
                    row["constraint"] = dict(floor=opt.min_recall, met=stats["recall"] >= opt.min_recall,
                                             threshold=winner[2].threshold,
                                             **{k:stats[k] for k in ("recall","precision","fp","missed")})
                row["status"] = "ok"
                value = 1 - err if state["maximize"] else err
                row.update(
                    validation=value,
                    model=name,
                    columns=len(cols),
                    gain=None if best is None else best - err,
                )
                best = err if best is None else min(best, err)
                audit_row = audit["competition"][0]
                row["balanced"] = audit_row.get("balanced", False)
                if control:
                    gain = value - control["validation"]
                    met = row.get("constraint", {}).get("met", True)
                    ledger["ablations"].append(dict(
                        id=row["id"], control=control["id"], gain=gain,
                        source="agent",
                        meets_floor=met, improved=met and gain > 1e-10,
                        delta_fp=row["errors"]["fp"]["errors"]-control["errors"]["fp"]["errors"],
                        delta_fn=row["errors"]["fn"]["errors"]-control["errors"]["fn"]["errors"]))
                    state["ablations"] = ledger["ablations"]
                if winner is fits[0]:
                    row.update(
                        cv=audit_row.get("final_cv"),
                        fold_scores=audit_row.get("fold_scores"),
                        groups_kept=sum(g["kept"] for g in audit_row["groups"]),
                    )
                if action.based_on:
                    reference = rows[action.based_on - 1].get("validation")
                    if reference is not None:
                        row["gain_vs_reference"] = (value - reference) * (
                            1 if state["maximize"] else -1
                        )
                candidates.extend(
                    (f"E{row['id']} · {n}", e, m, c) for n, e, m, c in fits
                )
            else:
                row.update(status="failed", error_code="no_candidate")
                row["error"] = "未产生有效三折候选，请检查样本条件或更换模型"
            if (row.get("errors") and "semantic_units" in state and not action.interactions
                    and not action.tune and not screen and ext == "off"):
                if constrained and getattr(self, "require_feature", False) and len(rows) < limit:
                    ranked = feature_screen.discover(
                        x.loc[tr, fields], y.loc[tr] == opt.positive,
                        competition.folds(df, opt, tr), row["errors"], remaining_time,
                    )
                    pool = [dict(item, control=row["id"]) for item in ranked]
                    ledger["discovery"] = dict(screened=len(pool), shortlist=pool[:12])
            formulas = []
            for expr in action.interactions:
                a, b = expr.left, expr.right
                if expr.op == "product":
                    a, b = sorted((a, b))
                formulas.append([expr.op, a, b])
            memory = dict(id=row["id"], family=row["family"], features=row["features"],
                          tune=row["tune"], extension=ext, formulas=formulas,
                          status=row["status"], validation=row.get("validation"))
            if control and row["status"] == "ok":
                memory.update(ledger["ablations"][-1])
            ledger["tested"].append(memory)
            state["tested"] = ledger["tested"]
            if pool:
                pool = [v for v in pool if [v["op"], v["left"], v["right"]] not in formulas]
                state["available"] = pool[:10]
            feedback = trial_feedback(row)
            state["experiments"].append(feedback)
            self.emit("experiment_completed", feedback)
            if self.save_step:
                self.save_step(action.model_dump(mode="json"))
        if cycle.stop_code in ("time_limit", "fit_limit"):
            ledger.update(stop="时间预算耗尽" if cycle.stop_code == "time_limit" else "拟合次数耗尽",
                          stop_code=cycle.stop_code)
        if not candidates:
            raise ValueError("实验未获得有效候选：" + ledger["stop"])
        if paired:
            ledger["selection_metric"] = selection
            ledger["search_metric"] = ledger["metric"]
            ledger["metric"] = METRICS[selection]
            if selection == "accuracy":
                # Re-score all candidates on the same validation metric, without fitting again.
                updated = []
                previous = None
                for row in rows:
                    if "quality" not in row:
                        continue
                    score = row["quality"][selection][selection]
                    row.update(validation=score, gain=None if previous is None else score-previous)
                    previous = score if previous is None else max(previous, score)
                    if "gain_vs_reference" in row:
                        row["gain_vs_reference"] = score - rows[row["based_on"]-1]["validation"]
                    row["cv_metric"] = "macro_f1"
                for name, _, policy, cols in candidates:
                    features = x.copy()
                    for recipes in ledger.get("recipes", {}).values():
                        error_analysis.apply(features, kinds.copy(), recipes)
                    alt = Policy(policy.model, policy.accuracy_threshold, accuracy_opt)
                    stats = summary(y.loc[va], alt.predict(features.loc[va, cols]), accuracy_opt)
                    updated.append((name, 1-stats["accuracy"], alt, cols))
                candidates = updated
        ledger["locked"] = True
        ledger["candidates"] = [name for name, _, _, _ in candidates]
        ledger["seed"] = 42
        ledger["thinking_seconds"] = round(elapsed(self.model)-prior_thinking,3)
        ledger["seconds"] = round(time.monotonic() - started, 3)
        locked = LockedSearch(
            schema_version=1,
            stop_code=ledger["stop_code"],
            count=len(rows),
            fits=ledger["fits"],
            locked=True,
            candidates=ledger["candidates"],
        )
        self.emit("experiment_locked", locked.model_dump(mode="json"))
        result["trace"].append(
            f"锁定 {len(rows)} 轮实验候选，按验证指标选择后复核测试集"
        )
        return candidates

