"""Run-local agent orchestration. Only validated summaries cross a role boundary."""

import json
from time import monotonic
from typing import Literal

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

from ..agents import context, tool_protocol
from ..store import digest
from .goals import Evidence, GoalManager
from .evidence import ReadEvidence, index, page
from .protocols import Artifact, Assignment, TaskLedger, ToolCall, ToolResult
from .policy import ExecutionLoop, Limits, TurnBudget, token_ledger
from ..tools.registry import OWNER, ROLES, SUPERVISOR_TOOLS, agent_specs, describe_schema

from .prompts import ROLE_GUIDES, SPECIALIST, SUPERVISOR

def delegation_schema(roles, scoped=False):
    """The role list reflects permissions and tools available in this run."""
    return create_model(
        "Delegate", __base__=Assignment,
        **({"goal_ids": (list[int], Field(default_factory=list, description="本次负责的 goals 编号，可一次承接多个关联目标"))} if scoped else {}),
        __doc__="选择一位可用专家，描述目标和验收依据。工作区自动提供当前成果。",
        role=(Literal[tuple(roles)], ...),
    )


class ReturnControl(BaseModel):
    """已经完成、缺少证据或需要其他专业能力时提前交还，不能代替 GenerateReport。"""

    model_config = ConfigDict(extra="forbid")
    reason: Literal["done", "blocked", "other_role"]


class HandoffResult(ReturnControl):
    """交还控制权。说明完成情况、证据缺口和建议，成果编号由系统附加。"""
    summary: str = Field(min_length=1, max_length=300)
    suggestion: str = Field(default="", max_length=200)


TableReturn = create_model("ReturnControl", __base__=HandoffResult, __doc__=HandoffResult.__doc__)


class Workspace:
    """Keep native records by reference; publish metadata and safe observations only."""

    def __init__(self, run):
        self.scope = (run.get("sid"), run["v"], run["id"])
        self.artifacts = {}
        self.cards = {}
        self.records = {}
        self.steps = []
        self.views = {}

    def bind_view(self, frame, revision):
        # Frames stay inside the worker. Revisions reference existing immutable views.
        key = digest([self.scope, revision])
        self.views.setdefault(key, frame)
        return self.views[key]

    def publish(self, ref, tool, record, summary, parents=(), revision=None, task=None):
        if ref in self.artifacts:
            return
        for parent in parents:
            self.read(parent)
        # Freeze the prompt-visible copy, never the dataframe or row-level result.
        card = context.encode(summary)
        self.artifacts[ref] = Artifact(
            ref=ref,
            producer=task.assignment.role if task else OWNER[tool],
            task_id=task.id if task else None, goal_ids=task.goal_ids if task else (),
            kind=tool,
            revision=digest([self.scope, revision]),
            parents=tuple(parents),
            checksum=digest(card),
        )
        self.records[ref] = record
        self.cards[ref] = card

    def current_refs(self, preparation):
        revision = digest([self.scope, preparation])
        return [n for n, item in self.artifacts.items() if item.revision == revision]

    def evidence(self, revision):
        return {n: Evidence(ref=n, kind=self.artifacts[n].kind,
                            revision=self.artifacts[n].revision, checksum=self.artifacts[n].checksum)
                for n in self.current_refs(revision)}

    def read(self, ref):
        if ref not in self.cards:
            raise tool_protocol.ProtocolError("missing_ref", "只能引用本轮已有结果编号")
        return json.loads(self.cards[ref])

    def manifest(self):
        return {
            "schema": 1,
            "run": self.scope[2],
            "version": self.scope[1],
            "artifacts": [a.model_dump(mode="json") for a in self.artifacts.values()],
            "views": list(self.views),
            "steps": self.steps,
        }


def invoke_tools(model, tools, inputs, stats, usage, role, seconds, local=False):
    """Single accounting boundary for supervisor, specialists and nested ML calls."""
    if seconds <= 0:
        raise TimeoutError("规划时间耗尽")
    ledger = usage.get("tokens")
    options = {}
    if ledger is not None:
        estimate = stats["estimated_upper"]
        remaining = ledger["limit"] - ledger["spent"]
        closing = role == "report" or (role == "supervisor" and
                  all(t.__name__ in ("GenerateReport", "Unsupported", "AskUser") for t in tools))
        reserve = 0 if closing else ledger["reserve"]
        cap = min(ledger["per_call"], remaining - reserve - estimate) if ledger["limit"] else ledger["per_call"]
        if cap <= 0:
            raise TokenLimit("本轮 Token 预算不足，停止规划")
        options["max_tokens"] = cap
        # Reserve before dispatch. A timeout may still have generated tokens.
        ledger["spent"] += estimate + cap
    call = dict(stats, role=role, **options)
    usage.setdefault("context", []).append(call)
    usage["calls"] += 1
    started = monotonic()
    try:
        msg = tool_protocol.invoke(model, tools, inputs, local, timeout=seconds, **options)
    except Exception as exc:
        call["error"] = type(exc).__name__
        raise
    finally:
        call["duration_ms"] = int((monotonic() - started) * 1000)
    call["usage"] = msg.usage_metadata or {}
    call["finish"] = msg.response_metadata.get("finish_reason")
    if ledger is not None:
        meta = msg.usage_metadata or {}
        charged = (meta.get("input_tokens") or estimate) + (meta.get("output_tokens") or cap)
        ledger["spent"] += charged - estimate - cap

    for k in ("input_tokens", "output_tokens"):
        usage[k] += (msg.usage_metadata or {}).get(k, 0)
    if ledger is not None and ledger["limit"] and ledger["spent"] > ledger["limit"]:
        raise TokenLimit("模型实际消耗超过本轮预算")
    if local and msg.response_metadata.get("finish_reason") == "length":
        raise tool_protocol.ProtocolError("truncated", "输出超限，请精简并重新提交完整参数")
    return msg


