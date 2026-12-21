"""One goal ledger per analysis. Only the active dataset revision supplies proof."""
from ..store import digest
from .tool_protocol import ProtocolError


class AnalysisBoard:
    def __init__(self, goals, workspace, ledger):
        self.goals = goals
        self.workspace = workspace
        self.ledger = ledger
        self.outputs = {}
        self.revisions = {}
        self.facts = {}

    def remember(self, preparation, operation, fact):
        self.facts.setdefault(self.bind(preparation), {})[operation] = fact

    def snapshot(self, preparation):
        version = self.bind(preparation)
        return dict(version=version[:12], facts=self.facts.get(version, {}),
                    available_refs=self.workspace.current_refs(preparation))

    def revision(self, preparation):
        return digest([self.workspace.scope, preparation])

    def bind(self, preparation):
        revision = self.revision(preparation)
        self.goals.bind(revision)
        self.revisions[revision] = dict(preparation)
        return revision

    def assign(self, ids, preparation):
        self.bind(preparation)
        count = len(self.goals.goals)
        selected = tuple(dict.fromkeys(ids or ([1] if count == 1 else [])))
        if (count and not selected) or any(i < 1 or i > count for i in selected):
            raise ProtocolError("goal_scope", "用 goal_ids 引用本轮目标编号，相关目标可以合并委派")
        return selected

    def submit(self, task, refs, preparation, status):
        version = self.bind(preparation)
        valid = set(self.workspace.current_refs(preparation))
        if not valid.issuperset(refs):
            raise ValueError("交付成果不属于当前版本")
        self.outputs[task.id] = dict(revision=version, goals=task.goal_ids,
                                     refs=list(refs), status=status)

    def deliveries(self, preparation):
        """Materialized outputs for scheduling, including unfinished assignments."""
        version = self.bind(preparation)
        return [dict(task=task, goals=row["goals"], refs=row["refs"], status=row["status"])
                for task, row in self.outputs.items() if row["revision"] == version and row["refs"]][-6:]

    def progress(self, preparation):
        revision = self.bind(preparation)
        rows = self.goals.snapshot()
        delivered = set()
        proposed = {g["id"]: [] for g in rows}
        for result in self.outputs.values():
            if result["revision"] == revision and result["status"] in ("done", "partial"):
                if result["status"] == "done" and result["refs"]:
                    delivered.update(result["goals"])
                for goal in result["goals"]:
                    proposed[goal].extend(result["refs"])
        for g in rows:
            refs = list(dict.fromkeys(proposed[g["id"]]))
            g["candidate_refs"] = refs
            g["waiting_for"] = [i for i in g["dependencies"]
                                if i not in delivered and rows[i-1]["state"] != "supported"]
        return rows

    def ready(self, ids, preparation):
        rows = self.progress(preparation)
        return all(set(rows[i-1]["waiting_for"]).issubset(ids) for i in ids)

    def reconcile(self, preparation):
        revision = self.bind(preparation)
        states = self.goals.snapshot()
        for task_id, row in self.outputs.items():
            if row["revision"] != revision or self.ledger.events[task_id][-1].state not in ("reviewing", "partial"):
                continue
            targets = [states[i-1] for i in row["goals"]]
            if targets and all(g["state"] == "supported" for g in targets):
                refs = sorted({ref for g in targets for ref in g["refs"]} & set(row["refs"]))
                if refs:
                    self.ledger.transition(task_id, "completed", refs=tuple(refs))

    def manifest(self):
        return dict(revisions=self.revisions, submissions=self.outputs, facts=self.facts)
