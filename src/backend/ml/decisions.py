"""Offline decision agent. Executing a plan requires a separate interactive confirmation."""

import csv
import io
import json
import re
import time
from datetime import date, timedelta
from typing import Literal

from fastapi import APIRouter, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import insert, select, update

from .. import worker
from ..store import digest, ml_plans, ml_private, runs, sessions, uid
from . import profile
from .decision_tools import explore, optimize, predict, review
from .training import calendar, train


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str = Field(min_length=1, max_length=64)


class Plan(Input):
    question: str = Field(min_length=1, max_length=500)
    mode: Literal["history", "forecast"] | None = None
    budget: Literal[10, 20, 30] | None = None
    loss: Literal[0, 0.25, 0.5] | None = None
    target: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)
    day: date | None = None
    parent: str | None = None
    scope: Literal["all", "filtered"] = "all"
    agree90: bool = False
    strict: bool = False
    rounds: Literal[0, 1, 2] = 0
    retrain: bool = False


class Ref(Input):
    plan_hash: str


class Approval(Ref):
    confirmed: Literal[True]


class Export(Input):
    purpose: str = Field(min_length=2, max_length=120)
    confirmed: Literal[True]
    list_hash: str


def own(db, sid, rid):
    r = db.get(runs, rid)
    if r["task"] != "decision" or r["sid"] != sid:
        raise LookupError("会话不可访问该任务")
    return r


def artifact(db, sid, rid):
    if own(db, sid, rid)["status"] != "succeeded":
        raise ValueError("结果尚未发布")
    r = db.get(ml_private, rid)
    data = json.loads(r["body"])
    if r["sid"] != sid or digest(data) != r["checksum"]:
        raise ValueError("快照校验失败")
    return data


def parse(q, body, previous):
    if body.scope != "all" or re.search(
        r"筛选|这几家|这一组|这群|只看|仅限|仅对|高消费|英国|地区|国家|品类|局部|VIP|新客|老客",
        q,
        re.IGNORECASE,
    ):
        raise ValueError("仅支持全店。请保留原筛选，另开全店分析并明确范围。")
    if re.search("下季度|自然季度|下个月", q) and not body.agree90:
        raise ValueError("仅支持未来 90 天，请确认是否接受该周期")
    if re.search(r"(?<![\d.])\d+\s*天", re.sub(r"90\s*天", "", q)):
        raise ValueError("预测周期只支持 90 天")
    mode = body.mode or (
        "forecast"
        if re.search("预测|未来|名单|下季度", q) and "原名单" not in q
        else "history"
        if "历史" in q or "回测" in q
        else previous.get("mode", "history")
    )
    fixed = bool(re.search("原名单|固定名单|不换人", q))

    def get(pattern, field, default=None):
        values = {float(v) for v in re.findall(pattern, q)}
        if len(values) > 1:
            raise ValueError("有多个" + field + "取值，请只选择一个")
        return next(iter(values), default)

    b = get(
        r"(?:预算|联系|覆盖人群|触达|选出|选取|选择|前|top)[^\d，。；]{0,7}(\d+(?:\.\d+)?)\s*%",
        "预算",
        body.budget if body.budget is not None else previous.get("budget"),
    )
    loss = get(
        r"(?:下降|降|损失|容忍|降低|少|最多)[^\d，。；]{0,6}(\d+(?:\.\d+)?)\s*(?:个?百分点|pp|%)",
        "容忍度",
        body.loss if body.loss is not None else previous.get("loss"),
    )
    target = get(
        r"(?:提高|提升|增加|目标)[^\d，。；]{0,5}(\d+(?:\.\d+)?)\s*(?:个?百分点|pp|%)",
        "目标",
        body.target if body.target is not None else previous.get("target", 3),
    )
    if b is None:
        raise ValueError("请补充触达预算，例如 20%")
    if b not in (10, 20, 30):
        raise ValueError("预算仅支持 10%、20%、30%")
    if loss not in (0, 0.25, 0.5):
        raise ValueError("请指定复购最多下降 0、0.25 或 0.5 个百分点")
    if not 0 <= target <= 100:
        raise ValueError("目标超出范围")
    if fixed and (
        mode != "forecast"
        or previous.get("mode") != "forecast"
        or b != previous["budget"]
        or loss != previous["loss"]
        or body.retrain
    ):
        raise ValueError(
            "固定原名单只能沿用同一预测、预算和容忍度。改预算请改用重新排序。"
        )
    return {
        "mode": mode,
        "budget": int(b),
        "loss": int(loss) if not loss else loss,
        "target": target,
        "fixed": fixed,
        "strict": body.strict
        or previous.get("strict", False)
        or bool(re.search("保证|必须|硬约束", q)),
    }