class TokenLimit(ValueError):
    """No further planning requests can be admitted."""


class RecoveryController:
    """One turn, one progress epoch. Never retry a tool behind the planner's back."""

    def __init__(self, limits):
        self.limits = limits
        self.evidence = set()
        self.blocked = set()
        self.replans = 0
        self.scope = None
        self.failures = {}
        self.reset_window()

    def bind_scope(self, revision):
        """A different input may make a failed tool useful again; revisits retain failures."""
        key = digest(revision)
        if self.scope != key:
            self.scope = key
            self.blocked = self.failures.setdefault(key, set())
            self.reset_window()

    def bind_views(self, key):
        # Only Python operates on changing model-derived views. Keep other circuit breakers.
        if getattr(self, "view_key", None) != key:
            self.view_key = key
            self.blocked.discard("RunPython")
            self.reset_window()

    def reset_window(self):
        self.last = None
        self.streak = self.idle = 0
        self.attempts = {}
        self.reads = set()

    def observe(self, operation, error=None, *, evidence=None, signature=None, handoff=False, reuse=False):
        if reuse and not error and signature and signature not in self.reads:
            # A new consumer reading an existing result is neither a failure nor new proof.
            self.reads.add(signature)
            self.attempts.setdefault(signature, 1)
            return None
        if not error and evidence is not None and evidence not in self.evidence:
            self.evidence.add(evidence)
            if self.scope is None:
                self.blocked.clear()
                self.replans = 0
            self.reset_window()
            if signature:
                self.attempts[signature] = 1
            return None
        self.idle += 1
        key = (operation, error)
        self.streak = self.streak + 1 if key == self.last else 1
        self.last = key
        duplicate = 0
        if signature:
            duplicate = self.attempts[signature] = self.attempts.get(signature, 0) + 1
        limit = self.limits.handoff_failure_limit if handoff else self.limits.consecutive_failure_limit
        trip = ((error and self.streak >= limit) or duplicate >= self.limits.repeat_limit
                or self.idle >= self.limits.no_progress_limit)
        action = "correct" if self.idle == 1 else "change_method"
        if trip:
            if error or self.scope is None:
                self.blocked.add(operation)
            self.replans += 1
            action = "stop" if self.replans > self.limits.replan_limit else "replan"
        event = dict(operation=operation, code=error or "no_progress", action=action,
                     consecutive=self.streak, idle=self.idle, repeats=duplicate,
                     blocked=sorted(self.blocked), replans=self.replans)
        if trip:
            self.reset_window()
        return event


class CallHistory:
    """Reject unchanged failures but let the planner choose a different action."""
    def __init__(self):
        self.failed = set()

    def check(self, signature):
        if signature in self.failed:
            raise ValueError("相同参数已失败，请修改输入或请求澄清")


def assigned_reference(call, refs):
    args = call["args"]
    if "ref" not in args:
        return True
    ref = args["ref"]
    if call["name"] == "BuildVisualization" and isinstance(ref, str):
        try:
            ref = int(ref.split("/",1)[0])
        except ValueError:
            return False
    return type(ref) is int and ref in refs


class ActiveAssignment(Assignment):
    refs: list[int] = Field(default_factory=list)


