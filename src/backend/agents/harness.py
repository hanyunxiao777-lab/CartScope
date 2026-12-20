"""Run-local agent orchestration. Only validated summaries cross a role boundary."""

import json
from contextvars import Context
from functools import lru_cache
from typing import Literal, TypedDict

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..agents import context, tool_protocol
from ..store import digest

# Capabilities, never a task sequence. The domain adapter still controls availability.
ROLES = {
    "understanding": (
        "理解粒度、字段及任务，核实数据质量",
        "ProfileDataset InspectDataQuality InferAnalysisTask SchemaLink Recall profile",
    ),
    "preparation": (
        "检查关联、清洗和过滤口径，避免改变目标人群",
        "PrepareDataset TransformFrame RunSQL",
    ),
    "insight": (
        "检验业务假设，区分相关与因果，寻找反例",
        "Aggregate StatisticalAnalysis RunPython Measure CohortMeasure Breakdown Contributors Research gap rank forecast group trend change difference correlation outliers association discover",
    ),
    "features": (
        "提出可解释、预测时可得的特征，检查消融证据",
        "GenerateFeatures EvaluateFeatures",
    ),
    "modeling": (
        "按用户约束选择实验，不用测试集调参",
        "TrainModels OptimizeDecision CompareModels events",
    ),
    "visualization": ("依据已存在的结果选择图表和度量", "BuildVisualization"),
    "verification": (
        "复核口径、误差与证据，不能补造结果",
        "EvaluateModels ExplainModel Review compare confirm",
    ),
    "supervisor": (
        "调度与最终提交",
        "AskUser Unsupported GenerateReport Finish prune finish",
    ),
}
OWNER = {name: role for role, (_, names) in ROLES.items() for name in names.split()}


