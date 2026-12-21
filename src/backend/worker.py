"""Database queue with short claims and fenced writes."""

import json
import logging
import threading
import time

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from . import assets
from .store import pending, members, table_checkpoints, digest, events, runs, uid

TERMINAL = {"succeeded", "failed", "cancelled", "empty", "interrupted"}
log = logging.getLogger("datapilot")


class Stopped(Exception):
    pass


class Conflict(Exception):
    pass


def event(cx, rid, name, info=None):
    seq = cx.scalar(select(func.max(events.c.seq)).where(events.c.rid == rid)) or 0
    cx.execute(
        insert(events).values(
            rid=rid, seq=seq + 1, name=name, info=info or {}, at=time.time()
        )
    )


def create(db, task, payload, *, sid=None, v=None, parent=None, idem=None):
    rid = uid()
    lane = "interactive" if task == "ask" else "batch"
    if task in ("ensemble", "decision"):
        lane = task
    key = digest([task, idem]) if idem else None
    fp = digest([sid, v, parent, payload])
    try:
        with db.engine.begin() as cx:
            cx.execute(
                insert(runs).values(
                    id=rid,
                    sid=sid,
                    v=v,
                    task=task,
                    parent=parent,
                    status="queued",
                    payload=payload,
                    lane=lane,
                    created=time.time(),
                    idem=key,
                    fingerprint=fp,
                )
            )
            event(cx, rid, "queued")
    except IntegrityError:
        if not key:
            raise
        with db.engine.connect() as cx:
            prior = cx.execute(select(runs).where(runs.c.idem == key)).mappings().one()
        if prior["fingerprint"] != fp:
            raise Conflict("同一幂等键不能用于不同输入")
        rid = prior["id"]
    return {"run_id": rid, "turn_id": rid}


def transition(db, rid, state, revision=None, choice=None):
    with db.engine.begin() as cx:
        r = (
            cx.execute(select(runs).where(runs.c.id == rid).with_for_update())
            .mappings()
            .first()
        )
        if not r:
            raise LookupError
        if r["status"] == "publishing":
            raise Conflict("名单正在提交")
        if state == "cancelled" and r["status"] in TERMINAL:
            return dict(status=r["status"])
        body = r["payload"]
        if state == "queued":
            if r["status"] != "needs_input" or r["revision"] != revision:
                raise Conflict("确认已经失效，请刷新")
            if choice not in r["reply"]["options"]:
                raise ValueError("澄清选项无效")
            body.setdefault("answers", {})[r["reply"]["field"]] = choice
        changed = cx.execute(
            update(runs)
            .where(runs.c.id == rid, runs.c.revision == r["revision"])
            .values(
                status=state,
                lease=None,
                payload=body,
                revision=r["revision"] + 1,
                reply=(failure_reply(cx, rid, state) if state == "cancelled" and r["task"] in ("ask", "table_ask") else None),
            )
        )
        if changed.rowcount != 1:
            raise Conflict("运行已变化")
        event(cx, rid, state)
    return dict(run_id=rid, status=state)


