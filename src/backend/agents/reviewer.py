"""Read-only verification. No tools that can mutate data are exposed here."""
from langchain_core.messages import SystemMessage, HumanMessage
from . import context, tool_protocol
from .prompts import REVIEW
from .goals import ReviewGoals, Verdict
from .evidence import ReadEvidence, measurements, page
from time import monotonic
from .harness import invoke_tools
from ..store import digest
from openai import OpenAIError


def verified_delivery(work, team, ref):
    req = work.req
    if not (len(req.objectives) <= len(req.metrics) and req.metrics_only and req.task == "aggregate" and req.metrics and req.group < 0
            and not req.checks and not req.compare_fields and not req.feature_ablation
            and req.feature_mode == "auto" and team.goals.goals):
        return False
    from .table_verifier import verify
    rec = work.get(ref)
    if (rec["preparation"] != work.preparation or not rec.get("metric_audit", {}).get("verified")
            or not work.audit_metrics(rec["report"]).get("verified")
            or verify(req, rec, list(work.df))):
        return False
    evidence = team.workspace.evidence(work.preparation)
    if ref not in evidence:
        return False
    team.goals.bind(evidence[ref].revision)
    review = ReviewGoals(decisions=[
        Verdict(goal=g.id, status="supported", refs=[ref], basis="基表指标与完整计算口径一致")
        for g in team.goals.goals])
    team.goals.accept(review, evidence, "metric_contract")
    return True


def review_once(work, team, question, model, cfg, usage, seconds, local):
    budget = team.budget
    evidence = team.workspace.evidence(work.preparation)
    charts = [dict(ref=c["ref"], view=c.get("view"), title=c.get("title"))
              for c in work.charts if c["ref"] in evidence]
    stamp = digest([work.preparation, list(evidence), charts])
    if (getattr(work, "review_stamp", None) == stamp or budget.slots < 1 or seconds <= 0 or work.req.metrics_only
            or not team.goals.goals or (len(team.goals.goals) == 1 and not work.req.checks and not work.req.constraints
                                        and work.req.task != "exploration")):
        return
    cards = []
    remaining_bytes = cfg.context_budget // 3
    paged = set()
    for ref in reversed(evidence):
        rec = work.get(ref)
        report = rec["report"]
        if report["task"] in ("profile", "features"):
            continue
        card = team.workspace.read(ref)
        rows = measurements(report)
        facts = card.get("metrics") or rec["summary"]
        if rows:
            if context.cost(rows) <= remaining_bytes:
                facts = rows
            else:
                facts = dict(count=len(rows), first=rows[0][0], last=rows[-1][0], read="ReadEvidence")
                paged.add(ref)
        remaining_bytes -= context.cost(facts)
        cards.append(dict(ref=ref, kind=report["task"], purpose=report.get("purpose",""),
                          input_scope=report.get("input_scope", "current_frame"),
                          scope_rows=report.get("scope_rows"), group_sizes=report.get("group_sizes"),
                          facts=facts))
    if not cards:
        return
    team.goals.bind(digest([team.workspace.scope, work.preparation]))
    data = dict(question=question, constraints=work.req.constraints, goals=team.goals.snapshot(), review_cards=cards, charts=charts,
                scope=work.lab.scope() if work.lab else dict(rows=len(work.df)))
    messages = [SystemMessage(content=REVIEW),
                HumanMessage(content=context.encode(data))]
    try:
        deadline = monotonic() + seconds
        visible = {c["ref"] for c in cards if c["ref"] not in paged}
        pages = []
        while True:
            tools = [ReviewGoals]
            if paged and budget.slots >= 2:
                tools.append(ReadEvidence)
            inputs, stats = context.fit(messages, tools, cfg.context_budget)
            left = deadline - monotonic()
            if left <= 0:
                raise TimeoutError
            team.requests += 1
            budget.charge_plan(1, False)
            msg = invoke_tools(model, tools, inputs, stats, usage, "verification",
                               min(left, cfg.tool_timeout), local)
            wire = tool_protocol.read_call(msg, tools)
            if wire["name"] == "ReviewGoals":
                review = ReviewGoals.model_validate(wire["args"])
                break
            budget.charge_tool()
            request = ReadEvidence.model_validate(wire["args"])
            data_page = page(team.workspace, work.preparation, request)
            if request.ref not in paged or data_page in pages:
                raise ValueError("请引用未读指标")
            pages.append(data_page)
            team.emit("evidence_read", dict(role="verification", ref=request.ref, offset=request.offset))
            data["pages"] = pages[-3:]
            visible = {c["ref"] for c in cards if c["ref"] not in paged} | {p["ref"] for p in data["pages"]}
            messages[1] = HumanMessage(content=context.encode(data))
        team.goals.accept(review, {ref: evidence[ref] for ref in visible}, "verification")
        work.review_stamp = stamp
        team.emit("goal_review", dict(goals=team.goals.snapshot()))
    except (ValueError, OpenAIError, TimeoutError) as exc:
        team.emit("review_unavailable", dict(reason=type(exc).__name__))