def draft(db, request):
    sid = request.session_id
    v = db.get(sessions, sid)["v"]
    meta = db.dataset(v)
    previous = {}
    if request.parent:
        parent = own(db, sid, request.parent)
        if parent["status"] != "succeeded":
            raise ValueError("请等待父轮完成")
        previous = db.result(request.parent, sid)["plan"]
    q = request.question.strip().lower().replace("％", "%")
    if not q:
        raise ValueError("请填写经营目标")
    args = parse(q, request, previous)
    _days, dev, tests = calendar(meta)
    day = request.day or date.fromisoformat(previous.get("day", meta["last"]))
    if args["mode"] == "history" and str(day) != meta["last"]:
        raise ValueError("三期回测使用版本末日，请选择版本末日")
    if args["mode"] == "forecast" and day < tests[-1] + timedelta(days=90):
        raise ValueError("该日期尚未完成回测观察，请选择更晚预测日")
    if args["fixed"] and (
        str(day) != previous["day"] or args["strict"] != previous["strict"]
    ):
        raise ValueError("不能更改固定名单的日期或策略")
    info = profile(db, v, day)
    if info["blockers"]:
        raise ValueError("、".join(info["blockers"]))
    if not info["budget_sizes"][str(args["budget"])]:
        raise ValueError("当前预算不足一人")
    source = None
    if not request.retrain:
        if previous:
            source = previous.get("source") or request.parent
        else:
            with db.engine.connect() as cx:
                source = cx.scalar(
                    select(runs.c.id)
                    .where(
                        runs.c.task == "ensemble",
                        runs.c.status == "succeeded",
                        runs.c.v == v,
                    )
                    .order_by(runs.c.created.desc())
                    .limit(1)
                )
    reuse = bool(
        source
        and args["mode"] == previous.get("mode") == "forecast"
        and str(day) == previous["day"]
    )
    fits = (
        (0 if source else 35)
        + (7 if args["mode"] == "forecast" and not reuse else 0)
        + 2 * request.rounds
    )
    plan = dict(
        **args,
        sid=sid,
        version=v,
        source_hash=meta["source_hash"],
        question=request.question,
        day=str(day),
        scope="all",
        source=source,
        parent=request.parent,
        reuse_scores=reuse,
        rounds=request.rounds,
        max_fits=fits,
        recipes=[17, 45],
        baseline="X",
        validation=list(map(str, dev)),
        windows=list(map(str, tests)),
        horizon=90,
        profile={
            k: info[k]
            for k in [
                "days",
                "candidates",
                "anonymous_rate",
                "fields",
                "rows",
                "budget_sizes",
            ]
        },
        tools=["ProfileML", "PlanExperiment"]
        + ([] if source else ["RunExperiment"])
        + ["ReviewExperiment"]
        + (["ExploreValidation"] if request.rounds else [])
        + (["Predict90"] if args["mode"] == "forecast" and not reuse else [])
        + ["OptimizeBudget", "ExplainDecision"],
    )
    pid = uid()
    key = digest([pid, plan])
    with db.engine.begin() as cx:
        cx.execute(
            insert(ml_plans).values(
                id=pid, sid=sid, body=plan, checksum=key, created=time.time()
            )
        )
    return {"plan_id": pid, "plan_hash": key, "plan": plan}


def checked(db, pid, sid, key, approved=True):
    row = db.get(ml_plans, pid)
    if row["sid"] != sid:
        raise LookupError("计划不属于本会话")
    plan = row["body"]
    if key != row["checksum"] or key != digest([pid, plan]):
        raise worker.Conflict("计划已变更")
    if approved and not row["approved"]:
        raise worker.Conflict("请先确认计划")
    if (
        db.get(sessions, sid)["v"] != plan["version"]
        or db.dataset(plan["version"])["source_hash"] != plan["source_hash"]
    ):
        raise worker.Conflict("请重新核对数据版本")
    return plan