def claim(db, lane):
    now = time.time()
    with db.engine.begin() as cx:
        expired = cx.execute(
            select(runs.c.id, runs.c.task).where(runs.c.status == "running", runs.c.expires < now)
        ).all()
        for rid, task in expired:
            changed = cx.execute(
                update(runs)
                .where(
                    runs.c.id == rid, runs.c.expires < now, runs.c.status == "running"
                )
                .values(status="interrupted", lease=None, revision=runs.c.revision + 1,
                        reply=failure_reply(cx, rid, "interrupted") if task in ("ask", "table_ask") else None)
            )
            if changed.rowcount:
                event(cx, rid, "interrupted")
        r = (
            cx.execute(
                select(runs)
                .where(runs.c.status == "queued", runs.c.lane == lane)
                .order_by(runs.c.created, runs.c.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            .mappings()
            .first()
        )
        if not r:
            return None
        token = uid()
        changed = cx.execute(
            update(runs)
            .where(
                runs.c.id == r["id"],
                runs.c.status == "queued",
                runs.c.revision == r["revision"],
            )
            .values(
                status="running",
                lease=token,
                revision=r["revision"] + 1,
                expires=now + 60,
            )
        )
        if not changed.rowcount:
            return None
        event(cx, r["id"], "running")
        return dict(r, lease=token)


class AnalysisProgress:
    """Keep tool receipts only. Never publish tool arguments, rows or exception text."""
    phases = {"requirements": "理解需求", "plan": "规划分析", "replan": "调整方案",
              "tool": "执行工具", "verify": "核验结果", "run_query": "查询数据",
              "validate": "检查查询", "repair": "修正查询", "observe": "整理结果",
              "experiment_started": "运行实验", "recovery_step": "恢复分析"}

    def __init__(self):
        self.phase = "准备分析"
        self.completed = {}
        self.errors = 0
        self.checkpoint = False
        self.objectives = []
        self.gaps = []
        self.last_error = None

    def record(self, step, info):
        self.phase = self.phases.get(step, self.phase)
        if step == "verify" and isinstance(info, dict):
            self.gaps = info.get("gaps", [])
        elif step in ("plan", "replan", "tool"):
            self.gaps = []
        if step == "requirements" and isinstance(info, dict):
            self.objectives = info.get("objectives", [])
        if step in ("table_checkpoint", "checkpoint"):
            self.checkpoint = True
        if step != "agent_step" or not isinstance(info, dict):
            return
        name = info.get("tool")
        if not isinstance(name, str) or not name.isidentifier() or len(name) > 64:
            return
        if info.get("status") == "ok":
            self.last_error = None
            self.completed[name] = self.completed.get(name, 0) + 1
        elif info.get("status") == "error":
            self.last_error = name
            self.errors += 1

    def report(self, status, ex=None):
        reason = "本轮分析未能生成可核验的结果。"
        action = "请检查数据与问题是否匹配，再从对话中重试。"
        category = type(ex).__name__
        if status == "cancelled":
            reason, action = "本轮已按你的要求停止。", "需要继续时，请返回对话重新运行。"
        elif status == "interrupted":
            reason, action = "分析进程中断，未能提交最终结果。", "请确认本地服务已启动，再返回对话恢复或重试。"
        elif type(ex) is ValueError and str(ex) in ("需要本轮模型授权与有效密钥", "未配置本机模型的密钥环境变量"):
            reason, action = "本轮缺少模型授权或有效的连接配置。", "在对话框选择已配置的模型并授权后重新提问。"
        elif category == "TokenLimit":
            reason, action = "本轮已达到模型调用预算。", "请先分析一个目标，再分轮补充其他目标。"
        elif category in ("AuthenticationError", "NotFoundError", "BadRequestError"):
            reason, action = "模型服务未接受请求。", "请核对模型名称、接口地址和授权配置后重试。"
        elif category in ("APIConnectionError", "APITimeoutError", "RateLimitError", "TimeoutError"):
            reason, action = "服务连接异常、超时或请求受限。", "请检查网络和服务可用性，稍后重试。"
        elif self.phase == "核验结果" and self.gaps:
            reason, action = "已有证据未通过最终核验。", "请检查分析范围和目标字段，必要时将多个目标分开提问。"
        elif self.last_error:
            reason, action = "最后一次工具调用未成功，未能完成本轮核验。", "请核对这一步所需的字段、数据类型及执行权限后重试。"
        elif self.checkpoint:
            action = "可在对话中恢复实验，继续使用已保存的进度。"
        return dict(phase=self.phase, completed=self.completed, tool_errors=self.errors,
                    objectives=self.objectives, gaps=self.gaps, last_error=self.last_error,
                    reason=reason, next_step=action, checkpoint=self.checkpoint)


def failure_reply(cx, rid, status, ex=None):
    # Replay committed events so a different worker can also report a lost lease.
    progress = AnalysisProgress()
    for step, info in cx.execute(select(events.c.name, events.c.info)
                                 .where(events.c.rid == rid).order_by(events.c.seq)):
        progress.record(step, info)
    return {"failure_report": progress.report(status, ex)}


def process(db, r):
    rid = r["id"]
    fence = (
        (runs.c.id == rid) & (runs.c.lease == r["lease"]) & (runs.c.status == "running")
    )
    stop = threading.Event()

    def heartbeat():
        while not stop.wait(15):
            with db.engine.begin() as cx:
                if not cx.execute(
                    update(runs).where(fence).values(expires=time.time() + 60)
                ).rowcount:
                    return


    def emit(step, info):
        with db.engine.begin() as cx:
            if not cx.execute(
                update(runs).where(fence).values(expires=time.time() + 60)
            ).rowcount:
                raise Stopped
            if step == "table_checkpoint" and r["task"] == "table_ask":
                body = json.dumps(info, ensure_ascii=False, allow_nan=False)
                cx.execute(delete(table_checkpoints).where(table_checkpoints.c.id == rid))
                cx.execute(insert(table_checkpoints).values(
                    id=rid, sid=r["sid"], body=body, checksum=digest(body)))
                event(cx, rid, "checkpoint", {"count": len(info["steps"]), "trained": bool(info.get("records"))})
            else:
                event(cx, rid, step, info)

    threading.Thread(target=heartbeat, daemon=True).start()
    started = time.monotonic()
    try:
        p = r["payload"]
        if r["task"] in ("ask", "table_ask") and p.get("connection_id"):
            from .connections import scoped
            db = scoped(db, p["connection_id"])
        status, reply, data = "succeeded", {}, None
        if r["task"] == "ask":
            from .agents.agent import analyze

            status, reply, data = analyze(db, r, emit)
        elif r["task"] == "table_ask":
            from .tools.table_tools import investigate

            status, reply, data = investigate(db, r, emit)
        elif r["task"] == "import":
            from .datasets.ingest import ingest

            path = db.cfg.home / "uploads" / p["name_on_disk"]
            assets.restore(db, path)
            v = ingest(db, path, p["name"], emit, p.get("mapping"))
            reply = dict(import_id=v)
        elif r["task"] == "decision":
            from .ml.decisions import execute

            data, private = execute(db, r, emit)
            reply = {"result_id": rid}
        elif r["task"] == "ensemble":
            from .ml.training import train

            data = train(db, r["v"], rid, emit)
            reply = dict(result_id=rid)
        elif r["task"] == "train":
            from .modeling.repurchase import evaluate

            data = evaluate(db, r["v"], rid, emit)
            reply = dict(result_id=rid)
        elif r["task"] == "score":
            from .modeling.repurchase import forecast

            data = forecast(db, db.result(p["experiment_id"]), p["cutoff"], p["model"])
            reply = dict(result_id=rid)
        elif r["task"] == "export":
            from .reports.export import generate

            reply = generate(db, r)
            assets.save(db, db.cfg.home / "exports" / (rid + "." + reply["format"]))
        else:
            raise ValueError("不支持的任务")
        if r["task"] in ("train", "ensemble"):
            for file in (db.cfg.home / "models" / rid).rglob("*"):
                if file.is_file():
                    assets.save(db, file)
        stage = db.business is not db.engine and bool(data and data.get("new_members"))
        with db.engine.begin() as cx:
            if not cx.execute(
                update(runs)
                .where(fence)
                .values(
                    status="publishing" if stage else status, reply=reply, revision=runs.c.revision + 1, lease=None
                )
            ).rowcount:
                raise Stopped
            if data is not None:
                if r["task"] == "decision":
                    from .ml.decisions import persist

                    persist(cx, r, private)
                if stage:
                    cx.execute(insert(pending).values(id=rid, body=json.dumps(data, allow_nan=False), status=status))
                else:
                    db.save_result(cx, r, data)
                if r["task"] == "table_ask":
                    cx.execute(delete(table_checkpoints).where(table_checkpoints.c.id == rid))
            if stage:
                event(cx, rid, "publishing")
            else:
                event(cx, rid, "completed" if status == "succeeded" else status, reply)
        if r["task"] == "ask" and status in ("succeeded", "empty"):
            from .agents.checkpoint import discard

            try:
                discard(db, rid)
            except (OSError, SQLAlchemyError):
                log.warning("checkpoint cleanup pending run=%s", rid)
    except Stopped:
        return
    except Exception as ex:
        category = type(ex).__name__
        log.warning("run=%s error=%s", rid, category)
        message = (
            str(ex)
            if type(ex) is ValueError and r["task"] not in ("train", "score")
            else "操作失败，请检查数据和服务配置"
        )
        if (
            r["task"] in ("ask", "table_ask")
            and (db.cfg.mode == "hosted" or r["payload"].get("allow_hosted"))
            and category
            in (
                "BadRequestError",
                "AuthenticationError",
                "NotFoundError",
                "APIConnectionError",
                "APITimeoutError",
            )
        ):
            message = "模型调用失败，请核对 llm 的模型名、接口地址、密钥环境变量和网络"
        if (
            r["task"] in ("train", "score")
            and type(ex) is ValueError
            and str(ex).startswith(
                (
                    "历史不足",
                    "标准回测",
                    "训练集",
                    "验证集",
                    "无适用",
                    "模型摘要",
                    "未来",
                )
            )
        ):
            message = str(ex)
        with db.engine.begin() as cx:
            changed = cx.execute(
                update(runs)
                .where(fence)
                .values(
                    status="failed",
                    reply=(failure_reply(cx, rid, "failed", ex)
                           if r["task"] in ("ask", "table_ask") else r.get("reply")),
                    error=message[:240],
                    revision=runs.c.revision + 1,
                    lease=None,
                )
            )
            if changed.rowcount:
                event(cx, rid, "failed", {"category": category})
    finally:
        stop.set()
        log.info("run=%s elapsed=%.3f", rid, time.monotonic() - started)


def publish_one(db):
    """Lock one outbox item until the idempotent business write commits."""
    with db.engine.begin() as cx:
        item = cx.execute(select(pending).limit(1).with_for_update(skip_locked=True)).mappings().first()
        if not item:
            return False
        rid = item["id"]
        data = json.loads(item["body"]) if item["body"] else None
        with db.business.begin() as target:
            target.execute(delete(members).where(members.c.cid == rid))
            if data:
                ids = data["new_members"]
                target.execute(insert(members), [dict(cid=rid, customer=x) for x in ids])
                saved = target.scalars(select(members.c.customer).where(members.c.cid == rid)).all()
                if sorted(saved) != sorted(ids):
                    raise ValueError("名单校验失败")
        if data:
            run = cx.execute(select(runs).where(runs.c.id == rid, runs.c.status == "publishing")).mappings().one()
            db.save_result(cx, run, data)
            cx.execute(update(runs).where(runs.c.id == rid).values(status=item["status"]))
            event(cx, rid, "completed", run["reply"])
        cx.execute(delete(pending).where(pending.c.id == rid))
        return True


def work(db, lane, stop):
    while not stop.is_set():
        try:
            if db.business is not db.engine and publish_one(db):
                continue
            r = claim(db, lane)
            if r:
                process(db, r)
                continue
        except Exception as ex:
            log.warning("worker=%s error=%s", lane, type(ex).__name__)
        stop.wait(0.4)


def start(db, lanes=("interactive", "batch")):
    stop = threading.Event()
    threads = []
    if "batch" in lanes and "decision" not in lanes:
        lanes = (*lanes, "decision")
    if "batch" in lanes and "ensemble" not in lanes:
        lanes = (*lanes, "ensemble")
    for lane in lanes:
        count = (
            db.cfg.parallel if lane == "interactive" and db.dialect != "sqlite" else 1
        )
        for _ in range(count):
            thread = threading.Thread(target=work, args=(db, lane, stop), daemon=True)
            thread.start()
            threads.append(thread)
    return stop, threads
