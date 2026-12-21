"""Version-pinned table sessions, independent of the published sales schema."""

import hashlib
import json
import time
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, Field

from fastapi import APIRouter, Form, HTTPException, UploadFile
from sqlalchemy import delete, insert, select

from .. import assets
from ..datasets import tables
from .. import worker
from ..config import api_key
from ..store import events, results, runs, table_sessions, uid, table_library, table_checkpoints


def path(db, session):
    return db.cfg.home / "uploads" / (session["id"] + session["suffix"])


def load(db, sid, version):
    session = db.get(table_sessions, sid)
    source = assets.restore(db, path(db, session))
    if session["version"] != version or not source.is_file():
        raise ValueError("表格版本失效，请重新上传")
    with source.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != version:
            raise ValueError("文件内容已变化，不能沿用原会话")
    return tables.frame(source), session["profile"]


def submit(db, body, idem):
    session = db.get(table_sessions, body.session_id)
    if not body.question.strip() or body.analysis is not None:
        raise ValueError("请提交通用表格分析问题")
    replay=bool(body.explore and body.explore.workflow)
    if not replay and not body.allow_hosted:
        raise ValueError("自然语言选工具需要本轮授权，离线可使用自适应分析")
    if not replay and not body.local_9b and not api_key(db.cfg):
        raise HTTPException(503, "尚未配置模型密钥")
    if body.parent_record and not body.parent_turn_id:
        raise ValueError("需要指定追问来源")
    if body.parent_turn_id:
        prior = db.result(body.parent_turn_id, body.session_id, table=True)
        if body.parent_record and body.parent_record > len(prior["records"]):
            raise ValueError("追问来源不存在")
        if prior.get("version") != session["version"]:
            raise ValueError("不能跨版本追问")
    payload=body.model_dump(mode="json")
    if body.frame_version and (not body.parent_turn_id or body.explore):
        raise ValueError("复用中间版本需指定普通分析的父轮")
    if body.parent_turn_id and not body.explore:
        chosen=prior["records"][(body.parent_record or prior["main"])-1]
        selected=body.frame_version if body.frame_version is not None else chosen.get("preparation",{}).get("frame")
        if selected:
            if str(selected) not in prior.get("frames",{}):
                raise ValueError("父轮未包含所选中间版本")
            old=db.get(runs,body.parent_turn_id)["payload"]
            previous=old.get("auxiliary",[])
            if body.auxiliary and body.auxiliary!=previous:
                raise ValueError("复用时不可替换辅表，请选择原表重新分析")
            payload.update(auxiliary=previous,aux_versions=old.get("aux_versions",[]),frame_version=selected)
    if body.auxiliary and not payload.get("frame_version"):
        if body.explore or len(set([body.session_id,*body.auxiliary]))!=1+len(body.auxiliary):
            raise ValueError("普通分析辅表不可重复或混用深度探索")
        payload["aux_versions"]=[db.get(table_sessions,s)["version"] for s in body.auxiliary]
    return worker.create(
        db,
        "table_ask",
        payload,
        sid=session["id"],
        v=session["version"],
        parent=body.parent_turn_id,
        idem=idem,
    )


