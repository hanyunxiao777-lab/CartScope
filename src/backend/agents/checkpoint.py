"""LangGraph snapshots contain serializable observations only, never clients or secrets."""

import json
from contextlib import contextmanager

from langchain_core.messages import messages_from_dict, messages_to_dict
from langgraph.checkpoint.sqlite import SqliteSaver

from .. import assets
from ..store import digest


def path_for(db, rid):
    return db.cfg.home / "checkpoints" / (digest(rid) + ".sqlite")


def discard(db, rid):
    assets.remove(db, path_for(db, rid))


def signature(work):
    run = work.run
    return digest(
        [
            run["sid"],
            run["v"],
            run.get("parent"),
            run["payload"]["question"],
            work.db.cfg.model,
        ]
    )


def freeze(work, messages, i):
    state = {
        k: getattr(work, k)
        for k in ("usage", "results", "evidence", "trace", "pending", "repairs")
    }
    state.update(
        i=i,
        history=messages_to_dict(messages[2:]),
        origin=work.run["id"],
        scope=signature(work),
        cache=[[k, v] for k, v in work.cache.items()],
    )
    return json.dumps(state, allow_nan=False, ensure_ascii=False)


def restore(work, messages, blob):
    if not blob:
        return 0
    state = json.loads(blob)
    if signature(work) != state["scope"]:
        raise ValueError("断点与会话、版本、模型或问题不一致")
    for k in ("usage", "evidence", "trace", "pending", "repairs"):
        setattr(work, k, state[k])
    work.cache = {tuple(k): v for k, v in state["cache"]}
    work.results = {int(k): v for k, v in state["results"].items()}
    for result in work.results.values():
        for key in ("saved_id", "cohort_id"):
            if result["plan"].get(key) == state["origin"]:
                result["plan"][key] = work.run["id"]
    messages.extend(messages_from_dict(state["history"]))
    work.usage["resumed_at"] = state["i"]
    work.emit("restored", dict(step=state["i"]))
    return state["i"]


@contextmanager
def session(graph, work, messages):
    run = work.run
    db = work.db
    rid = run["id"]

    def config(ident):
        return {"configurable": {"thread_id": ident}}

    path = assets.restore(db, path_for(db, rid))
    path.parent.mkdir(exist_ok=True)
    old = rid if path.exists() else run["payload"].get("retry_of", rid)
    origin = assets.restore(db, path_for(db, old))
    blob = None
    if origin.exists():
        with SqliteSaver.from_conn_string(str(origin)) as saver:
            prev = graph.compile(checkpointer=saver).get_state(config(old))
            blob = prev.values.get("bundle")
    start = restore(work, messages, blob)
    try:
        with SqliteSaver.from_conn_string(str(path)) as saver:
            yield (
                graph.compile(checkpointer=saver),
                config(rid),
                dict(round=start, done=False, bundle=blob),
            )

    finally:
        if path.exists():
            assets.save(db, path)
