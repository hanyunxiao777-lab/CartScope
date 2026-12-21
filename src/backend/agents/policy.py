"""Run limits and local counters shared by all execution paths."""
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, ConfigDict, Field


def token_ledger(limits):
    return dict(limit=limits.turn_tokens, spent=0, per_call=limits.output_tokens,
                reserve=min(limits.turn_tokens // 5, limits.output_tokens * 3))


class Limits(BaseModel):
    """Per-turn limits. Zero Python quota means sharing the tool pool."""
    model_config = ConfigDict(extra="forbid", frozen=True)
    turn_tokens: int = Field(0, ge=0)
    output_tokens: int = Field(4096, ge=128)
    sql_steps: int = Field(8, ge=1, le=128)
    sql_rewrites: int = Field(3, ge=0, le=32)
    exploration_plans: int = Field(10, ge=2, le=128)
    plans: int = Field(26, ge=1, le=256)
    tools: int = Field(48, ge=1, le=512)
    corrections: int = Field(6, ge=0, le=32)
    report: int = Field(3, ge=1, le=10)
    python_calls: int = Field(0, ge=0, le=512)
    experiment_repairs: int = Field(2, ge=0, le=10)
    invalid_experiments: int = Field(2, ge=1, le=32)
    consecutive_failure_limit: int = Field(3, ge=1)
    handoff_failure_limit: int = Field(3, ge=1)
    no_progress_limit: int = Field(5, ge=1)
    replan_limit: int = Field(2, ge=0)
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


