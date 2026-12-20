import time
from decimal import Decimal as D
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from ..analysis import facts
from ..analysis.analytics import Query, diagnose, display, fmt, retention
from ..agents.context import changes, validate_cohort
from ..agents.planning import METRICS, Clarify, plan
from ..store import digest


def check(ok, reason):
    if not ok:
        raise ValueError("核验未通过，已停止导出。" + reason)


def verify(data):
    _verify_numbers(data)
    if data.get("audit"):
        facts.validate(data)
        check(data["claim"] == conclusion(data), "报告正文不一致")


def _verify_numbers(data):
    p = data["plan"]
    evidence = data["evidence"]
    check(bool(evidence), "缺少查询记录")
    for ev in evidence:
        check(ev["params"]["v"] == data["version_id"], "版本冲突")
    ev = evidence[data["source"]]
    raw = ev["raw"]
    if p["operation"] == "insight":
        check(
            raw == data["rows"]
            and all(ev["params"].get(k) == p[k] for k in ("method", "start", "end")),
            "分析快照冲突",
        )
        return
    if p["operation"] == "sql":
        check(
            raw == data["rows"] and ev.get("replay_hash") == digest(raw),
            "SQL 重放不一致",
        )
        return
    if p["operation"] == "retention":
        from datetime import date

        from ..agents.planning import month_end, month_start

        for row in data["rows"]:
            cohort = raw[row["entity"]]
            check(len(cohort[row["entity"]]) == row["size"], "首购组人数")
            target = month_start(
                date.fromisoformat(row["entity"] + "-01"), row["offset"]
            )
            mature = month_end(target) <= date.fromisoformat(p["end"])
            expected = len(cohort.get(str(target)[:7], [])) if mature else None
            check(
                row["count"] == expected and (mature or row["rate"] is None),
                "回购人数或观察窗口",
            )
            if row["count"] is not None:
                check(
                    fmt(D(100) * row["count"] / row["size"]) == row["rate"], "留存分母"
                )
        return
    check(display(p, raw) == data["rows"], "数值、排序或分母变化")
    facts.recalculate(data, raw)
    diag = data.get("diagnosis", {})
    if "net_change" not in diag:
        return

    def amount(span, field):
        return D(raw[span]["合计"][field]) / 1000000

    sale = amount("current", "gross") - amount("base", "gross")
    cancel = amount("base", "cancels") - amount("current", "cancels")

    def equal(a, b):
        check(abs(a - b) <= D("0.01"), "金额无法对账")

    equal(D(diag["gross_change"]), sale)
    equal(D(diag["cancel_effect"]), cancel)
    equal(D(diag["net_change"]), sale + cancel)
    if "order_effect" in diag:
        equal(D(diag["order_effect"]) + D(diag["aov_effect"]), sale)
    for name, expected in [
        ("products", sale),
        ("cancellations", -cancel),
        ("buyers", D(raw["current"]["合计"]["orders"] - raw["base"]["合计"]["orders"])),
    ]:
        if name in diag:
            equal(sum(D(r["change"]) for r in diag[name]), expected)
    if "selected" in diag:
        check(diag["selected"] == data["new_members"], "客户名单不一致")
        check(data["member_hash"] == digest(sorted(diag["selected"])), "名单摘要不一致")
        buyer_groups = next(
            ev["raw"] for ev in evidence if ev.get("dimension") == "customer"
        )
        leaders = sorted(
            (k for k, r in buyer_groups["base"].items() if r["gross"]),
            key=lambda k: (-buyer_groups["base"][k]["gross"], k),
        )[:5]
        check(leaders == diag["selected"], "基期客户排名不一致")
        for span in ["current", "base"]:
            values = buyer_groups[span]
            independent = (
                sum(
                    D(values[k]["gross"] - values[k]["cancels"])
                    for k in leaders
                    if k in values
                )
                / 1000000
            )
            equal(D(diag[span]["top"]), independent)
            equal(
                D(diag[span]["top"]) + D(diag[span]["rest"]),
                amount(span, "gross") - amount(span, "cancels"),
            )
        equal(D(diag["rest_delta"]) + D(diag["top_delta"]), sale + cancel)


class State(TypedDict, total=False):
    parent: dict
    plan: dict
    usage: dict
    clarify: dict
    groups: dict
    next_tool: tuple | None
    rows: list
    source: int
    selected: list
    diagnosis: dict
    result: dict


