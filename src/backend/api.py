import asyncio
import json
import os
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from fastapi import FastAPI, Form, Header, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, insert, select, text

from . import assets
from . import BRAND, PRODUCT, worker, workspace
from .reports import reporting
from .analysis.explore import Exploration
from .config import FRONTEND, Settings, api_key
from .reports.export import public_rows
from .datasets.ingest import preview_headers, publish
from .analysis.insights import CompareModels, Research
from .agents.planning import METRICS
from .store import (
    Store,
    datasets,
    events,
    members,
    reports,
    results,
    runs,
    sessions,
    uid,
)


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Version(Body):
    version_id: str


class EnsemblePlan(Version):
    confirmed: Literal[True]


class Ask(Body):
    connection_id: str = Field("", pattern=r"^(?:[0-9a-f]{32})?$")
    frame_version: int | None = Field(None,ge=0)
    static_lookup: bool = False
    auxiliary: list[str] = Field(default_factory=list,max_length=4)
    allow_code: bool = False
    orchestration: Literal["auto"] = "auto"
    explore: Exploration | None = None
    analysis: Research | CompareModels | None = None
    session_id: str
    parent_turn_id: str | None = None
    question: str = Field(min_length=1, max_length=1500)
    allow_hosted: bool = False
    local_9b: bool = False
    parent_record: int | None = Field(None, ge=1)


class Choice(Body):
    revision: int
    choice: str


class Confirm(Body):
    source_hash: str


class Score(Body):
    experiment_id: str
    model: Literal["L0", "L1", "X0", "X1", "G0", "G1"]
    cutoff: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")


class Export(Body):
    result_id: str
    format: Literal["xlsx", "csv", "html"]
    confirmed: bool = False
    model: str | None = None
    window: str | None = None
    budget: Literal[10, 20, 30] = 20


