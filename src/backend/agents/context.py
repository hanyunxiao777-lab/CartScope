"""Branch-local context. Raw result rows and cohort identities never enter prompts."""

import json
from copy import deepcopy

from langchain_core.messages import HumanMessage
from langchain_core.utils.function_calling import convert_to_openai_tool

from ..store import digest, runs

FIELDS = (
    "whole_order",
    "metrics",
    "dimension",
    "start",
    "end",
    "comparison",
    "country",
    "exclude_country",
    "limit",
    "exclude",
    "operation",
    "method",
    "experiment",
)


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def cost(value):
    # Conservative UTF-8 byte bound. Actual provider token counts are stored separately.
    return len(encode(value).encode("utf8"))


def card(data, ref):
    p = data["plan"]
    rows = data["rows"]
    return dict(
        history_ref=ref,
        scope={k: p[k] for k in FIELDS if k in p},
        saved=bool(p.get("saved_id")),
        filtered=bool(p.get("customer") or p.get("sku") or p.get("cohort_id")),
        rows=len(rows),
        columns=list(rows[0]) if rows else [],
        units=data.get("currency", "原币") + " / counts / %",
        types=[type(x).__name__ for x in rows[0].values()] if rows else [],
    )


def ancestors(db, run):
    ref = run.get("parent")
    seen = set()
    history = []
    while ref and len(history) < db.cfg.history:
        if ref in seen:
            raise ValueError("会话历史存在循环")
        seen.add(ref)
        data = db.result(ref, run["sid"])
        if data["version_id"] != run["v"]:
            raise ValueError("不允许跨版本引用")
        history.append((ref, card(data, len(history) + 1)))
        try:
            prior = db.get(runs, ref)
        except LookupError:
            break
        if prior["sid"] != run["sid"] or prior["v"] != run["v"]:
            raise ValueError("历史记录范围不一致")
        ref = prior["parent"]
    return history


def validate_cohort(db, run, p):
    from sqlalchemy import select

    from ..agents.planning import Clarify
    from ..store import lines, members

    ref = p.get("cohort_id")
    if not ref:
        return []
    source = db.result(ref, run["sid"])
    ids = source["new_members"]
    stored = db.readonly(
        select(members.c.customer).where(members.c.cid == ref), {}, limit=5000
    )
    if (
        not ids
        or source["version_id"] != run["v"]
        or digest(sorted(ids)) != source["member_hash"]
        or sorted(row["customer"] for row in stored) != sorted(ids)
    ):
        raise ValueError("名单无效或摘要不一致，已停止")
    if not p.get("exclude") and (p.get("country") or p.get("exclude_country")):
        c = lines.c
        stmt = select(c.customer).where(
            c.v == run["v"], c.customer.in_(ids), c.day.between(p["start"], p["end"])
        )
        if p.get("country"):
            stmt = stmt.where(c.country == p["country"])
        if p.get("exclude_country"):
            stmt = stmt.where(c.country != p["exclude_country"])
        if not db.readonly(stmt.limit(1), {}):
            choice = run["payload"].get("answers", {}).get("scope_conflict")
            if choice == "保留名单":
                p.update(country=None, exclude_country=None)
            elif choice == "保留市场条件":
                p.update(cohort_id=None, exclude=False, reset_members=True)
                return []
            else:
                raise Clarify(
                    "scope_conflict",
                    ["保留名单", "保留市场条件"],
                    "当前期间名单与市场筛选没有交集，请选择保留哪项",
                )
    return ids


def changes(parent, p, run):
    keys = (*FIELDS, "sku", "customer", "cohort_id", "saved_id")
    return dict(
        parent=run.get("parent"),
        version=run["v"],
        result=run["id"],
        keep=[
            k for k in keys if parent.get(k) is not None and parent.get(k) == p.get(k)
        ],
        set=[k for k in keys if p.get(k) is not None and parent.get(k) != p.get(k)],
        unset=[k for k in keys if parent.get(k) is not None and p.get(k) is None],
        scope_hash=digest([run["v"], p]),
    )


def pack(history, question, limit):
    """Preserve current request, remove oldest detail rows before complete turns."""
    turns = deepcopy(history)
    dropped = trim = 0
    fixed = cost(question) + 16
    used = fixed + cost(turns)
    for t in turns:
        if used <= limit:
            break
        if t.get("rows") and isinstance(t["rows"], list):
            rows = t["rows"]
            sizes = [cost(r) + 1 for r in rows]
            pos = 0
            while used > limit and pos < len(rows):
                used -= sizes[pos]
                pos += 1
            trim += pos
            t["rows"] = rows[pos:]
            used = fixed + cost(turns)
    while turns and used > limit:
        turns.pop(0)
        dropped += 1
        used = fixed + cost(turns)
    if used > limit:
        raise ValueError("当前问题和必要条件已超过输入预算，请缩短问题")
    return turns, dict(dropped=dropped, trimmed=trim, estimated_upper=used)


