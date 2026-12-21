"""Versioned internal messages. The runtime supplies identities and permissions."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ProtocolRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    version: Literal[1] = 1


class Assignment(BaseModel):
    """The supervisor selects a role and describes the requested evidence."""
    model_config = ConfigDict(extra="forbid", strict=True)
    role: str = Field(min_length=1)
    goal: str = Field(min_length=1, max_length=1024)
    acceptance: str = Field(min_length=1, max_length=512)
    artifact_fields: list[str] = Field(default_factory=list, max_length=8,
        description="仅当要求可结构化验证时填写成果摘要必须含有的字段；否则留空，专家主动交还")


class AgentSpec(ProtocolRecord):
    id: str
    purpose: str
    tools: tuple[str, ...]


class Task(ProtocolRecord):
    run_id: str
    id: str
    parent_id: str | None = None
    assignment: Assignment
    revision: str
    goal_ids: tuple[int, ...] = ()


TaskState = Literal["assigned", "running", "partial", "reviewing", "completed", "blocked",
                    "failed", "cancelled", "superseded"]


class TaskEvent(ProtocolRecord):
    task_id: str
    state: TaskState
    refs: tuple[int, ...] = ()
    summary: str = ""


class ToolCall(ProtocolRecord):
    id: str
    task_id: str | None
    role: str
    name: str
    arguments: dict
    revision: str


class ToolResult(ProtocolRecord):
    call_id: str
    status: Literal["ok", "error", "rejected"]
    refs: tuple[int, ...] = ()
    error_code: str | None = None
    duration_ms: int = 0


class TaskLedger:
    """The run owns state transitions. Model summaries are claims awaiting review."""
    transitions = {
        "assigned": {"running", "cancelled"},
        "partial": {"completed", "superseded"},
        "running": {"partial", "reviewing", "blocked", "failed", "cancelled", "superseded"},
        "reviewing": {"completed", "running", "blocked", "failed", "superseded"},
    }

    def __init__(self, run_id):
        self.run_id = run_id
        self.tasks = {}
        self.events = {}

    def assign(self, assignment, revision, goal_ids=()):
        task = Task(run_id=self.run_id, id=f"T{len(self.tasks)+1}", assignment=assignment,
                    revision=revision, goal_ids=goal_ids)
        self.tasks[task.id] = task
        self.events[task.id] = [TaskEvent(task_id=task.id, state="assigned")]
        return task

    def transition(self, task_id, state, **fields):
        events = self.events[task_id]
        if state not in self.transitions.get(events[-1].state, set()):
            raise ValueError("非法任务状态变更")
        event = TaskEvent(task_id=task_id, state=state, **fields)
        events.append(event)
        return event

    def manifest(self):
        return [dict(task=task.model_dump(mode="json"),
                     events=[event.model_dump(mode="json") for event in self.events[task.id]])
                for task in self.tasks.values()]


class Artifact(ProtocolRecord):
    ref: int
    producer: str
    task_id: str | None = None
    goal_ids: tuple[int, ...] = ()
    kind: str
    revision: str
    parents: tuple[int, ...]
    checksum: str


