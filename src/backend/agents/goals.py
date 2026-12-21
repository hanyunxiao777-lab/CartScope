"""Run-local objectives. Evidence IDs are never valid across revisions."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from .protocols import ProtocolRecord


class Goal(ProtocolRecord):
    id: int
    objective: str
    dependencies: tuple[int, ...] = ()


class Evidence(ProtocolRecord):
    ref: int
    kind: str
    revision: str
    checksum: str


class Verdict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    goal: int = Field(ge=1)
    status: Literal["supported", "partial", "missing"]
    refs: list[int] = Field(max_length=8)
    basis: str = Field(min_length=1, max_length=160)


class ReviewGoals(BaseModel):
    """逐个核验目标。只引用本次提供的 ref，缺证据用 missing 和空列表。"""
    decisions: list[Verdict] = Field(min_length=1, max_length=8)


class GoalManager:
    def __init__(self, objectives, dependencies=()):
        parents = {i: [] for i in range(1, len(objectives)+1)}
        for before, after in dependencies:
            if not 1 <= before < after <= len(objectives):
                raise ValueError("目标依赖必须按先后顺序引用已有目标")
            if before not in parents[after]:
                parents[after].append(before)
        self.goals = [Goal(id=i, objective=text, dependencies=tuple(parents[i]))
                      for i, text in enumerate(objectives, 1)]
        self.decisions = {}
        self.history = []
        self.revision = None

    def bind(self, revision):
        if revision != self.revision:
            self.decisions.clear()
            self.revision = revision

    def accept(self, review, evidence, source):
        entries = {d.goal: d for d in review.decisions}
        if len(entries) != len(review.decisions) or set(entries) != {g.id for g in self.goals}:
            raise ValueError("目标缺失或重复")
        for d in entries.values():
            if bool(d.refs) != (d.status != "missing") or not d.basis.strip():
                raise ValueError("结论与证据不匹配")
            if any(n not in evidence or evidence[n].revision != self.revision for n in d.refs):
                raise ValueError("证据版本不符")
        self.decisions = entries
        self.history.append(dict(revision=self.revision, source=source,
                                 decisions=review.model_dump()["decisions"]))

    def snapshot(self):
        done = set()
        rows = []
        for g in self.goals:
            d = self.decisions.get(g.id)
            state = d.status if d else "pending"
            if not done.issuperset(g.dependencies):
                state = "blocked"
            if state == "supported":
                done.add(g.id)
            rows.append(dict(id=g.id, objective=g.objective, dependencies=g.dependencies,
                             state=state, refs=d.refs if d else [], basis=d.basis if d else ""))
        return rows