def analyze(db, run, emit):
    from ..agents.memory import resolve

    question, examples = resolve(db, run["v"], run["payload"]["question"])
    context = [
        dict(kind=e["kind"], topic=e["term"], method=e["content"]) for e in examples
    ]
    if not run["payload"].get("analysis") and (db.cfg.mode == "hosted" or run["payload"].get("allow_hosted")):
        from .case_rag import references
        context.extend(references(db, run["payload"], emit))
    run = dict(run, payload=dict(run["payload"], question=question, examples=context))
    status, reply, data = _run(db, run, emit)
    if data is not None:
        parent = (
            db.result(run["parent"], run["sid"])["plan"] if run.get("parent") else {}
        )
        data["state_delta"] = changes(parent, data["plan"], run)
        data["audit"] = facts.bind(data, data.pop("_draft", None))
        verify(data)
    return status, reply, data


def _run(db, run, emit):
    payload = run["payload"]
    if payload.get("analysis") is not None:
        from ..agents.autonomous import Finish, Investigation
        from ..analysis.insights import CompareModels, Research

        arg = payload["analysis"]
        action = (Research if "method" in arg else CompareModels).model_validate(arg)
        work = Investigation(db, run, emit)
        work.usage["model"] = "local"
        obs = work.dispatch(action)
        work.trace.append(dict(tool=type(action).__name__, ref=obs["ref"]))
        return work.finish(Finish(ref=obs["ref"]))
    if db.cfg.mode == "hosted" or payload.get("allow_hosted"):
        from ..agents.autonomous import investigate

        return investigate(db, run, emit)
    start = time.monotonic()
    version = run["v"]
    summary = db.dataset(version)
    sid = run["sid"]
    query = None
    investigation = None
    observation = None

    def report(step, info=None):
        if time.monotonic() - start > db.cfg.timeout:
            raise ValueError("分析超时，请缩小查询范围")
        emit(step, info or {})

    def resolve(s):
        report("resolve")
        if not run["parent"]:
            return {"parent": {}}
        parent = db.result(run["parent"], sid)
        check(parent["version_id"] == version, "分支版本已变化")
        return {"parent": parent["plan"]}

    def planning(s):
        report("plan")
        try:
            p, u = plan(
                db.cfg,
                payload["question"],
                summary,
                s["parent"],
                payload.get("answers"),
                payload.get("allow_hosted", False),
            )
        except Clarify as e:
            return {"clarify": e.detail}
        try:
            validate_cohort(db, run, p)
        except Clarify as e:
            return {"clarify": e.detail}
        return {"plan": p, "usage": u}

    def validate(s):
        p = s["plan"]
        if p.get("cohort_id"):
            src = db.result(p["cohort_id"], sid)
            check(
                src["version_id"] == version and src.get("new_members"),
                "无有效客户集合",
            )
        if p["operation"] == "retention" and any(
            p.get(k) for k in ["country", "sku", "customer", "cohort_id"]
        ):
            raise ValueError("留存按全店首次可见购买计算，请另开全店分支")
        report("validate", {"metrics": p["metrics"]})
        return {}

    def execute(s):
        nonlocal query
        p = s["plan"]
        query = Query(db, version, p, report)
        if p["operation"] == "retention":
            rows, ev = retention(db, version, summary)
            query.evidence.append(ev)
            return dict(rows=rows, source=0)
        selected = []
        scope = None
        if p.get("freeze_n"):
            buyers = query.run("customer")
            base = buyers["base" if p.get("base_start") else "current"]
            selected = sorted(
                (k for k, r in base.items() if r["gross"]),
                key=lambda k: (-base[k]["gross"], k),
            )[: p["freeze_n"]]
            scope = selected
        groups = query.run(p["dimension"], scope, exclude=bool(scope))
        rows = display(p, groups)
        if p["dimension"] == "customer" and not selected and not p.get("reset_members"):
            selected = [row["entity"] for row in rows]
        return dict(
            groups=groups, rows=rows, selected=selected, source=len(query.evidence) - 1
        )

    def observe(s):
        nonlocal investigation
        report("observe", dict(rows=len(s["rows"])))
        if not s["rows"] or s["plan"]["operation"] != "diagnose":
            return {"next_tool": None}
        if investigation is None:
            investigation = diagnose(query, s["groups"])
        try:
            return {"next_tool": investigation.send(observation)}
        except StopIteration as finished:
            d = finished.value
            return dict(
                diagnosis=d, selected=d.get("selected", s["selected"]), next_tool=None
            )

    def drill(s):
        nonlocal observation
        args = s["next_tool"]
        report("replan", {"dimension": args[0], "remaining": 8 - len(query.evidence)})
        observation = query.run(*args)
        return {}

    def verify_step(s):
        report("verify")
        p = dict(s["plan"])
        selected = s.get("selected", [])
        if selected:
            p["saved_id"] = run["id"]
            if p.get("freeze_n"):
                p.update(cohort_id=run["id"], exclude=True)
        elif p.get("cohort_id"):
            p["saved_id"] = p["cohort_id"]
        elif (
            s["parent"].get("saved_id")
            and not p.get("cohort_id")
            and not p.get("reset_members")
            and (
                "全部客户" not in payload["question"]
                and "所有客户" not in payload["question"]
            )
        ):
            p["saved_id"] = s["parent"]["saved_id"]
        data = dict(
            version_id=version,
            currency=summary["currency"],
            plan=p,
            rows=s["rows"],
            source=s["source"],
            diagnosis=s.get("diagnosis", {}),
            evidence=query.evidence,
            usage=s["usage"],
            new_members=selected,
            member_hash=digest(sorted(selected)) if selected else None,
        )
        verify(data)
        data["verified"] = True
        data["claim"] = conclusion(data)
        return {"result": data}

    graph = StateGraph(State)
    for name, fn in [
        ("resolve", resolve),
        ("plan", planning),
        ("validate", validate),
        ("execute", execute),
        ("observe", observe),
        ("drill", drill),
        ("verify", verify_step),
    ]:
        graph.add_node(name, fn)
    graph.add_edge(START, "resolve")
    graph.add_edge("resolve", "plan")
    graph.add_conditional_edges(
        "plan", lambda s: END if s.get("clarify") else "validate"
    )
    graph.add_edge("validate", "execute")
    graph.add_edge("execute", "observe")
    graph.add_conditional_edges(
        "observe", lambda s: "drill" if s.get("next_tool") else "verify"
    )
    graph.add_edge("drill", "observe")
    graph.add_edge("verify", END)
    state = graph.compile().invoke({"parent": {}})
    if state.get("clarify"):
        return "needs_input", state["clarify"], None
    data = state["result"]
    return ("succeeded" if data["rows"] else "empty"), dict(result_id=run["id"]), data