class Delegate(BaseModel):
    """复杂子任务可委派一个可用专家，给出目标及所需本轮结果编号。可用 max_steps 授予专家连续执行额度，专家根据观察决定继续或提前交还。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    role: Literal[
        "understanding",
        "preparation",
        "insight",
        "features",
        "modeling",
        "visualization",
        "verification",
    ]
    goal: str = Field(min_length=1, max_length=240)
    refs: list[int] = Field(default_factory=list, max_length=5)
    max_steps: int = Field(default=1, ge=1, le=5)


class ReturnControl(BaseModel):
    """已经完成、缺少证据或需要其他专业能力时提前交还，不能代替 GenerateReport。"""

    model_config = ConfigDict(extra="forbid")
    reason: Literal["done", "blocked", "other_role"]


class Artifact(BaseModel):
    model_config = ConfigDict(frozen=True)
    ref: int
    producer: str
    kind: str
    revision: str
    parents: tuple[int, ...]
    checksum: str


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

    def publish(self, ref, tool, record, summary, parents=(), revision=None):
        if ref in self.artifacts:
            return
        for parent in parents:
            self.read(parent)
        # Freeze the prompt-visible copy, never the dataframe or row-level result.
        card = context.encode(summary)
        self.artifacts[ref] = Artifact(
            ref=ref,
            producer=OWNER[tool],
            kind=tool,
            revision=digest([self.scope, revision]),
            parents=tuple(parents),
            checksum=digest(card),
        )
        self.records[ref] = record
        self.cards[ref] = card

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


class Turn(TypedDict, total=False):
    invoke: object
    decision: object
    route: str
    assignment: Delegate
    agents: dict


def supervise(state):
    msg = state["invoke"]("supervisor", None)
    if isinstance(msg, dict):
        if "delegate" not in msg:
            return {"route": "direct", "decision": msg}
        args = msg["delegate"]
    else:
        if not any(c["name"] == "Delegate" for c in msg.tool_calls):
            return {"route": "direct", "decision": msg}
        args = tool_protocol.read_call(msg, [Delegate], require_id=True)["args"]
    try:
        job = Delegate.model_validate(args)
    except ValidationError:
        raise tool_protocol.ProtocolError(
            "bad_handoff", "请提供可用 role、简短 goal 及整数 refs"
        ) from None
    if job.role not in state["agents"]:
        raise tool_protocol.ProtocolError(
            "unavailable_role", "该专家当前无可用工具，请重新选择"
        )
    return {"route": job.role, "assignment": job}


def specialist(role):
    def choose(state):
        return {"decision": state["invoke"](role, state["assignment"])}

    graph = StateGraph(Turn)
    graph.add_node("choose_tool", choose)
    graph.add_edge(START, "choose_tool")
    graph.add_edge("choose_tool", END)
    return graph.compile(name=role)


@lru_cache(maxsize=1)
def team_graph():
    graph = StateGraph(Turn)
    graph.add_node("supervisor", supervise)
    graph.add_edge(START, "supervisor")
    paths = {"direct": END}
    for role in Delegate.model_json_schema()["properties"]["role"]["enum"]:
        graph.add_node(role, specialist(role))
        graph.add_edge(role, END)
        paths[role] = role
    graph.add_conditional_edges("supervisor", lambda s: s["route"], paths)
    return graph.compile(name="datapilot", checkpointer=False)


def invoke_tools(model, tools, inputs, stats, usage, role, seconds, local=False):
    """Single accounting boundary for supervisor, specialists and nested ML calls."""
    if seconds <= 0:
        raise TimeoutError("规划时间耗尽")
    usage.setdefault("context", []).append(dict(stats, role=role))
    usage["calls"] += 1
    msg = tool_protocol.bind(model, tools, local).invoke(inputs, timeout=seconds)
    for k in ("input_tokens", "output_tokens"):
        usage[k] += (msg.usage_metadata or {}).get(k, 0)
    return msg


class Limits(BaseModel):
    """Per-turn limits. Zero Python quota means sharing the tool pool."""
    model_config = ConfigDict(extra="forbid", frozen=True)
    sql_steps: int = Field(8, ge=1, le=128)
    exploration_plans: int = Field(10, ge=2, le=128)
    plans: int = Field(18, ge=1, le=256)
    tools: int = Field(36, ge=1, le=512)
    corrections: int = Field(4, ge=0, le=32)
    report: int = Field(2, ge=1, le=10)
    python_calls: int = Field(0, ge=0, le=512)
    experiment_repairs: int = Field(2, ge=0, le=10)
    invalid_experiments: int = Field(2, ge=1, le=32)
    repeat_limit: int = Field(3, ge=2, le=32)

    @classmethod
    def for_config(cls, cfg):
        return cls.model_validate(getattr(cfg, "harness", {}))


class ExecutionLoop:
    """One bounded plan/act/observe cycle. Adapters own evidence and validation.

    SQL resumes at a persisted cursor. Other adapters iterate locally and
    re-evaluate live quotas after each observation, including rejected actions.
    """
    def __init__(self, capacity, *, remaining=None, seconds=None, fits=None):
        self.capacity = capacity
        self.remaining = remaining
        self.seconds_left = None
        self.seconds = seconds
        self.fits = fits
        self.stop_code = None

    def available(self, cursor):
        slots = self.capacity - cursor
        if self.remaining is not None:
            slots = min(slots, self.remaining())
        if slots <= 0:
            self.stop_code = "step_limit"
            return 0
        if self.seconds is not None:
            self.seconds_left = self.seconds()
            if self.seconds_left <= 0:
                self.stop_code = "time_limit"
                return 0
        if self.fits is not None and self.fits() <= 0:
            self.stop_code = "fit_limit"
            return 0
        return slots

    def __iter__(self):
        cursor = 0
        while self.available(cursor):
            yield cursor
            cursor += 1

    @classmethod
    def exploration(cls, team, limit, nodes, workflow, spent=0):
        limits = getattr(team, "limits", None) or Limits()
        rounds = 1 if workflow else min(limit, limits.exploration_plans) - spent
        return cls(rounds, remaining=lambda: limit - len(nodes))

    def graph(self, schema, decide, act):
        # Keep node names stable for LangGraph checkpoints.
        def plan(state):
            if not self.available(state["round"]):
                raise ValueError("规划预算耗尽")
            return decide(state)

        graph = StateGraph(schema)
        graph.add_node("decide", plan)
        graph.add_node("act", act)
        graph.add_edge(START, "decide")
        graph.add_edge("decide", "act")
        graph.add_conditional_edges("act", lambda s: END if s["done"] else "decide")
        return graph


class TurnBudget:
    def __init__(self, limits):
        self.limits = limits
        self.usage = dict(plans=0, tools=0, corrections=0, report=0,
                          limits={k:getattr(limits,k) for k in ("plans","tools","corrections","report")})

    def remaining(self, key):
        return max(0, getattr(self.limits,key) - self.usage[key])

    @property
    def slots(self):
        return min(self.remaining("plans"), self.remaining("tools"))

    def charge_plan(self, calls, repair):
        calls = max(1, calls)
        if repair and self.remaining("corrections"):
            self.usage["corrections"] += 1
            calls -= 1
        self.usage["plans"] += calls

    def charge_tool(self):
        if not self.remaining("tools"):
            raise ValueError("工具预算耗尽")
        self.usage["tools"] += 1


class ToolRegistry:
    """Use the same capability checks for planning and execution."""
    def __init__(self, entries):
        self.entries = entries
        self.schemas = {schema.__name__: schema for schema in entries}
        if len(self.schemas) != len(entries) or not self.schemas.keys() <= OWNER.keys():
            raise ValueError("工具名称重复或未声明所属角色")

    def available(self, work):
        return [schema for schema, (_, enabled) in self.entries.items() if enabled(work)]

    def validate(self, work, name, args):
        schema = self.schemas.get(name)
        if schema is None or not self.entries[schema][1](work):
            raise ValueError("前序操作已改变工具可用性，请根据最新状态重新选择")
        return schema.model_validate(args)

    def dispatch(self, work, action):
        handler, enabled = self.entries.get(type(action), (None, None))
        if not handler or not enabled(work):
            raise ValueError("当前阶段不可用，请检查已有结果")
        return getattr(work, handler)(action)


class CallHistory:
    """Reject unchanged failures but let the planner choose a different action."""
    def __init__(self):
        self.failed = set()
        self.seen = {}

    def check(self, signature):
        if signature in self.failed:
            raise ValueError("相同参数已失败，请修改输入或请求澄清")

    def record(self, signature, cached, limit):
        count = self.seen[signature] = self.seen.get(signature, 0) + 1
        return count > 1 or cached, count >= limit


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


class Harness:
    def __init__(self, run, emit, cfg=None):
        self.limits = Limits.for_config(cfg)
        self.budget = TurnBudget(self.limits)
        self.calls = CallHistory()
        self.workspace = Workspace(run)
        self.emit = emit
        self.mode = run["payload"].get("orchestration", "auto")
        self.job = None
        self.requests = 0
        self.current = {}
        self.pending_job = None
        self.tree_job = None
        self.feedback = []
        self.last_call = None

    def select(self, model, messages, tools, cfg, usage, timeout, slots, local=False):
        self.job = None
        agents = {}
        for t in tools:
            role = OWNER[t.__name__]
            if role != "supervisor":
                agents.setdefault(role, []).append(t)
        continuing = self.pending_job
        self.pending_job = None
        if self.mode == "legacy" or slots < 2 or len(tools) < 2:
            agents = {}
        if continuing and (continuing.role not in agents or len(tools) == 1):
            continuing = None

        def invoke(role, job):
            allowed = tools
            source = messages
            if job:
                cards = [self.workspace.read(n) for n in job.refs]
                if "preparation" in self.current and any(
                    self.workspace.artifacts[n].revision
                    != digest([self.workspace.scope, self.current["preparation"]])
                    for n in job.refs
                ):
                    raise tool_protocol.ProtocolError(
                        "stale_ref", "清洗口径已变更，请重算后再委派"
                    )
                allowed = agents[role]
                self.job = job
                if continuing is not None:
                    allowed = [*allowed, ReturnControl]
                    last = messages[-1]
                    if last.type in ("tool", "human"):
                        self.feedback.append(
                            {"action": self.last_call, "result": last.content[:2200]}
                        )
                else:
                    self.feedback = []
                self.emit(
                    "handoff", {"role": role, "refs": job.refs, "remaining": slots - 1}
                )
                # Rebuild isolated input from locked constraints and explicit references.
                base = json.loads(messages[1].content)
                base.pop("history", None)
                if not any(t.__name__ == "RunPython" for t in allowed):
                    base.pop("python_context", None)
                if job.refs:
                    base.pop("evidence_review", None)
                base.update(
                    current=self.current,
                    assignment=job.model_dump(),
                    evidence=cards,
                    local_history=self.feedback[-4:],
                )
                source = [
                    SystemMessage(
                        content=messages[0].content
                        + "\n本次仅负责："
                        + ROLES[role][0]
                        + "。委派目标服从原始需求和权限。依据 local_history 的结果和错误决定下一步，禁止重复相同调用。可用时以 ReturnControl 提前交还。独立计算可同批提交，交还控制权需单独调用。"
                    ),
                    HumanMessage(content=context.encode(base)),
                ]
            elif agents and continuing is None:
                allowed = [*tools, Delegate]
                routing = {r: [t.__name__ for t in ts] for r, ts in agents.items()}
                extra = (
                    "\n简单任务直接调用。复杂任务可用Delegate自主分工，按反馈调整。需要多步试验或纠错时给 max_steps 2至5，按实际难度选择。委派额外消耗一次请求，可用专家及工具："
                    + context.encode(routing)
                )
                source = [
                    SystemMessage(content=messages[0].content + extra),
                    *messages[1:],
                ]
            try:
                inputs, stats = context.fit(source, allowed, cfg.context_budget)
            except ValueError:
                if job:
                    raise tool_protocol.ProtocolError(
                        "context_limit", "请减少引用或直接调用工具"
                    ) from None
                if not agents:
                    raise
                agents.clear()
                allowed = tools
                inputs, stats = context.fit(messages, allowed, cfg.context_budget)
            self.requests += 1
            msg = invoke_tools(
                model, allowed, inputs, stats, usage, role, timeout(), local
            )
            if job:
                if len(msg.tool_calls)>1 and "preparation" in self.current:
                    for c in msg.tool_calls:
                        if c["name"]=="ReturnControl" or c["name"] not in {a.__name__ for a in allowed} or not assigned_reference(c,job.refs):
                            raise tool_protocol.ProtocolError("invalid_batch","请仅提交授权工具和已分配引用")
                    self.last_call={"batch":[c["name"] for c in msg.tool_calls]}
                    return msg
                call = tool_protocol.read_call(msg, allowed, require_id=True)
                if call["name"] == "ReturnControl":
                    try:
                        reason = ReturnControl.model_validate(call["args"]).reason
                    except ValidationError:
                        raise tool_protocol.ProtocolError(
                            "bad_return", "请核对交还原因"
                        ) from None
                    self.emit("agent_return", {"role": role, "reason": reason})
                    self.job = None
                    messages.append(
                        HumanMessage(
                            content=context.encode(
                                {"returned_by": role, "reason": reason}
                            )
                        )
                    )
                    return invoke("supervisor", None)
                if not assigned_reference(call,job.refs):
                    raise tool_protocol.ProtocolError(
                        "unassigned_ref", "专家只能使用委派时显式列出的 refs"
                    )
                self.last_call = {"tool": call["name"], "args": call["args"]}
                if job.max_steps > 1:
                    self.pending_job = job.model_copy(
                        update={"max_steps": job.max_steps - 1}
                    )
            return msg

        if continuing:
            refs = list(continuing.refs)
            if messages[-1].type == "tool":
                obs = json.loads(messages[-1].content)
                if obs.get("ref") in self.workspace.cards and obs["ref"] not in refs:
                    refs.append(obs["ref"])
            if "preparation" in self.current:
                rev = digest([self.workspace.scope, self.current["preparation"]])
                refs = [n for n in refs if self.workspace.artifacts[n].revision == rev]
            # Keep a final request for the supervisor. Returning control cannot nest delegation.
            agents_for_role = continuing.role
            return invoke(
                agents_for_role, continuing.model_copy(update={"refs": refs[-5:]})
            )
        if not agents:
            return invoke("supervisor", None)
        # The parent SQL graph owns the durable checkpoint. Never inherit its
        # sync saver settings or serialize ephemeral callbacks/model clients.
        return Context().run(team_graph().invoke, {"invoke": invoke, "agents": agents})[
            "decision"
        ]

    def plan_tree(self, ctx, request, operations, limit):
        """JSON planning adapter; the holdout never enters either model input."""
        self.job = None
        pending = self.tree_job
        self.tree_job = None
        slots = ExecutionLoop(min(self.limits.exploration_plans, limit)).available(self.requests)
        if slots <= 0:
            return {"steps": [{"op": "finish", "why": "模型调用预算用尽"}]}
        agents = {}
        if self.mode != "legacy" and slots >= 2:
            for op in operations:
                role = OWNER[op]
                if role != "supervisor":
                    agents.setdefault(role, []).append(op)

        def invoke(role, job):
            body = dict(ctx)
            if job:
                index = {
                    n["id"]: n for n in ctx["history"] if n.get("status", "ok") == "ok"
                }
                if any(n not in index for n in job.refs):
                    raise tool_protocol.ProtocolError(
                        "missing_ref", "请只委派成功的历史节点"
                    )
                body.update(
                    assignment=job.model_dump(),
                    allowed_ops=agents[role],
                    history=[index[n] for n in job.refs],
                    rejected=[
                        n
                        for n in ctx["history"][pending[1] :]
                        if n.get("status") == "rejected"
                    ]
                    if pending
                    else [],
                )
                self.emit(
                    "handoff", {"role": role, "refs": job.refs, "remaining": slots - 1}
                )
            elif agents:
                body["available_agents"] = agents
                body["request_slots"] = slots
                if getattr(self, "correction", None):
                    body["correction"] = self.correction
            self.requests += 1
            answer = request(body)
            if not isinstance(answer, dict):
                raise tool_protocol.ProtocolError("bad_plan", "需要 JSON 对象")
            if (
                job
                and pending
                and answer.get("return_control") in ("done", "blocked", "other_role")
            ):
                self.emit(
                    "agent_return", {"role": role, "reason": answer["return_control"]}
                )
                agents.clear()
                return invoke("supervisor", None)
            if job:
                steps = answer.get("steps")
                if (
                    not isinstance(steps, list)
                    or not 1 <= len(steps) <= 3
                    or any(
                        not isinstance(s, dict)
                        or s.get("op") not in agents[role]
                        or any(
                            s.get(k) and s[k] not in job.refs
                            for k in ("parent", "other")
                        )
                        for s in steps
                    )
                ):
                    raise tool_protocol.ProtocolError(
                        "wrong_scope", "专家越权，请调整委派或直接返回步骤"
                    )
                self.job = job
                if job.max_steps > 1:
                    self.tree_job = (
                        job.model_copy(update={"max_steps": job.max_steps - 1}),
                        len(ctx["history"]),
                    )
            return answer

        try:
            if pending and pending[0].role in agents:
                job, start = pending
                refs = [
                    *job.refs,
                    *[
                        n["id"]
                        for n in ctx["history"][start:]
                        if n.get("status", "ok") == "ok"
                    ],
                ]
                return invoke(job.role, job.model_copy(update={"refs": refs[-5:]}))
            answer = Context().run(
                team_graph().invoke, {"invoke": invoke, "agents": agents}
            )["decision"]
            self.correction = None
            return answer
        except tool_protocol.ProtocolError as exc:
            self.correction = str(exc)
            self.emit("tool_repair", {"hint": str(exc)})
            raise

    def execute(self, tool, fn):
        role = OWNER[tool]
        if self.job and role != self.job.role:
            raise ValueError("工具超出委派范围")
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
            raise
        step["status"] = "ok"
        if isinstance(result, dict) and isinstance(result.get("ref"), int):
            step["ref"] = result["ref"]
        self.emit("agent_step", step.copy())
        return result

    def attach(self, outcome):
        if outcome[2] is not None:
            outcome[2]["workspace"] = self.workspace.manifest()
        return outcome
