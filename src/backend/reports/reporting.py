"""Conversation read model, comparable values and saved report views."""

import time
from collections import defaultdict
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import JSON, cast, delete, func, insert, select

from ..analysis.analytics import fmt
from ..agents.planning import METRICS
from ..store import events, reports, results, runs, sessions, uid


class ReportView(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=120)
    turn: str
    baseline: str | None = None
    chart: Literal["瀑布图", "柱状图", "折线图", "留存矩阵", ""] = ""
    panel: Literal["图表", "明细", "结果对比", "核验与 SQL", "执行过程"]
    metric: str = Field(default="", max_length=128)
    offset: int = Field(default=0, ge=0, multiple_of=500)
    row: int = Field(default=0, ge=0)
    baseline_evidence: bool = False
    comparison_offset: int = Field(default=0, ge=0, multiple_of=50)


def thread(db, sid):
    db.get(sessions, sid)
    # Project just the conclusion. Avoid loading full evidence for every turn.
    claim = func.json_extract(results.c.body, "$.claim")
    if db.dialect == "postgresql":
        claim = cast(results.c.body, JSON)["claim"].as_string()
    elif db.dialect == "mysql":
        claim = func.json_unquote(claim)
    scope = (runs.c.sid == sid) & (runs.c.task == "ask")
    stmt = (
        select(
            runs.c.id,
            runs.c.payload,
            runs.c.status,
            runs.c.parent,
            runs.c.error, runs.c.reply,
            claim.label("claim"),
        )
        .outerjoin(results, results.c.id == runs.c.id)
        .where(scope)
        .order_by(runs.c.created, runs.c.id)
    )
    traces = defaultdict(list)
    with db.engine.connect() as cx:
        for e in cx.execute(
            select(events.c.rid, events.c.name, events.c.info)
            .join(runs, runs.c.id == events.c.rid)
            .where(scope)
            .order_by(events.c.rid, events.c.seq)
        ):
            if e.name in {
                "resolve",
                "plan",
                "validate",
                "run_query",
                "tool",
                "observe",
                "replan",
                "repair",
                "verify",
                "restored",
                "needs_input",
            }:
                traces[e.rid].append(
                    dict(
                        name=e.name,
                        **{
                            k: e.info[k]
                            for k in ("tool", "rows", "dimension")
                            if k in e.info
                        },
                    )
                )
        return [
            dict(
                id=r.id,
                question=r.payload["question"],
                status=r.status,
                parent=r.parent,
                claim=r.claim,
                error=r.error,
                failure_report=(r.reply or {}).get("failure_report"),
                steps=traces[r.id],
                answers=r.payload.get("answers", {}),
                hosted=bool(r.payload.get("allow_hosted")),
            )
            for r in cx.execute(stmt)
        ]


def check_turn(db, rid, sid=None):
    run = db.get(runs, rid)
    if run["task"] != "ask" or run["status"] not in ("succeeded", "empty"):
        raise ValueError("只支持已完成的问数结果")
    data = db.result(rid, sid or run["sid"])
    if run["v"] != data["version_id"]:
        raise ValueError("结果版本不一致")
    return run, data


def differences(current, baseline, start=0):
    """Compare displayed values only, never infer a zero from a missing entity."""
    p, q = current["plan"], baseline["plan"]
    reason = ""
    dim = p["dimension"]
    keys = [k for k in p["metrics"] if k in q["metrics"] and k in METRICS]
    if p["operation"] in ("sql", "retention") or q["operation"] in ("sql", "retention"):
        reason = "自由 SQL 或留存矩阵的统计口径需单独核对。"
    elif dim != q["dimension"] or not keys:
        reason = "两轮分组维度不同或没有共同指标。"
    elif dim in ("customer", "invoice"):
        reason = "脱敏序号和单据不按行号配对。"
    if reason:
        return dict(rows=[], total=0, reason=reason)
    old = {r["entity"]: (i, r) for i, r in enumerate(baseline["rows"])}
    pairs = []
    for i, row in enumerate(current["rows"]):
        if row["entity"] not in old:
            continue
        j, prior = old[row["entity"]]
        for key in keys:
            a, b = row.get(key), prior.get(key)
            if a is None or b is None:
                continue
            delta = Decimal(str(a)) - Decimal(str(b))
            pairs.append(
                dict(
                    entity=row["entity"],
                    metric=key,
                    current=a,
                    baseline=b,
                    delta=fmt(delta)
                    if key not in ("units", "customers", "orders")
                    else str(int(delta)),
                    row=i,
                    base_row=j,
                )
            )
    return dict(
        rows=pairs[start : start + 50],
        total=len(pairs),
        reason="" if pairs else "没有可配对的分组和非空指标。",
    )


def router(db):
    api = APIRouter()

    @api.get("/results/{rid}/comparison")
    def compare(rid: str, baseline: str, cursor: int = Query(0, ge=0)):
        run, current = check_turn(db, rid)
        if baseline == rid:
            raise ValueError("请选择另一轮作为对照")
        base_run, other = check_turn(db, baseline, run["sid"])
        if base_run["v"] != run["v"]:
            raise ValueError("不能跨数据版本对比")
        return dict(
            **differences(current, other, cursor),
            baseline=baseline,
            plan=other["plan"],
            count=len(other["rows"]),
            claim=other["claim"],
        )

    @api.get("/reports")
    def saved(version_id: str):
        db.dataset(version_id)
        with db.engine.connect() as cx:
            return [
                dict(r)
                for r in cx.execute(
                    select(reports)
                    .where(reports.c.v == version_id)
                    .order_by(reports.c.created.desc())
                ).mappings()
            ]

    @api.post("/reports", status_code=201)
    def save(body: ReportView):
        run, data = check_turn(db, body.turn)
        if (
            not data["rows"]
            or body.offset >= len(data["rows"])
            or (not body.baseline_evidence and body.row >= len(data["rows"]))
        ):
            raise ValueError("当前没有可保存的数据行")
        if body.baseline_evidence and (not body.baseline or body.panel != "核验与 SQL"):
            raise ValueError("缺少对照报告依据")
        if body.panel == "结果对比" and not body.baseline:
            raise ValueError("请选择对照轮次")
        if body.baseline:
            pair = compare(body.turn, body.baseline, body.comparison_offset)
            if body.baseline_evidence and body.row >= pair["count"]:
                raise ValueError("对照行超出范围")
            if body.comparison_offset and body.comparison_offset >= pair["total"]:
                raise ValueError("对比页已超出范围")
        record = dict(
            id=uid(),
            title=body.title,
            sid=run["sid"],
            v=run["v"],
            view=body.model_dump(exclude={"title"}),
            created=time.time(),
        )
        with db.engine.begin() as cx:
            if not cx.scalar(
                select(sessions.c.id)
                .where(sessions.c.id == run["sid"])
                .with_for_update()
            ):
                raise LookupError
            cx.execute(insert(reports).values(**record))
        return record

    @api.delete("/reports/{ident}")
    def remove(ident: str):
        with db.engine.begin() as cx:
            if not cx.execute(delete(reports).where(reports.c.id == ident)).rowcount:
                raise LookupError
        return dict(deleted=ident)

    return api