def conclusion(data):
    # Legacy reports did not store currency. Restore their exact text for export verification.
    currency = data.get("currency", "英镑")
    rows = data["rows"]
    if not rows:
        return "所选范围没有交易记录。"
    p = data["plan"]
    if p["operation"] == "insight":
        from ..analysis.insights import NOTES

        return "。".join(
            [
                str(len(rows))
                + " 组，首项 "
                + str(rows[0]["entity"])
                + "，"
                + "，".join(
                    k + " " + str(rows[0][k])
                    for k in p["metrics"]
                    if rows[0][k] is not None
                ),
                NOTES[p["method"]],
            ]
        )
    if p["operation"] == "sql":
        first = "，".join(
            f"{k} {v if v is not None else '无值'}"
            for k, v in list(rows[0].items())[:3]
        )
        return f"查询返回 {len(rows)} 行，首行 {first[:140]}。重复执行结果一致，请确认业务口径。"
    if p["operation"] == "retention":
        return "按全店首次可见购买月计算，未完整观察的月份留空。"
    r = rows[0]
    pieces = []
    if p["dimension"] != "period":
        pieces.append(
            "首行 " + ("客户 1" if p["dimension"] == "customer" else r["entity"])
        )
    for k in p["metrics"]:
        val = r[k]
        unit = (
            f" {currency}" if k in ["gross_sales", "cancel_amount", "aov", "net_sales"] else ""
        )
        pieces.append(
            METRICS[k] + ("不可计算" if val is None else " " + str(val) + unit)
        )
        if r.get("delta_" + k) is not None:
            ratio = r.get("pct_" + k)
            pieces.append(
                "较基期变化 "
                + str(r["delta_" + k])
                + unit
                + ("（" + ratio + "%）" if ratio else "")
            )
    d = data["diagnosis"]
    if d:
        pieces.append(d["note"].rstrip("。"))
        if "rest_delta" in d:
            pieces.append(
                f"固定排除基期前 {len(d['selected'])} 家后，净额变化 {d['rest_delta']} {currency}"
            )
    return "。".join(pieces)