def create_app(cfg=None, embedded=True):
    db = Store(cfg or Settings.load())
    cfg = db.cfg
    uploads = cfg.home / "uploads"
    uploads.mkdir(exist_ok=True)
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(32)

    @asynccontextmanager
    async def lifespan(app):
        if embedded:
            stop, threads = worker.start(db)
        yield
        if embedded:
            stop.set()
            for t in threads:
                t.join(timeout=2)
        db.close()

    app = FastAPI(
        title=PRODUCT,
        version="0.3",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
    )
    app.state.db = db
    prefix = "/api/v1"
    from urllib.parse import urlsplit
    from . import connections
    connections.register(app, db, prefix, embedded)
    from .ml.decisions import router as decision_router

    app.include_router(decision_router(db), prefix=prefix)
    app.include_router(workspace.router(db), prefix=prefix)
    from .agents import memory, table_agent
    from .datasets import tables, blend

    app.include_router(blend.router, prefix=prefix)

    app.include_router(table_agent.router, prefix=prefix)

    app.include_router(tables.router, prefix=prefix)
    from .datasets.table_sessions import router as session_router

    app.include_router(session_router(db), prefix=prefix)
    from .datasets.branches import router as branch_router
    app.include_router(branch_router(db), prefix=prefix)

    memory.register(app, db, prefix)
    from .agents import case_rag
    case_rag.register(app, db, prefix)
    app.include_router(reporting.router(db), prefix=prefix)

    @app.middleware("http")
    async def protect(request, call_next):
        host = request.headers.get("host", "")
        if host.split(":")[0] not in ("127.0.0.1", "localhost", "testserver"):
            return JSONResponse({"message": "仅允许本机访问"}, 403)
        origin = request.headers.get("origin")
        if (origin and urlparse(origin).netloc != host) or request.headers.get(
            "sec-fetch-site"
        ) == "cross-site":
            return JSONResponse({"message": "来源不匹配"}, 403)
        if request.url.path.startswith("/api/"):
            if request.cookies.get("da_session") != token:
                return JSONResponse({"message": "请重新打开本机工作台"}, 401)
            if (
                request.method not in ("GET", "HEAD")
                and request.headers.get("x-csrf-token") != csrf
            ):
                return JSONResponse({"message": "请刷新会话"}, 403)
        response = await call_next(request)
        response.headers.update(
            {
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
            }
        )
        return response

    @app.exception_handler(ValueError)
    async def invalid(_, exc):
        return JSONResponse(
            dict(code="INVALID_SCOPE", message=str(exc), retryable=False), 422
        )

    @app.exception_handler(LookupError)
    async def gone(_, exc):
        return JSONResponse(
            dict(code="RESULT_GONE", message="记录不存在或已失效", retryable=False), 410
        )

    @app.exception_handler(worker.Conflict)
    async def conflict(_, exc):
        return JSONResponse(
            dict(code="STALE_REVISION", message=str(exc), retryable=True), 409
        )

    @app.get("/")
    def page():
        res = FileResponse(FRONTEND / "index.html")
        res.set_cookie("da_session", token, httponly=True, samesite="strict")
        return res

    @app.get("/assets/{file}")
    def static(file: str):
        assets = {
            "ml.js": FRONTEND / "src/ml.js",
            "ml.css": FRONTEND / "styles/ml.css",
            "ml.json": FRONTEND / "public/ml.json",
            "app.js": FRONTEND / "src/app.js",
            "branches.js": FRONTEND / "src/branches.js",
            "chat.js": FRONTEND / "src/chat.js",
            "chat.css": FRONTEND / "styles/chat.css",
            "tables.js": FRONTEND / "src/tables.js",
            "discovery.js": FRONTEND / "src/discovery.js",
            "adaptive.js": FRONTEND / "src/adaptive.js",
            "decision.js": FRONTEND / "src/decision.js",
            "report.js": FRONTEND / "src/report.js",
            "report.css": FRONTEND / "styles/report.css",
            "workspace.js": FRONTEND / "src/workspace.js",
            "style.css": FRONTEND / "styles/style.css",
            "vue.js": FRONTEND / "node_modules/vue/dist/vue.global.prod.js",
        }
        if file not in assets:
            raise HTTPException(404)
        return FileResponse(assets[file])

    @app.get("/health/live")
    def live():
        return {"status": "ok"}

    @app.get("/health/ready")
    def ready():
        with db.engine.connect() as cx:
            cx.execute(text("SELECT 1"))
        if db.business is not db.engine:
            with db.business.connect() as cx:
                cx.execute(text("SELECT 1"))
        return dict(
            storage=os.access(cfg.home, os.W_OK),
            database=db.dialect, business_database=db.business.dialect.name,
            model=cfg.mode,
            available=cfg.mode == "demo" or bool(api_key(cfg)),
        )

    @app.get(prefix + "/bootstrap")
    def bootstrap():
        return dict(
            csrf=csrf,
            mode=cfg.mode,
            model=cfg.model,
            local_model=cfg.local_model,
            custom_connections=embedded,
            connections=[dict(id=i, model=p.model, host=urlsplit(p.endpoint).netloc)
                         for i,p in list(db.connections.items())],
            metrics=METRICS,
            configured=bool(api_key(cfg)),
            engine=db.dialect,
            history_limit=cfg.history,
        )

    @app.post(prefix + "/imports/preview")
    def preview_upload(file: UploadFile):
        import tempfile

        suffix = Path(file.filename or "").suffix.lower()
        if suffix not in (".csv", ".xlsx"):
            raise ValueError("请选择 UTF-8 CSV 或 XLSX 文件")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / ("preview" + suffix)
            with path.open("wb") as dest:
                while buf := file.file.read(1024 * 1024):
                    if dest.tell() + len(buf) > 100 * 1024**2:
                        raise ValueError("文件超过 100 MiB")
                    dest.write(buf)
            try:
                return preview_headers(path)
            except UnicodeDecodeError:
                raise ValueError("请将 CSV 另存为 UTF-8 编码")
            except ValueError:
                raise
            except Exception as exc:
                raise ValueError("无法读取表头，请检查文件格式和首行") from exc

    @app.post(prefix + "/imports", status_code=202)
    def upload(file: UploadFile, mapping: str = Form("{}")):
        suffix = Path(file.filename or "").suffix.lower()
        if suffix not in (".xlsx", ".csv"):
            raise ValueError("仅支持 XLSX 或 CSV")
        fields = json.loads(mapping)
        if not isinstance(fields, dict) or not all(
            isinstance(x, str) for x in fields.values()
        ):
            raise ValueError("映射必须是字符串字典")
        path = uploads / (uid() + suffix)
        try:
            with path.open("xb") as dest:
                while buf := file.file.read(1024 * 1024):
                    if dest.tell() + len(buf) > 100 * 1024**2:
                        raise ValueError("工作簿超过 100 MiB")
                    dest.write(buf)
            assets.save(db, path)
            return worker.create(
                db,
                "import",
                dict(
                    name=Path(file.filename).name,
                    name_on_disk=path.name,
                    mapping=fields,
                ),
            )
        except Exception:
            assets.remove(db, path)
            raise

    @app.get(prefix + "/imports")
    def versions():
        with db.business.connect() as cx:
            return [
                dict(id=row.id, name=row.name, state=row.state,
                     currency=row.currency or "原币")
                for row in cx.execute(
                    select(datasets.c.id, datasets.c.name, datasets.c.state, datasets.c.summary["currency"].as_string().label("currency"))
                    .where(datasets.c.state != "loading")
                    .order_by(datasets.c.created.desc())
                ).mappings()
            ]

    @app.get(prefix + "/imports/{v}")
    def inspect(v: str):
        return db.get(datasets, v)

    @app.post(prefix + "/imports/{v}/publish", status_code=201)
    def confirm(v: str, body: Confirm):
        return dict(version_id=publish(db, v, body.source_hash))

    @app.post(prefix + "/sessions", status_code=201)
    def new_session(body: Version):
        db.dataset(body.version_id)
        sid = uid()
        with db.engine.begin() as cx:
            cx.execute(
                insert(sessions).values(id=sid, v=body.version_id, created=time.time())
            )
        return dict(session_id=sid)

    @app.get(prefix + "/sessions/{sid}/turns")
    def turns(sid: str):
        return reporting.thread(db, sid)

    @app.delete(prefix + "/sessions/{sid}")
    def remove(sid: str, confirm: bool = False):
        db.get(sessions, sid)
        with db.engine.begin() as cx:
            tasks = cx.execute(select(runs).where(runs.c.sid == sid)).mappings().all()
            ids = [r["id"] for r in tasks]
            if not confirm:
                saved = cx.scalars(
                    select(reports.c.id).where(reports.c.sid == sid)
                ).all()
                return dict(affected=ids, reports=len(saved))
            if any(r["status"] not in worker.TERMINAL for r in tasks):
                raise worker.Conflict("请先停止正在运行或等待确认的任务")
            for table, col in [
                (members, members.c.cid),
                (events, events.c.rid),
                (results, results.c.rid),
                (runs, runs.c.id),
            ]:
                if table is members and db.business is not db.engine:
                    from .store import pending
                    for rid in ids:
                        cx.execute(pending.insert().values(id=rid, status="delete"))
                else:
                    cx.execute(delete(table).where(col.in_(ids)))
            from .store import ml_plans, ml_private

            for table in (ml_plans, ml_private):
                cx.execute(delete(table).where(table.c.sid == sid))
            cx.execute(delete(reports).where(reports.c.sid == sid))
            cx.execute(delete(sessions).where(sessions.c.id == sid))
        from .agents.checkpoint import discard

        for r in tasks:
            discard(db, r["id"])
            if r["task"] == "export":
                assets.remove(db, cfg.home / "exports" / (r["id"] + "." + r["payload"]["format"]))
        return dict(deleted=sid)

    @app.post(prefix + "/runs", status_code=202)
    def ask(body: Ask, idempotency_key: str | None = Header(None)):
        if body.connection_id and (body.local_9b or not body.allow_hosted or body.analysis is not None):
            raise ValueError("请单独选择模型并授权本轮分析")
        selected_db = connections.scoped(db, body.connection_id)
        if body.session_id.startswith("tab_"):
            from .datasets.table_sessions import submit

            return submit(selected_db, body, idempotency_key)
        if body.local_9b:
            raise ValueError("本机模型 选项仅用于表格会话")
        v = db.get(sessions, body.session_id)["v"]
        if not body.question.strip():
            raise ValueError("问题不能为空")
        if body.parent_turn_id:
            db.result(body.parent_turn_id, body.session_id)
        if body.analysis is not None and (body.allow_hosted or cfg.mode == "hosted"):
            raise ValueError("请用本地规则模式运行指定工具")
        if cfg.mode == "hosted" and not body.allow_hosted:
            raise ValueError("本轮尚未授权调用模型")
        if (cfg.mode == "hosted" or body.allow_hosted) and not api_key(selected_db.cfg):
            raise HTTPException(503, "未设置 " + cfg.key_env)
        return worker.create(
            db,
            "ask",
            body.model_dump(mode="json"),
            sid=body.session_id,
            v=v,
            parent=body.parent_turn_id,
            idem=idempotency_key,
        )

    @app.get(prefix + "/runs/{rid}")
    def run(rid: str):
        r = db.get(runs, rid)
        return dict(
            run_id=rid,
            turn_id=rid,
            status=r["status"],
            revision=r["revision"],
            error=r["error"],
            task=r["task"],
            trace_id=rid,
            **(r["reply"] or {}),
        )

    @app.post(prefix + "/runs/{rid}/cancel")
    def cancel(rid: str):
        return worker.transition(db, rid, "cancelled")

    @app.post(prefix + "/runs/{rid}/resume", status_code=202)
    def resume(rid: str, body: Choice):
        return worker.transition(db, rid, "queued", body.revision, body.choice)

    @app.post(prefix + "/runs/{rid}/retry", status_code=202)
    def retry(rid: str):
        r = db.get(runs, rid)
        if r["task"] == "decision":
            raise worker.Conflict("请重新规划并确认预算")
        if r["status"] not in ("cancelled", "failed", "interrupted"):
            raise worker.Conflict("仅允许重试未完成任务")
        return worker.create(
            db,
            r["task"],
            dict(r["payload"], retry_of=rid),
            idem=("table-recovery-" + rid) if r["task"] == "table_ask" else None,
            sid=r["sid"],
            v=r["v"],
            parent=r["parent"],
        )

    @app.get(prefix + "/runs/{rid}/events")
    async def stream(rid: str, last_event_id: int = Header(0)):
        db.get(runs, rid)

        async def feed():
            cursor = last_event_id
            tick = time.monotonic()
            while True:
                with db.engine.connect() as cx:
                    rows = cx.execute(
                        select(events)
                        .where(events.c.rid == rid, events.c.seq > cursor)
                        .order_by(events.c.seq)
                    ).all()
                    state = cx.scalar(select(runs.c.status).where(runs.c.id == rid))
                for row in rows:
                    cursor = row.seq
                    payload = json.dumps(
                        dict(run_id=rid, **row.info), ensure_ascii=False
                    )
                    yield f"id: {cursor}\nevent: {row.name}\ndata: {payload}\n\n"
                if not state or state in worker.TERMINAL or state == "needs_input":
                    yield "event: settled\ndata: {}\n\n"
                    return
                if time.monotonic() - tick > 15:
                    yield ": keep-alive\n\n"
                    tick = time.monotonic()
                await asyncio.sleep(0.35)

        return StreamingResponse(
            feed(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
        )

    @app.get(prefix + "/results/{rid}/rows")
    def rows(
        rid: str, cursor: int = Query(0, ge=0), limit: int = Query(50, le=500, ge=1)
    ):
        data = db.result(rid)
        view = public_rows(data)
        diag = dict(data["diagnosis"])
        diag.pop("selected", None)
        return dict(
            rows=view[cursor : cursor + limit],
            total=len(view),
            result_id=rid,
            verified=data["verified"],
            audit=data.get("audit"),
            state_delta=data.get("state_delta"),
            diagnosis=diag,
            claim=data["claim"],
            member_count=len(data["new_members"]),
            plan=data["plan"],
            usage=data["usage"],
            trace=data.get("trace", []),
            supporting=data.get("supporting", []),
        )

    @app.get(prefix + "/claims/{rid}")
    def evidence(rid: str, row: int = Query(0, ge=0)):
        from .analysis.facts import cell_facts

        data = db.result(rid)
        records = []
        for ev in data["evidence"]:
            params = {
                k: ("***" if k.startswith("id") or k == "customer" else val)
                for k, val in ev["params"].items()
            }
            records.append(
                dict(
                    sql=ev["sql"],
                    params=params,
                    count=ev.get("rows"),
                    attempts=ev.get("attempts", []),
                    reconciliation=ev.get("reconciliation", {}),
                )
            )
        return dict(
            version=data["version_id"],
            queries=records,
            facts=cell_facts(data, row),
            source=data["source"],
            formulas={
                "net_sales": "销售总额 − 取消金额",
                "aov": "正向金额 ÷ 有效订单数",
                "change": "本期 − 基期",
                "pct": "变化 ÷ 正基期 × 100",
            },
            member_hash=data["member_hash"],
        )

    @app.get(prefix + "/results/{rid}/members")
    def result_members(
        rid: str,
        origin: str | None = None,
        offset: int = Query(0, ge=0),
        reveal: bool = False,
    ):
        data = db.result(rid)
        if origin:
            from datetime import date

            from .agents.planning import month_start

            if data["plan"]["operation"] != "retention":
                raise ValueError("仅留存结果可按月份读取")
            cells = [
                r
                for r in data["rows"]
                if r["entity"] == origin and r["offset"] == offset
            ]
            if not cells or cells[0]["count"] is None:
                raise ValueError("该月没有完整观察记录")
            month = str(month_start(date.fromisoformat(origin + "-01"), offset))[:7]
            ids = data["evidence"][data["source"]]["raw"][origin].get(month, [])
        else:
            ref = data["plan"].get("saved_id")
            if not ref:
                raise ValueError("没有保存的客户名单")
            ids = db.result(ref, db.get(runs, rid)["sid"])["new_members"]
        return dict(count=len(ids), customers=ids if reveal else [])

    @app.get(prefix + "/results/{rid}/customers/{customer}")
    def profile(rid: str, customer: str):
        r = db.result(rid)
        p = r["plan"]
        if customer not in result_members(rid, None, 0, True)["customers"]:
            raise LookupError
        sql = """SELECT invoice,day,kind,sku,qty,amount FROM da_line
               WHERE v=:v AND customer=:c AND day<=:day ORDER BY day DESC,invoice,sku"""
        rows = db.readonly(
            text(sql), {"v": r["version_id"], "c": customer, "day": p["end"]}
        )
        from collections import Counter
        from datetime import date

        days = sorted(
            {date.fromisoformat(a["day"]) for a in rows if a["kind"] == "sale"}
        )
        intervals = [(b - a).days for a, b in zip(days, days[1:])]
        return dict(
            through=p["end"],
            active_months=sorted({str(d)[:7] for d in days}),
            avg_interval_days=sum(intervals) / len(intervals) if intervals else None,
            favorite_skus=Counter(
                a["sku"] for a in rows if a["kind"] == "sale"
            ).most_common(5),
            cancellations=len({a["invoice"] for a in rows if a["kind"] == "cancel"}),
            transactions=rows,
            amount_unit="0.000001 " + db.dataset(r["version_id"])["currency"],
        )

    @app.post(prefix + "/experiments", status_code=202)
    def train(
        body: Version, idempotency_key: str | None = Header(None, max_length=128)
    ):
        db.dataset(body.version_id)
        return worker.create(db, "train", {}, v=body.version_id, idem=idempotency_key)

    @app.get(prefix + "/experiments")
    def latest_experiment(version_id: str):
        with db.engine.connect() as cx:
            rid = cx.scalar(
                select(runs.c.id)
                .where(
                    runs.c.v == version_id,
                    runs.c.status == "succeeded",
                    runs.c.task == "train",
                )
                .order_by(runs.c.created.desc())
                .limit(1)
            )
        return {"id": rid}

    @app.get(prefix + "/experiments/{rid}/diagnostics")
    def model_diagnostics(rid: str, version_id: str, window: str):
        from .ml.diagnostics import diagnostics

        return diagnostics(db, rid, version_id, window)

    @app.post(prefix + "/ml/ensemble", status_code=202)
    def enqueue_ensemble(
        body: EnsemblePlan, idempotency_key: str = Header(min_length=1, max_length=128)
    ):
        from .ml.training import calendar

        calendar(db.dataset(body.version_id))
        return worker.create(
            db, "ensemble", {"confirmed": True}, v=body.version_id, idem=idempotency_key
        )

    @app.get(prefix + "/ml/ensemble")
    def list_ensembles(version_id: str):
        db.dataset(version_id)
        with db.engine.connect() as cx:
            rows = [
                dict(row)
                for row in cx.execute(
                    select(runs.c.id, runs.c.status, runs.c.created, runs.c.error)
                    .where(runs.c.v == version_id, runs.c.task == "ensemble")
                    .order_by(runs.c.created.desc())
                ).mappings()
            ]
            for row in rows:
                if row["status"] in ("queued", "running"):
                    event = (
                        cx.execute(
                            select(events.c.name, events.c.info)
                            .where(events.c.rid == row["id"])
                            .order_by(events.c.seq.desc())
                            .limit(1)
                        )
                        .mappings()
                        .first()
                    )
                    row["progress"] = dict(event) if event else None
        return rows

    @app.get(prefix + "/ml/ensemble/{rid}")
    def read_ensemble(rid: str, version_id: str):
        db.dataset(version_id)
        record = db.get(runs, rid)
        if (
            record["v"] != version_id
            or record["task"] != "ensemble"
            or record["status"] != "succeeded"
        ):
            raise ValueError("该版本没有可用的集成回测")
        return db.result(rid)

    @app.get(prefix + "/ml/latest")
    def latest_training(version_id: str):
        db.dataset(version_id)
        with db.engine.connect() as cx:
            row = (
                cx.execute(
                    select(runs.c.id, runs.c.status)
                    .where(runs.c.v == version_id, runs.c.task == "train")
                    .order_by(runs.c.created.desc())
                    .limit(1)
                )
                .mappings()
                .first()
            )
        return dict(row) if row else {}

    @app.get(prefix + "/experiments/{rid}")
    def report(rid: str):
        data = db.result(rid)
        return dict(
            preferred=data["preferred"],
            summary=data["summary"],
            validation=data["validation"],
            contrasts=data["contrasts"],
            windows={
                k: {
                    name: {a: b for a, b in r.items() if a != "order"}
                    for name, r in w["models"].items()
                }
                for k, w in data["windows"].items()
            },
        )

    @app.post(prefix + "/scores", status_code=202)
    def score(body: Score):
        r = db.get(runs, body.experiment_id)
        if r["task"] != "train" or r["status"] != "succeeded":
            raise ValueError("请先完成回测")
        return worker.create(db, "score", body.model_dump(), v=r["v"])

    @app.get(prefix + "/scores/{rid}/budget")
    def lookup(
        rid: str,
        b: int = 20,
        model: str = "X1",
        window: str = "2011-09-01",
        compare: str | None = None,
        reveal: bool = False,
    ):
        from .modeling.repurchase import budget

        info = budget(db.result(rid), b, model, window, compare)
        if not reveal:
            info["selected"] = [
                dict(rank=r["rank"], score=r["score"]) for r in info["selected"]
            ]
            for k in ["only_first", "only_second"]:
                if k in info:
                    info[k] = len(info[k])
        return info

    @app.post(prefix + "/exports", status_code=202)
    def export(body: Export):
        r = db.get(runs, body.result_id)
        if r["status"] != "succeeded" or r["task"] not in ["ask", "train", "score"]:
            raise ValueError("没有可下载的结果")
        if (r["task"] != "ask" and body.format != "xlsx") or (
            body.format == "xlsx" and not body.confirmed
        ):
            raise ValueError("请选择名单格式并确认范围")
        return worker.create(db, "export", body.model_dump(), sid=r["sid"], v=r["v"])

    @app.get(prefix + "/files/{rid}")
    def download(rid: str):
        r = db.get(runs, rid)
        if r["task"] != "export" or r["status"] != "succeeded":
            raise LookupError
        suffix = r["reply"]["format"]
        path = cfg.home / "exports" / (rid + "." + suffix)
        assets.restore(db, path)
        if not path.is_file():
            raise LookupError
        return FileResponse(path, filename=f"{BRAND}-{rid[:8]}.{suffix}")

    return app