def summarize(turns):
    """Retain recent originals; older cards use validation evidence only."""
    if len(turns) <= 2:
        return turns
    result = []
    for item in turns[:-2]:
        if not isinstance(item, dict) or "validation_experiments" not in item:
            result.append(item)
            continue
        options = item.get("options") or {}
        scope = {
            k: options[k]
            for k in (
                "task",
                "target",
                "positive",
                "time",
                "entity",
                "objective",
                "priority",
                "min_recall",
                "cost",
                "reward",
                "miss",
            )
            if k in options
        }
        rows = item["validation_experiments"]
        result.append(
            dict(
                intent=item.get("question", "")[:140],
                scope=scope,
                validation=[
                    [r.get("id"), r.get("family"), r.get("validation"), r.get("status")]
                    for r in rows
                ],
                preparation=item.get("preparation"),
                compressed=True,
            )
        )
    return result + turns[-2:]


def concise_groups(payload):
    groups = payload.get("tested", [])
    rounds = payload.get("previous_rounds", [])
    if len(rounds) < 3 or not groups:
        return payload
    recent = sum(r["groups"] for r in rounds[-2:])
    leader = payload.get("evidence", {}).get("leader")
    old = groups[:-recent]
    compact = [
        g
        if not g["ids"] or g["id"] == leader
        else {k: g[k] for k in ("id", "family", "ids", "cv", "recall", "stability")}
        for g in old
    ]
    return dict(payload, tested=compact + groups[-recent:])


def summarize_actions(tail):
    # Keep the newest two tool exchanges intact, including correction messages.
    pairs = [
        i
        for i in range(len(tail) - 1)
        if tail[i].type == "ai" and tail[i + 1].type == "tool"
    ]
    if len(pairs) <= 2:
        return tail
    cut = pairs[-2]
    cards = []
    for i in pairs[:-2]:
        calls = tail[i].tool_calls
        replies = tail[i + 1 : i + 1 + len(calls)]
        if not calls or len(replies) != len(calls):
            return tail
        for call, reply in zip(calls, replies):
            if reply.type != "tool" or call.get("id") != reply.tool_call_id:
                return tail
            try:
                obs = json.loads(reply.content)
            except (ValueError, TypeError):
                return tail
            if not isinstance(obs, dict):
                return tail
            args = dict(call.get("args", {}))
            if call["name"] == "RunPython":
                args.pop("code", None)
            keys = (
                "ref",
                "task",
                "target",
                "metric",
                "winner",
                "validation",
                "error",
                "code",
                "status",
                "source_ref",
                "stop_code",
                "version",
                "reused",
                "available",
                "error_code",
                "frame",
                "groups",
                "used",
                "repeat",
            )
            cards.append(
                dict(
                    tool=call["name"],
                    args=args,
                    result={k: obs[k] for k in keys if k in obs},
                )
            )
    summary = HumanMessage(content=encode(dict(earlier_tools=cards)))
    if cost(summary.content) >= sum(
        cost(m.content) + cost(getattr(m, "tool_calls", [])) for m in tail[:cut]
    ):
        return tail
    return [summary, *tail[cut:]]


def compact_packet(packet):
    """Keep constraints and references intact. Avoid repeating the same facts."""
    if packet.get("goals"):
        for field in ("requirements", "completion"):
            if isinstance(packet.get(field), dict):
                packet[field].pop("objectives", None)
                packet[field].pop("dependencies", None)
    if packet.get("data_scope"):
        packet.pop("active_frame", None)
    for key in ("prior_returns", "returns", "local_history", "evidence_review"):
        if not packet.get(key):
            packet.pop(key, None)
    return packet


def trim_workspace(packet):
    """Keep original instructions, permissions, active schema, evidence IDs and latest feedback."""
    if "workspace_state" not in packet:
        return False
    for key in ("prior_returns", "task_ledger", "evidence_review", "distribution", "previous_suggestions", "history_note"):
        if key in packet:
            del packet[key]
            return True
    for fact in packet["workspace_state"].get("facts", {}).values():
        if "fields" in fact:
            del fact["fields"]
            return True
    for result in packet.get("results", []):
        if "facts" in result and result.get("task") == "profile":
            del result["facts"]
            return True
    return False