class Harness:
    def __init__(self, run, emit, cfg=None):
        self.limits = Limits.for_config(cfg)
        self.budget = TurnBudget(self.limits)
        self.recovery = RecoveryController(self.limits)
        self.active_operation = "supervisor"
        self.calls = CallHistory()
        self.workspace = Workspace(run)
        self.emit = emit
        self.route = "table"
        self.agent_specs = agent_specs()
        self.ledger = TaskLedger(run["id"])
        self.task = None
        self.start_step = 0
        self.assignment_attempts = {}
        self.page_cache = {}
        self.read_index = {}
        self.read_stalls = {}
        self.summary_cache = {}
        self.transfer_note = None
        self.board = None
        self.backlog = []
        self.job = None
        self.requests = 0
        self.current = {}
        self.pending_job = None
        self.tree_job = None
        self.feedback = []
        self.last_call = None
        self.authorized_tools = []
        self.goals = GoalManager([])
        self.returns = []
        self.contract = {}

    def blocked_return(self, event, scope, detail):
        """Freeze a receipt before releasing a failed specialist. Frames stay in the worker."""
        revision, frame = scope()
        refs = self.workspace.current_refs(revision)
        steps = self.workspace.steps[self.start_step:]
        produced = list(dict.fromkeys(s["ref"] for s in steps
                        if s.get("status") == "ok" and s.get("ref") in refs))
        failure = dict(tool=event["operation"], code=event["code"], detail=str(detail)[:160])
        receipt = dict(task_id=self.task.id, role=self.task.assignment.role,
                       goal=self.task.assignment.goal, acceptance=self.task.assignment.acceptance,
                       current_frame=frame["active"], rows=frame["active_rows"],
                       completed=frame.get("lineage", []), produced=produced,
                       failure=failure, blocked=event["blocked"])
        returned = dict(**self.contract, reason="blocked", refs=refs,
                        summary="任务受阻，保留当前版本；请复用已有成果并核对未完成目标。",
                        revision=digest([self.workspace.scope, revision]), receipt=receipt)
        state = "partial" if self.board and produced else "blocked"
        if self.board:
            self.board.submit(self.task, produced, revision, state)
            returned["state"] = state
        self.end_task(state, event["code"], produced)
        self.returns.append(returned)
        self.emit("agent_return", returned)

    def resume_context(self, packet):
        recent = self.recent_returns(self.current.get("preparation"))
        if recent and "receipt" in recent[-1]:
            packet["resume"] = dict(recent[-1]["receipt"],
                remaining=[g["id"] for g in packet.get("goals", []) if g["state"] != "supported"],
                refs=recent[-1]["refs"])
            return True
        return False

    def recover(self, operation, error=None, *, detail="", **kwargs):
        event = self.recovery.observe(operation, error, **kwargs)
        if (event and self.board and self.task and not kwargs.get("handoff")
                and event["action"] in ("replan", "stop") and self.current.get("scope")):
            revision, _ = self.current["scope"]()
            available = set(self.workspace.current_refs(revision))
            produced = [s["ref"] for s in self.workspace.steps[self.start_step:]
                        if s.get("status") == "ok" and s.get("ref") in available]
            if produced:
                if not error:
                    self.recovery.replans -= 1
                event.update(action="replan", replans=self.recovery.replans, partial_refs=produced)
                self.hand_back(revision, "操作受阻，已保留有效结果，待核验剩余目标。",
                               stalled=True, cause=event["code"])
                self.emit("recovery_step", event)
                return event
        if event:
            self.emit("recovery_step", event)
            if event["action"] in ("replan", "stop"):
                if self.task and self.route == "table" and self.current.get("scope"):
                    self.blocked_return(event, self.current["scope"], detail)
                else:
                    self.end_task("failed", event["code"])
                self.pending_job = self.tree_job = self.job = None
        return event

    def agent_tools(self, tools):
        agents = {}
        if self.board:
            from .specialists import SPECIALISTS
            for role, spec in SPECIALISTS.items():
                available = [tools[n] for n in spec.tools if n in tools and n not in self.recovery.blocked]
                if available and role not in self.recovery.blocked:
                    agents[role] = available
            return agents
        for name, tool in tools.items():
            role = OWNER[name]
            if role != "supervisor" and role not in self.recovery.blocked and name not in self.recovery.blocked:
                agents.setdefault(role, []).append(tool)
        return agents

    def begin_analysis(self, goals):
        from .workspace import AnalysisBoard
        from .specialists import SPECIALISTS
        self.agent_specs.update(SPECIALISTS)
        self.goals = goals
        self.board = AnalysisBoard(goals, self.workspace, self.ledger)

    def assign_task(self, assignment, revision, goal_ids=()):
        ids = self.board.assign(goal_ids, revision) if self.board else ()
        key = digest([assignment.role, " ".join(assignment.goal.casefold().split()), revision,
                      self.workspace.current_refs(revision)])
        attempts = self.assignment_attempts.get(key, 0) + 1
        self.assignment_attempts[key] = attempts
        if attempts > self.limits.repeat_limit:
            raise tool_protocol.ProtocolError("duplicate_assignment", "同一目标和数据版本已反复委派，请复用成果或修改目标")
        self.contract = assignment.model_dump()
        self.task = self.ledger.assign(assignment, digest([self.workspace.scope, revision]), ids)
        self.ledger.transition(self.task.id, "running")
        if ids:
            self.contract["goal_ids"] = list(ids)
        self.start_step = len(self.workspace.steps)
        self.feedback = []
        self.last_call = None
        if self.board:
            self.recovery.reset_window()
        return ActiveAssignment(**assignment.model_dump())

    def task_summary(self):
        return [dict(id=t.id, role=t.assignment.role, goal=t.assignment.goal,
                     state=self.ledger.events[t.id][-1].state)
                for t in list(self.ledger.tasks.values())[-6:]]

    def recent_returns(self, revision):
        refs = set(self.workspace.current_refs(revision))
        return [result for result in self.returns
                if result.get("revision") == digest([self.workspace.scope, revision])
                and refs.issuperset(result["refs"])][-3:]

    def end_task(self, state, summary="", refs=()):
        if not self.board and state in {"blocked", "failed", "superseded"}:
            self.backlog.clear()
        if self.task:
            self.ledger.transition(self.task.id, state, summary=summary, refs=tuple(refs))
            self.task = None

    def hand_back(self, revision, reason, *, stalled=False, cause=None):
        """A milestone is ready for another role. This does not accept the goal."""
        if not (self.board and self.pending_job and self.task):
            return
        self.job = self.pending_job
        self.return_task(TableReturn(reason="other_role", summary=reason,
            suggestion="先检查已交还结果，优先处理缺少证据的目标。"), revision)
        self.pending_job = self.job = None
        self.transfer_note = dict(version=digest(revision), role=self.returns[-1]["role"],
            goal_ids=self.returns[-1].get("goal_ids", []), refs=self.returns[-1]["refs"],
            pending=self.returns[-1]["acceptance"], cause=cause or reason, stalled=stalled)

    def next_assignment(self, revision, agents):
        note = self.transfer_note
        if note and note["version"] != digest(revision):
            self.transfer_note = note = None
        self.backlog[:] = [job for job in self.backlog if job[0] == digest(revision)]
        for idx, (version, assignment, ids) in enumerate(self.backlog):
            if (version == digest(revision) and assignment.role in agents
                    and (not note or assignment.role != note["role"])
                    and self.board.ready(ids, revision)):
                self.backlog.pop(idx)
                return assignment, ids
        return None

    def return_task(self, result, revision, reused=()):
        current_refs = set(self.workspace.current_refs(revision))
        refs = list(dict.fromkeys(step["ref"] for step in self.workspace.steps[self.start_step:]
                                  if step.get("status") == "ok" and step.get("ref") in current_refs))
        refs.extend(n for n in reused if n in current_refs and n not in refs)
        state = "reviewing" if result.reason == "done" else "blocked"
        if self.board and self.task:
            if state == "blocked" and refs:
                state = "partial"
            self.board.submit(self.task, refs, revision, "done" if state == "reviewing" else state)
        returned = dict(**result.model_dump(), **self.contract, refs=refs, state=state,
                        revision=digest([self.workspace.scope, revision]))
        self.end_task(state, result.summary, refs)
        self.returns.append(returned)
        self.emit("agent_return", returned)
        if not refs and not any(step["status"] == "ok" for step in self.workspace.steps[self.start_step:]):
            event = self.recover(self.job.role, "empty_return", handoff=True)
            if event["action"] == "stop":
                raise ValueError("连续交接未产生新证据")

    def yield_control(self, summary, revision, reused=()):
        if self.pending_job and self.task:
            self.job = self.pending_job
            self.return_task(TableReturn(reason="done", summary=summary), revision, reused)
            self.pending_job = self.job = None

    def token_ledger(self):
        return token_ledger(self.limits)

    def supervisor_context(self, messages, agents, transfer):
        packet = json.loads(messages[1].content)
        for key in ("history", "python_context", "tool_context", "reviewed_examples"):
            packet.pop(key, None)
        packet["capabilities"] = {role: [t.__name__ for t in toolkit]
                                  for role, toolkit in agents.items()}
        packet["returns"] = self.recent_returns(self.current.get("preparation"))
        packet["task_ledger"] = self.task_summary()
        packet["completion"] = transfer.get("completion", {})
        if "handoff" in packet:
            packet["handoff"] = {k:v for k,v in transfer.items() if k not in ("completion","objectives")}
        tail = messages[2:]
        if self.route == "table" and tail and tail[-1].type == "human":
            # Keep the latest correction, never replay a failed specialist call as supervisor history.
            tail = tail[-1:]
        boundary = next((i for i in range(len(tail)-1, -1, -1) if tail[i].type == "ai"), 0)
        guide = ("你负责调度和验收。可直接查看数据概况或澄清需求。分析、建模和数据变换须委派。"
                 "按 capabilities 中实际可用的工具逐项委派，一次只发一个委派。区分数据准备与计算，按交付目标复用已有成果。验收依据来自工作区，交还摘要仅作线索。")
        if self.route == "table":
            from .specialists import GUIDE
            guide = messages[0].content + (GUIDE if self.board else SUPERVISOR)
        if self.route == "table" and packet.get("goals"):
            # Shared cards supersede the specialist tool transcript, including generated code.
            packet["returns"] = [{k:v for k,v in r.items() if k in
                                  ("role","refs","reason","summary","suggestion")} for r in packet["returns"]]
            if tail and tail[-1].type == "tool" and not transfer.get("last_error"):
                boundary = len(tail)
        if self.board:
            packet.get("handoff", {}).pop("evidence", None)
            packet["goals"] = self.board.progress(self.current["preparation"])
            packet["deliveries"] = self.board.deliveries(self.current["preparation"])
        if self.resume_context(packet):
            guide += "上次委派受阻。resume 是当前数据版本的交接记录，按 capabilities 选择能继续的角色，复用成功步骤。"
            if tail and tail[-1].type == "tool":
                boundary = len(tail)
        return [SystemMessage(content=guide + context.encode({r: self.agent_specs[r].purpose for r in agents})),
                HumanMessage(content=context.encode(packet)), *tail[boundary:]]

    def specialist_context(self, messages, allowed, transfer, usage, slots):
        base = json.loads(messages[1].content)
        for key in ("history", "handoff", "previous_suggestions", "reviewed_examples", "evidence_review"):
            base.pop(key, None)
        names = {tool.__name__ for tool in allowed}
        if "RunPython" not in names:
            base.pop("python_context", None)
        if isinstance(base.get("tool_context"), dict):
            base["tool_context"] = {key: value for key, value in base["tool_context"].items()
                                    if key in names or key not in OWNER}
        base["completion"] = transfer.get("completion", {})
        contract = base["completion"].get("contract")
        if contract and contract["producers"]:
            base["primary_access"] = dict(available=sorted(names.intersection(contract["producers"])),
                instruction="已有主成果则复用。若缺少前置成果且不能生成，交还依赖，勿反复计算替代指标。")
        if self.route == "table":
            base["field_access"] = {k: transfer.get(k, []) for k in ("join_keys", "excluded")}
            if transfer.get("transform_feedback"):
                base["transform_feedback"] = transfer["transform_feedback"]
        base["capabilities"] = sorted(names)
        self.resume_context(base)
        base["prior_returns"] = [dict(role=r["role"], refs=r["refs"], reason=r["reason"],
                                      summary=r["summary"][:180]) for r in
                                 self.recent_returns(self.current.get("preparation"))[-2:]]
        refs = self.job.refs
        last = messages[-1]
        if (self.last_call and last.type == "tool") or (len(messages) > 2 and last.type == "human"):
            action = self.last_call
            if self.route == "table" and last.type == "tool":
                try:
                    obs = json.loads(last.content)
                except ValueError:
                    obs = {"feedback": last.content[:360]}
                if not isinstance(obs, dict):
                    obs = {"feedback": last.content[:360]}
                if obs.get("status") == "ok":
                    action = action.get("tool", action.get("batch"))
                    obs = {k:v for k,v in obs.items() if k in
                           ("ref","status","version","changes","reused","recovery","suggestion","source_ref","measurements")}
                result = context.encode(obs)
            else:
                result = last.content
            self.feedback.append(dict(action=action, result=result[:1500]))
        ledger = usage["tokens"]
        base.update(assignment=self.contract, authorized_evidence=list(refs),
                    evidence=[dict(ref=n, summary=context.encode(self.workspace.read(n))[:420]) for n in refs[-8:]],
                    local_history=self.feedback[-2:], recovery=self.current.get("recovery"),
                    remaining_budget=dict(plans=slots, tools=self.budget.remaining("tools"),
                                          tokens=max(0, ledger["limit"]-ledger["spent"]) if ledger["limit"] else None))
        if self.board:
            base.pop("evidence", None)
            base["goals"] = self.board.progress(self.current["preparation"])
            base["deliveries"] = self.board.deliveries(self.current["preparation"])
            base["local_outputs"] = [n for n in refs if self.workspace.artifacts[n].task_id == self.task.id]
            base["outstanding_elsewhere"] = [g["id"] for g in base["goals"]
                if g["id"] not in self.task.goal_ids and g["state"] != "supported"]
        if self.route == "sql":
            instructions = messages[0].content
        else:
            from .specialists import ROLE_GUIDE
            guides = ROLE_GUIDE if self.board else ROLE_GUIDES
            instructions = messages[0].content + guides.get(self.job.role, "") + SPECIALIST
        return [SystemMessage(content=instructions + "\n" + self.agent_specs[self.job.role].purpose +
                              "。已有足够成果就交还，缺证据则继续或明确受阻。"),
                HumanMessage(content=context.encode(base))]

    def select(self, model, messages, tools, cfg, usage, timeout, slots, local=False):
        """Use one supervisor and the same role boundary for SQL and table adapters."""
        self.job = None
        self.authorized_tools = []
        self.active_operation = "supervisor"
        first_request = self.requests
        transfer = self.current.get("handoff", {})
        revision = self.current.get("preparation")
        tools = [tool for tool in tools if tool.__name__ not in self.recovery.blocked]
        agents = self.agent_tools({tool.__name__: tool for tool in tools})
        if transfer.get("final_only") or "Delegate" in self.recovery.blocked:
            agents.clear()
        usage.setdefault("tokens", self.token_ledger())
        pending = self.pending_job
        self.pending_job = None
        if not self.board and pending and self.contract.get("artifact_fields"):
            required = set(self.contract["artifact_fields"])
            latest_refs = {step.get("ref") for step in self.workspace.steps[self.start_step:]
                           if step["status"] == "ok"}
            matches = [ref for ref in self.workspace.current_refs(revision)
                       if ref in latest_refs and required <= self.workspace.read(ref).keys()]
            if matches:
                self.job = pending
                self.return_task(TableReturn(reason="done", summary="成果字段已齐备，待主控核验"), revision)
                pending = self.job = None

        def left():
            return slots - (self.requests - first_request)

        def ask(role, allowed, source):
            self.active_operation = role
            self.authorized_tools = allowed
            catalog = index(self.workspace, revision) if self.route == "table" else []
            if self.route == "table" and self.goals.goals:
                source[0] = SystemMessage(content=source[0].content +
                    "。question 与 requirements.constraints 是原始验收依据。委派和探索不能改写用户条件，"
                    "交还时说明证据对应的条件及缺口。")
            pages = []
            if self.board:
                from .specialists import brief
                packet = json.loads(source[1].content)
                packet["workspace_state"] = self.board.snapshot(revision)
                if self.transfer_note and self.transfer_note["version"] == digest(revision):
                    packet["incoming_handoff"] = self.transfer_note
                packet["results"] = brief(self.workspace, revision, cfg.context_budget // 5)
                inline = {x["ref"] for x in packet["results"] if "facts" in x}
                catalog = [entry for entry in catalog if entry[0] not in inline]
                source[1] = HumanMessage(content=context.encode(packet))
            if catalog:
                pages = self.page_cache.setdefault((role, digest(revision)), [])
                packet = json.loads(source[1].content)
                packet["measurement_index"] = catalog
                if pages:
                    packet["metric_pages"] = pages
                source = [SystemMessage(content=source[0].content +
                    "。measurement_index 为 [ref,用途,指标数]。先复用成果，按需读取指标，不重复计算已有内容。"),
                    HumanMessage(content=context.encode(packet)), *source[2:]]
            allowed = [describe_schema(tool) for tool in allowed]
            reused_page = False
            if (self.board and not local and str(getattr(cfg, "model", "")).lower().startswith("deepseek")
                    and left() > max(3, self.limits.report + 1)):
                from .compression import compress
                def summarize_older(schema, inputs, stats):
                    self.requests += 1
                    return invoke_tools(model, [schema], inputs, stats, usage,
                                        "context_summary", timeout(), local)
                source = compress(source, allowed, cfg.context_budget, role, revision,
                                  self.summary_cache, summarize_older)
                if catalog:
                    packet = json.loads(source[1].content)
            while True:
                choices = allowed
                if catalog and not reused_page and left() > 2 and self.budget.remaining("tools") > 1:
                    choices = [*allowed, ReadEvidence]
                try:
                    inputs, stats = context.fit(source, choices, cfg.context_budget)
                except ValueError as exc:
                    raise tool_protocol.ProtocolError("context_limit", str(exc)) from None
                self.requests += 1
                msg = invoke_tools(model, choices, inputs, stats, usage, role, timeout(), local)
                if not any(c["name"] == "ReadEvidence" for c in msg.tool_calls):
                    return msg
                if ReadEvidence not in choices or msg.invalid_tool_calls:
                    raise tool_protocol.ProtocolError("invalid_page", "请使用已提供的证据页")
                try:
                    requests = [ReadEvidence.model_validate(c["args"]) for c in msg.tool_calls
                                if c["name"] == "ReadEvidence"]
                    unique = {(r.ref,r.offset):r for r in requests}
                    if len(unique) >= self.budget.remaining("tools"):
                        raise ValueError
                    fetched = [page(self.workspace, revision, r) for r in list(unique.values())[:2]]
                except ValueError:
                    raise tool_protocol.ProtocolError("invalid_page", "核对当前版本的指标编号、偏移量与预算") from None
                seen = self.read_index.setdefault((role, digest(revision)), set())
                keys = {(data["ref"], data["offset"]) for data in fetched}
                reused_page = keys <= seen
                for data in fetched:
                    if data in pages:
                        pages.remove(data)
                    key = data["ref"], data["offset"]
                    if key not in seen:
                        seen.add(key)
                        self.budget.charge_tool()
                        self.emit("evidence_read", dict(role=role, ref=data["ref"], offset=data["offset"]))
                    pages.append(data)
                packet["read_offsets"] = sorted(seen)
                # Reviewing a previously read page is normal. Count only consecutive
                # re-reads within the same assignment and unchanged output set.
                stall_key = (self.task.id if self.task else role, digest(revision),
                             tuple(self.workspace.current_refs(revision)))
                self.read_stalls[stall_key] = self.read_stalls.get(stall_key, 0) + 1 if reused_page else 0
                if reused_page:
                    self.emit("evidence_reuse", dict(role=role, pages=sorted(keys)))
                    packet["read_hint"] = "这些页已经读取，按现有证据继续计算或交还，不必重新核对。"
                    if self.board and self.task and self.read_stalls[stall_key] >= self.limits.repeat_limit:
                        self.hand_back(revision, "证据翻页未产生新信息，保留现有指标交给下一角色。", stalled=True)
                        return None
                del pages[:-2]
                packet["metric_pages"] = pages
                packet["read_status"] = dict(returned=len(fetched), pending=len(unique)-len(fetched),
                    deferred=[c["name"] for c in msg.tool_calls if c["name"] != "ReadEvidence"],
                    instruction="仅完成证据读取。复用已返回的指标，其他操作尚未执行。")
                source[1] = HumanMessage(content=context.encode(packet))

        while True:
            if pending and pending.role in agents and not transfer.get("final_only") and (left() >= 2 or self.current.get("sql_repair")):
                self.job = pending.model_copy(update={"refs": self.workspace.current_refs(revision)})
                allowed = list(agents[pending.role])
                if not self.current.get("sql_repair"):
                    allowed.append(TableReturn)
                source = self.specialist_context(messages, allowed, transfer, usage, left())
                # A rejected response can be corrected without dispatching the same task again.
                self.pending_job = self.job
                msg = ask(pending.role, allowed, source)
                if msg is None:
                    pending = None
                    continue
                self.transfer_note = None
                batch = msg.tool_calls
                if len(batch) > 1 and revision is not None and not msg.invalid_tool_calls:
                    if any(not call.get("id") or call["name"] not in {
                        tool.__name__ for tool in allowed if tool is not TableReturn
                    } or not assigned_reference(call, self.job.refs) for call in batch):
                        raise tool_protocol.ProtocolError("invalid_batch", "批次含有未授权操作或成果")
                    self.last_call = {"batch": [call["name"] for call in batch]}
                    return msg
                call = tool_protocol.read_call(msg, allowed, require_id=True)
                self.active_operation = call["name"]
                if call["name"] != "ReturnControl":
                    if not assigned_reference(call, self.job.refs):
                        raise tool_protocol.ProtocolError("unassigned_ref", "仅可使用当前版本的成果")
                    self.last_call = {"tool": call["name"], "args": call["args"]}
                    return msg
                try:
                    result = TableReturn.model_validate(call["args"])
                except ValidationError as exc:
                    raise tool_protocol.ProtocolError.invalid("bad_return", exc) from None
                self.return_task(result, revision)
                agents = self.agent_tools({tool.__name__: tool for tool in tools})
                pending = self.pending_job = self.job = None
                if left() < 1:
                    raise tool_protocol.ProtocolError("no_capacity", "本次交接预算已耗尽")
                continue

            if pending:
                self.end_task("superseded", "当前角色没有可执行的操作")
                pending = None
            if self.board and self.backlog and agents and left() >= 2:
                ready = self.next_assignment(revision, agents)
                if ready:
                    assignment, ids = ready
                    pending = self.assign_task(assignment, revision, ids)
                    self.emit("handoff",dict(role=pending.role,task_id=self.task.id,remaining=left(),
                                             refs=list(self.workspace.current_refs(revision))))
                    continue
            if self.transfer_note and self.transfer_note["version"] == digest(revision):
                if self.transfer_note["stalled"] and len(agents) > 1:
                    agents.pop(self.transfer_note["role"], None)
            allowed = [tool for tool in tools if tool.__name__ in SUPERVISOR_TOOLS
                       and (tool.__name__ != "ProfileDataset" or (left() >= 2 and not transfer.get("final_only")))]
            schema = None
            if left() >= 2 and agents:
                schema = delegation_schema(agents, self.board is not None)
                allowed.append(schema)
            if not allowed:
                raise tool_protocol.ProtocolError("no_capacity", "没有可继续执行的主控操作")
            source = self.supervisor_context(messages, agents if schema else {}, transfer)
            msg = ask("supervisor", allowed, source)
            if not msg.tool_calls:
                tool_protocol.read_call(msg, allowed)
            if any(call["name"] not in {tool.__name__ for tool in allowed} for call in msg.tool_calls):
                raise tool_protocol.ProtocolError("role_scope", "主控仅可查看概况、调度或验收")
            if not any(call["name"] == "Delegate" for call in msg.tool_calls):
                return msg
            self.active_operation = "Delegate"
            if self.board and len(msg.tool_calls)>1 and not msg.invalid_tool_calls:
                try:
                    planned = [schema.model_validate(c["args"]) for c in msg.tool_calls
                               if c["name"] == "Delegate" and c.get("id")]
                    if len(planned) != len(msg.tool_calls) or len(planned) > left():
                        raise ValueError
                    jobs = [(digest(revision),Assignment.model_validate(x.model_dump(exclude={"goal_ids"})),
                             self.board.assign(x.goal_ids,revision)) for x in planned]
                    self.backlog = jobs[1:] + [job for job in self.backlog if job not in jobs]
                except ValueError:
                    raise tool_protocol.ProtocolError("bad_plan","仅批量提交独立委派，核对目标编号和剩余预算") from None
                msg = msg.model_copy(update={"tool_calls":msg.tool_calls[:1]})
            wire = tool_protocol.read_call(msg, allowed, require_id=True)
            try:
                draft = schema.model_validate(wire["args"])
                assignment = Assignment.model_validate(draft.model_dump(exclude={"goal_ids"}))
            except ValidationError as exc:
                raise tool_protocol.ProtocolError.invalid("bad_handoff", exc) from None
            pending = self.assign_task(assignment, revision, getattr(draft, "goal_ids", ()))
            self.emit("handoff", {"role": pending.role, "task_id": self.task.id,
                                  "refs": list(self.workspace.current_refs(revision)), "remaining": left()})

    def observe_node(self, node):
        op = node["step"]["op"]
        if node["status"] != "ok":
            self.recover(op, "invalid_experiment", signature=digest(node["step"]))
            return
        ref = node["id"]
        parents = [node["step"].get(key) for key in ("parent", "other")]
        summary = dict(ref=ref, op=op, method=node["result"].get("method", "experiment"))
        self.workspace.publish(ref, op, node, summary,
                               [n for n in parents if n in self.workspace.cards],
                               revision=self.current.get("preparation"))
        if self.workspace.steps and self.workspace.steps[-1]["tool"] == op:
            self.workspace.steps[-1]["ref"] = ref
        self.recover(op, evidence=digest([node["step"], summary["method"]]))

    def plan_tree(self, ctx, request, operations, limit):
        """Adapt experiment nodes to the same assignment and tool authorization rules."""
        self.job = None
        pending = self.tree_job
        self.tree_job = None
        slots = ExecutionLoop(min(self.limits.exploration_plans, limit)).available(self.requests)
        revision = self.current.get("preparation")
        agents = self.agent_tools({op: op for op in operations if op not in SUPERVISOR_TOOLS})
        nodes = [node for node in ctx["history"] if node.get("status", "ok") == "ok"
                 and not node.get("closed")]
        refs = [node["id"] for node in nodes]
        direct = [op for op in ("profile", "prune", "finish")
                  if op == "finish" or (op in operations and op not in self.recovery.blocked)]
        operation = "supervisor"
        try:
            while slots > 0:
                expert = pending and pending.role in agents
                allowed = agents[pending.role] if expert else direct
                role = pending.role if expert else "supervisor"
                body = dict(ctx, history=nodes[-8:], request_slots=slots)
                body["correction"] = getattr(self, "correction", None)
                roles = {} if expert or slots < 2 else {r: ROLES[r][0] for r in agents}
                if expert:
                    body["assignment"] = self.contract
                    body["authorized_evidence"] = refs
                    self.tree_job = pending
                else:
                    body["task_ledger"] = self.task_summary()
                operation = role
                self.requests += 1
                slots -= 1
                name, args = request(body, role, allowed, roles)
                if name not in ("Delegate", "ReturnControl", "ExplorationSteps"):
                    raise tool_protocol.ProtocolError("unavailable", "实验工具未注册")
                if name == "Delegate" and roles:
                    operation = name
                    assignment = Assignment.model_validate(args)
                    if assignment.role not in roles:
                        raise tool_protocol.ProtocolError("unavailable_role", "该角色无可用工具")
                    pending = self.assign_task(assignment, revision)
                    self.emit("handoff", {"role": pending.role, "task_id": self.task.id, "refs": refs})
                    continue
                if name == "ReturnControl" and expert:
                    result = TableReturn.model_validate(args)
                    self.job = pending
                    self.return_task(result, revision)
                    pending = self.job = self.tree_job = None
                    continue
                steps = args.get("steps", [])
                if name != "ExplorationSteps" or not steps or any(
                    step["op"] not in allowed
                    or any(step.get(k) and step[k] not in refs for k in ("parent", "other"))
                    for step in steps
                ):
                    raise tool_protocol.ProtocolError("wrong_scope", "请使用授权操作和有效成果编号")
                if expert:
                    self.job = pending.model_copy(update={"refs": refs})
                    self.tree_job = self.job
                self.correction = None
                return {"steps": steps}
        except (tool_protocol.ProtocolError, ValidationError) as exc:
            event = self.recover(operation, getattr(exc, "code", "invalid_arguments"), handoff=True)
            self.correction = str(exc)[:160]
            self.emit("tool_repair", {"hint": self.correction})
            if event["action"] == "stop":
                slots = 0
            else:
                raise
        self.end_task("blocked", "探索规划结束")
        return {"steps": [{"op": "finish", "why": "探索规划结束，保留已验证成果"}]}

    def requires_delegation(self):
        return True

    def authorize(self, tool):
        if tool in self.recovery.blocked:
            raise ValueError("当前输入下该操作已暂停，请改用其他可用能力")
        owner = OWNER[tool]
        if self.job and (tool not in self.agent_specs[self.job.role].tools if self.board else owner != self.job.role):
            raise ValueError("工具超出委派范围")
        if not self.job and tool not in SUPERVISOR_TOOLS:
            raise ValueError("分析操作必须委派给专业 Agent")

    def execute(self, tool, fn, *, arguments=None, replay=False):
        if not replay:
            self.authorize(tool)
        if self.route == "exploration":
            self.budget.charge_tool()
        role = self.job.role if self.job else ("workflow" if replay else "supervisor")
        started = monotonic()
        call = ToolCall(id=f"C{len(self.workspace.steps)+1}", role=role, name=tool,
                        task_id=self.task.id if self.task else None, arguments=arguments or {},
                        revision=digest([self.workspace.scope, self.current.get("preparation")]))
        event = call.model_dump(exclude={"arguments"})
        self.emit("tool_call", event)
        step = {
            "index": len(self.workspace.steps) + 1,
            "role": role,
            "tool": tool,
            "delegated": bool(self.job),
            "refs": self.job.refs if self.job else [],
        }
        self.workspace.steps.append(step)
        try:
            result = fn()
        except Exception:
            step["status"] = "error"
            self.emit("agent_step", step.copy())
            self.emit("tool_result", ToolResult(call_id=call.id, status="error",
                      error_code="execution_error", duration_ms=int((monotonic()-started)*1000)).model_dump())
            raise
        step["status"] = "ok"
        if isinstance(result, dict) and isinstance(result.get("ref"), int):
            step["ref"] = result["ref"]
        self.emit("agent_step", step.copy())
        self.emit("tool_result", ToolResult(call_id=call.id, status="ok",
                  refs=(step["ref"],) if "ref" in step else (),
                  duration_ms=int((monotonic()-started)*1000)).model_dump())
        return result

    def attach(self, outcome):
        if self.task:
            self.end_task("reviewing" if any(step.get("ref") for step in self.workspace.steps[self.start_step:])
                          else "blocked", "分析轮次结束",
                          [step["ref"] for step in self.workspace.steps[self.start_step:] if step.get("ref")])
        if outcome[2] is not None:
            result = outcome[2]
            accepted = {result.get("summary", {}).get("ref")}
            verification = result.get("verification", {})
            for evidence in verification.get("coverage", []):
                accepted.add(evidence.get("ref"))
            if outcome[0] == "succeeded" and verification.get("partial") is False:
                for task_id, events in self.ledger.events.items():
                    latest = events[-1]
                    if latest.state == "reviewing" and latest.refs and set(latest.refs) <= accepted:
                        self.ledger.transition(task_id, "completed", refs=latest.refs)
            result["workspace"] = self.workspace.manifest()
            if self.board:
                result["workspace"]["board"] = self.board.manifest()
            if self.goals.goals:
                self.goals.bind(digest([self.workspace.scope, result.get("preparation", {})]))
                result["workspace"].update(goals=self.goals.snapshot(), reviews=self.goals.history)
            outcome[2]["workspace"]["tasks"] = self.ledger.manifest()
        return outcome