class Bookmark(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    record: int = Field(ge=0)
    focus: int = Field(0, ge=0)
    control: int = Field(0, ge=0)
    chart: int = Field(ge=0, le=1000)
    style: Literal["bar", "table", "line", "dot","scatter","heatmap","histogram"]


def router(db):
    api = APIRouter(prefix="/tables/sessions")

    @api.post("", status_code=201)
    def upload(file: UploadFile, roles: str = Form(""), expected: str = Form("")):
        suffix = Path(file.filename or "").suffix.lower()
        if suffix not in (".csv", ".xlsx"):
            raise ValueError("请选择 CSV 或 XLSX")
        item = {"id": "tab_" + uid(), "suffix": suffix, "created": time.time()}
        dest = path(db, item)
        checksum = hashlib.sha256()
        try:
            with dest.open("xb") as out:
                while chunk := file.file.read(1024**2):
                    if out.tell() + len(chunk) > 100 * 1024**2:
                        raise ValueError("文件超过 100 MiB")
                    checksum.update(chunk)
                    out.write(chunk)
            version = checksum.hexdigest()
            if expected and version != expected:
                raise ValueError("上传内容与预览不一致")
            df = tables.frame(dest)
            if len(df) > 100000:
                raise ValueError("Agent 分析最多支持 10 万行")
            info = tables.profile(df, version)
            if roles:
                from ..analysis.discovery import Options

                selected = Options(roles=json.loads(roles)).roles
                if len(selected) != len(info["fields"]):
                    raise ValueError("角色数量与表头不一致")
                for field, role in zip(info["fields"], selected, strict=True):
                    if field["role"] in ("标识", "空列") and role not in (
                        field["role"],
                        "忽略",
                    ):
                        raise ValueError("标识和空列不能改为分析字段")
                    field["role"] = role
            item.update(version=version, profile=info)
            with db.engine.begin() as cx:
                assets.save(db, dest, cx)
                cx.execute(insert(table_sessions).values(**item))
        except Exception:
            dest.unlink(missing_ok=True)
            raise
        return {"session_id": item["id"], "version_id": version, "profile": info}

    @api.get("/library")
    def library():
        with db.engine.connect() as cx:
            return [dict(row) for row in cx.execute(
                select(table_library).order_by(table_library.c.created.desc())
            ).mappings()]

    @api.delete("/library/{bid}")
    def unpin(bid: str):
        with db.engine.begin() as cx:
            cx.execute(delete(table_library).where(table_library.c.id == bid))
        return {"deleted": bid}

    @api.post("/{sid}/results/{rid}/save")
    def pin(sid: str, rid: str, view: Bookmark):
        data = result(sid, rid)
        if not view.title.strip() or view.record >= len(data["records"]):
            raise ValueError("请检查报告名称和所选记录")
        item = dict(id=uid(), sid=sid, rid=rid, title=view.title.strip(),
                    view=view.model_dump(exclude={"title"}), created=time.time())
        with db.engine.begin() as cx:
            if not cx.scalar(select(table_sessions.c.id).where(
                    table_sessions.c.id == sid).with_for_update()):
                raise LookupError
            cx.execute(insert(table_library).values(**item))
        return item

    @api.get("/{sid}")
    def history(sid: str):
        session = db.get(table_sessions, sid)
        with db.engine.connect() as cx:
            checkpoints = set(cx.scalars(select(table_checkpoints.c.id).where(table_checkpoints.c.sid == sid)))
            rows = cx.execute(
                select(runs.c.id, runs.c.parent, runs.c.status, runs.c.payload, runs.c.reply)
                .where(runs.c.sid == sid)
                .order_by(runs.c.created)
            ).mappings()
            turns = [
                {
                    "id": r["id"],
                    "parent": r["parent"],
                    "status": r["status"],
                    "checkpoint": r["id"] in checkpoints,
                    "failure_report": (r["reply"] or {}).get("failure_report"),
                    "retry_of": r["payload"].get("retry_of"),
                    "connection_id": r["payload"].get("connection_id", ""),
                    "local_9b": r["payload"].get("local_9b", False),
                    "question": r["payload"]["question"],
                }
                for r in rows
            ]
        return {
            "session_id": sid,
            "version_id": session["version"],
            "profile": session["profile"],
            "turns": turns,
        }

    @api.get("/{sid}/results/{rid}")
    def result(sid: str, rid: str):
        session = db.get(table_sessions, sid)
        data = db.result(rid, sid, table=True)
        if data.get("version") != session["version"]:
            raise LookupError
        return data

    @api.delete("/{sid}")
    def remove(sid: str):
        from ..store import branches
        session = db.get(table_sessions, sid)
        with db.engine.begin() as cx:
            cx.execute(delete(branches).where(branches.c.id == sid))
            tasks = cx.execute(
                select(runs.c.id, runs.c.status).where(runs.c.sid == sid)
            ).all()
            if any(t.status not in worker.TERMINAL for t in tasks):
                raise worker.Conflict("请先结束当前分析")
            cx.execute(delete(events).where(events.c.rid.in_([t.id for t in tasks])))
            for table in (table_checkpoints, table_library, results, runs):
                cx.execute(delete(table).where(table.c.sid == sid))
            cx.execute(delete(table_sessions).where(table_sessions.c.id == sid))
        assets.remove(db, path(db, session))
        return {"deleted": sid}

    return api