def fit(messages, tools, limit):
    schema = cost([convert_to_openai_tool(t) for t in tools])

    def size(m):
        return (
            cost(
                [
                    m.type,
                    m.content,
                    getattr(m, "tool_calls", []),
                    getattr(m, "tool_call_id", ""),
                ]
            )
            + 32
        )

    current = json.loads(messages[1].content)
    history = current.pop("history", [])
    raw_size = cost(history) + cost(current)
    if current.get("goals"):
        current = compact_packet(current)
    history = summarize(history)
    current = concise_groups(current)
    original_tail = list(messages[2:])
    tail = summarize_actions(original_tail)
    saved = sum(map(size, original_tail)) - sum(map(size, tail))
    old = 0
    while True:
        budget = limit - schema - size(messages[0]) - sum(map(size, tail)) - 64
        if budget >= cost(current) + 24:
            break
        # Under pressure discard older detail before shrinking the active schema.
        reduced = False
        for key in ("local_history", "prior_returns", "returns", "task_ledger", "evidence", "results"):
            if current.get("goals") and isinstance(current.get(key), list) and len(current[key]) > 1:
                current[key] = current[key][:-1] if key == "results" else current[key][1:]
                reduced = True
                break
        if reduced:
            continue
        # Avoid repeating wide field names when schema and latest feedback compete.
        py = current.get("python_context")
        if py and py.get("layout", [])[:2] == ["id", "name"]:
            py["fields"] = [[row[0], row[3]] for row in py["fields"]]
            py["layout"] = ["id", "missing"]
            py["access"] += (
                " 精简模式按原表id选择，用df[columns[位置]]取列；有效数为input_rows减missing。"
            )
            continue
        # Compact the redundant review before dropping linked observations.
        review = current.get("evidence_review")
        if review and len(review.get("current_refs", [])) > 2:
            review["current_refs"] = review["current_refs"][
                len(review["current_refs"]) // 2 :
            ]
            continue
        # Drop complete action/observation pairs only. Keep the most recent observation.
        n = 1
        if tail and tail[0].type == "ai":
            while n < len(tail) and tail[n].type == "tool":
                n += 1
        if len(tail) <= n:
            if trim_workspace(current):
                continue
            raise ValueError("模型输入预算不足以容纳当前问题及最新工具反馈")
        del tail[:n]
        old += 1
    turns, stats = pack(history, current, budget)
    user = HumanMessage(content=encode(dict(current, history=turns)))
    result = [messages[0], user, *tail]
    stats.update(
        summarized_bytes=saved + raw_size - cost(history) - cost(current),
        dropped_actions=old,
        estimated_upper=schema + sum(map(size, result)),
        budget=limit,
    )
    if stats["estimated_upper"] > limit:
        raise ValueError("输入超限，请缩小分析范围")
    return result, stats


def focus_suggestions(body, ids):
    ideas = body.get("previous_suggestions", [])
    if any(i < 1 or i > len(ideas) for i in ids):
        raise ValueError("建议序号不存在，请明确要验证的问题")
    selected = [
        dict(index=i, question=ideas[i - 1]["question"], plan=ideas[i - 1]["plan"])
        for i in dict.fromkeys(ids)
    ]
    refs = {ideas[i - 1]["ref"] for i in ids}
    latest = body["history"][-1]
    for finding in latest.get("findings", []):
        if finding["ref"] not in refs:
            finding.pop("summary", None)
    body["previous_suggestions"] = selected
    return selected


def planning_memory(turns):
    """Keep intent and decision evidence. Never change persisted records or replay inputs."""
    cards = []
    for turn in turns:
        options = turn["options"] or {}
        scope = {
            k: options[k]
            for k in (
                "task",
                "target",
                "positive",
                "group",
                "op",
                "metric",
                "time",
                "entity",
                "objective",
                "priority",
                "min_recall",
                "budget",
                "exclude",
                "cost",
                "reward",
                "miss",
            )
            if k in options and options[k] is not None
        }
        card = dict(
            question=turn["question"], options=scope, preparation=turn["preparation"]
        )
        if turn is not turns[-1]:
            card["question"] = card["question"][:160]
            card["topics"] = [f["title"] for f in turn["prior_report"]["findings"]]
            cards.append(card)
            continue
        recap = turn["prior_report"]
        if recap["findings"]:
            card.update(
                findings=[dict(f) for f in recap["findings"]],
                limitations=recap["limitations"],
            )
        else:
            card["summary"] = turn["summary"]
        if turn["validation_experiments"]:
            card["trials"] = [
                [r.get(k) for k in ("id", "family", "validation", "status")]
                for r in turn["validation_experiments"]
            ]
        cards.append(card)
    return cards


def table_history(db, run):
    parent = run.get("parent")
    selected = run.get("payload", {}).get("parent_record")
    turns = []
    while parent and len(turns) < db.cfg.history:
        data = db.result(parent, run["sid"], table=True)
        if data["version"] != run["v"]:
            raise ValueError("不能跨版本引用")
        prior = db.get(runs, parent)
        record = data["records"][(selected or data["main"]) - 1]
        report = record["report"]
        selected = prior["payload"].get("parent_record")
        memory = [
            {
                k: trial[k]
                for k in (
                    "id",
                    "family",
                    "features",
                    "tune",
                    "validation",
                    "status",
                    "based_on",
                    "interactions",
                )
                if k in trial
            }
            for trial in report.get("search", {}).get("experiments", [])[-5:]
        ]
        synthesis = data.get("synthesis") or {}
        recap = {
            "findings": [
                {
                    "ref": s["ref"],
                    "title": s["title"],
                    "summary": s["interpretation"][:120],
                }
                for s in synthesis.get("sections", [])[:6]
            ],
            "limitations": synthesis.get("limitation", ""),
            "suggestions": synthesis.get("suggestions", []) if not turns else [],
        }
        turns.append(
            {
                "prior_report": recap,
                "validation_experiments": memory,
                "question": prior["payload"]["question"],
                "options": record["options"],
                "preparation": record["preparation"],
                "summary": record["summary"],
            }
        )
        parent = prior["parent"]
    return turns[::-1]