def execute(db, r, emit):
    payload = r["payload"]
    sid = r["sid"]
    plan = checked(db, payload["plan_id"], sid, payload["plan_hash"])
    v = plan["version"]
    if v != r["v"]:
        raise ValueError("版本不匹配")
    count = 0

    def step(name, info):
        nonlocal count
        if name in ("fit", "validation"):
            count += 1
        if count > plan["max_fits"]:
            raise ValueError("超过批准的拟合次数")
        emit(name, info)

    private = {}
    source = plan["source"]
    if not source:
        report = train(db, v, r["id"], step)
        private["report"] = report
    else:
        record = db.get(runs, source)
        if record["v"] != v or record["status"] != "succeeded":
            raise ValueError("回测尚未发布")
        report = (
            db.result(source)
            if record["task"] == "ensemble"
            else artifact(db, sid, source)["report"]
        )
    if report["version"] != v:
        raise ValueError("回测版本错误")
    emit("ReviewExperiment", {"evidence": report["run"]})
    exploration = None
    if plan["rounds"]:
        exploration = explore(
            db, plan, {k: report[k] for k in ("validation", "training")}, step
        )
    if plan["mode"] == "forecast":
        cache = (
            artifact(db, sid, plan["parent"])["scores"]
            if plan["reuse_scores"]
            else predict(db, plan, report, step)
        )
        result = optimize(plan, report, cache)
        private["scores"] = cache
    else:
        result = review(report, plan)
    emit("ExplainDecision", {"fits": count})
    return {
        "plan": plan,
        "result": result,
        "exploration": exploration,
        "fits": count,
        "plan_hash": payload["plan_hash"],
    }, private


def persist(cx, r, data):
    cx.execute(
        insert(ml_private).values(
            id=r["id"],
            sid=r["sid"],
            body=json.dumps(data, allow_nan=False),
            checksum=digest(data),
            exports=[],
        )
    )


def router(db):
    api = APIRouter(prefix="/ml")

    @api.post("/plans")
    def make(body: Plan):
        return draft(db, body)

    @api.post("/plans/{pid}/confirm")
    def confirm(pid: str, body: Approval):
        checked(db, pid, body.session_id, body.plan_hash, False)
        with db.engine.begin() as cx:
            cx.execute(
                update(ml_plans)
                .where(ml_plans.c.id == pid, ml_plans.c.approved.is_(None))
                .values(approved=time.time())
            )
        return {"approved": True}

    @api.post("/plans/{pid}/runs", status_code=202)
    def start(pid: str, body: Ref):
        plan = checked(db, pid, body.session_id, body.plan_hash)
        return worker.create(
            db,
            "decision",
            {"plan_id": pid, "plan_hash": body.plan_hash},
            sid=body.session_id,
            v=plan["version"],
            parent=plan["parent"],
            idem=pid,
        )

    @api.get("/decisions")
    def history(session_id: str):
        db.get(sessions, session_id)
        with db.engine.connect() as cx:
            rows = cx.execute(
                select(runs.c.id, runs.c.status, runs.c.error, ml_plans.c.body)
                .join(ml_plans, runs.c.payload["plan_id"].as_string() == ml_plans.c.id)
                .where(
                    runs.c.sid == session_id,
                    runs.c.task == "decision",
                    ml_plans.c.sid == session_id,
                )
                .order_by(runs.c.created.desc())
            ).mappings()
            return [
                {
                    "id": r["id"],
                    "status": r["status"],
                    "error": r["error"],
                    "question": r["body"]["question"],
                }
                for r in rows
            ]

    @api.get("/decisions/{rid}")
    def read(rid: str, session_id: str):
        if own(db, session_id, rid)["status"] != "succeeded":
            raise worker.Conflict("结果尚未发布")
        return db.result(rid, session_id)

    @api.post("/decisions/{rid}/export")
    def export(rid: str, body: Export):
        data = read(rid, body.session_id)
        result = data["result"]
        if (
            result["mode"] != "forecast"
            or result["simulation"]
            or result["list_hash"] != body.list_hash
        ):
            raise ValueError("仅允许已确认的基准预测名单")
        scores = artifact(db, body.session_id, rid)["scores"]
        if digest(scores["selected"]) != body.list_hash:
            raise ValueError("名单已变更")
        stream = io.StringIO()
        writer = csv.writer(stream)
        writer.writerow(["customer", "predicted_probability", "expected_amount", "currency"])
        currency = db.dataset(data["plan"]["version"])["currency"]
        chosen = set(scores["selected"])
        for c, p, m in zip(scores["ids"], scores["x"], scores["m"], strict=True):
            if c in chosen:
                writer.writerow(
                    [
                        "'" + c if c.lstrip().startswith(("=", "+", "-", "@")) else c,
                        p,
                        p * m, currency,
                    ]
                )
        if len(body.purpose.strip()) < 2:
            raise ValueError("请填写导出用途")
        with db.engine.begin() as cx:
            logs = cx.scalar(
                select(ml_private.c.exports)
                .where(ml_private.c.id == rid)
                .with_for_update()
            )
            cx.execute(
                update(ml_private)
                .where(ml_private.c.id == rid)
                .values(
                    exports=logs
                    + [
                        {
                            "at": time.time(),
                            "purpose": body.purpose,
                            "checksum": body.list_hash,
                        }
                    ]
                )
            )
        return Response(
            stream.getvalue().encode("utf-8-sig"),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=prediction.csv"},
        )

    return api
