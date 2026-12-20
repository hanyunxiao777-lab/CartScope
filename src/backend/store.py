"""Persistent single-user state. Money in signed 64-bit millionths of the dataset currency."""

from dataclasses import replace

import hashlib
import json
import time
import uuid

from sqlalchemy import (
    inspect,
    JSON,
    LargeBinary,
    BigInteger,
    Float,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    event,
    insert,
    select,
)
from sqlalchemy import Column as C
from sqlalchemy.engine import make_url
from sqlalchemy.dialects.mysql import LONGTEXT, LONGBLOB

meta = MetaData()
key = String(64)
blob = Text().with_variant(LONGTEXT(), "mysql")


def uid():
    return uuid.uuid4().hex


def digest(obj):
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
    ).hexdigest()


def pk():
    return C("id", key, primary_key=True)


cases = Table("da_cases", meta, pk(), C("term", String(100)), C("content", blob),
              C("created", Float(53)), C("indexed", key), C("active", Integer))

knowledge=Table("knowledge_v04",meta,pk(),C("v",key,index=True),C("kind",key),C("term",String(100)),C("content",String(240)),C("created",Float),C("active",Integer))

ml_plans = Table(
    "da_ml_plan", meta, pk(), C("sid",key,index=True), C("body", JSON),
    C("checksum",key), C("approved",Float(53)), C("created",Float(53))
)
ml_private = Table(
    "da_ml_private",meta,pk(),C("sid",key,index=True),
    C("body",blob),C("checksum",key),C("exports",JSON)
)

datasets = Table(
    "da_dataset",
    meta,
    pk(),
    C("name", String(240)),
    C("state", key),
    C("summary", JSON),
    C("created", Float(53)),
)
lines = Table(
    "da_line",
    meta,
    C("v", key, primary_key=True),
    C("sheet", Integer, primary_key=True),
    C("pos", Integer, primary_key=True),
    C("invoice", String(96)),
    C("sku", String(100)),
    C("title", Text),
    C("customer", String(96)),
    C("country", String(128)),
    C("day", String(10)),
    C("stamp", String(32)),
    C("qty", BigInteger),
    C("price", BigInteger),
    C("kind", String(8)),
    C("amount", BigInteger),
)
Index("da_day_country", lines.c.v, lines.c.day, lines.c.country)
Index("da_product", lines.c.v, lines.c.sku, lines.c.day)
Index("da_buyer", lines.c.v, lines.c.customer, lines.c.day)
Index("da_order", lines.c.v, lines.c.invoice)
table_checkpoints = Table(
    "da_table_checkpoints", meta, pk(), C("sid", key, index=True),
    C("body", blob, nullable=False), C("checksum", key, nullable=False),
)
table_library = Table(
    "da_table_library", meta, pk(), C("sid", key, index=True),
    C("rid", key, nullable=False), C("title", String(120), nullable=False),
    C("view", JSON, nullable=False), C("created", Float(53), nullable=False),
)
branches = Table(
    "da_branches", meta, pk(), C("parent", key, index=True, nullable=False),
    C("spec", JSON, nullable=False), C("created", Float(53), nullable=False),
)
table_sessions = Table(
    "da_table_session", meta, pk(),
    C("version", key, nullable=False),
    C("suffix", String(6), nullable=False),
    C("profile", JSON, nullable=False),
    C("created", Float(53), nullable=False),
)
sessions = Table("da_session", meta, pk(), C("v", key), C("created", Float(53)))
runs = Table(
    "da_run",
    meta,
    pk(),
    C("sid", key, index=True),
    C("v", key),
    C("parent", key),
    C("task", key),
    C("lane", key),
    C("status", key),
    C("revision", Integer, default=0),
    C("payload", JSON),
    C("reply", JSON),
    C("error", Text),
    C("created", Float(53)),
    C("lease", key),
    C("expires", Float(53)),
    C("idem", key, unique=True),
    C("fingerprint", key),
)
events = Table(
    "da_event",
    meta,
    C("rid", key, primary_key=True),
    C("seq", Integer, primary_key=True),
    C("name", key),
    C("info", JSON),
    C("at", Float(53)),
)
results = Table(
    "da_result",
    meta,
    pk(),
    C("rid", key, index=True),
    C("sid", key, index=True),
    C("v", key),
    C("body", blob),
    C("checksum", key),
)
reports = Table(
    "da_report",
    meta,
    pk(),
    C("v", key, index=True),
    C("sid", key, index=True),
    C("title", String(120)),
    C("view", JSON),
    C("created", Float(53)),
)
members = Table(
    "da_member",
    meta,
    C("cid", key, primary_key=True),
    C("customer", String(96), primary_key=True),
)


def chunks(name):
    return Table(name, meta, C("path", String(420), primary_key=True),
                 C("part", Integer, primary_key=True), C("sha256", key),
                 C("content", LargeBinary().with_variant(LONGBLOB(), "mysql")))


sources = chunks("da_source_files")
artifacts = chunks("da_artifacts")
control_stamp = Table("da_control_version", meta, pk(), C("state", key))
business_stamp = Table("da_business_version", meta, pk(), C("state", key))
business_tables = (datasets, lines, members, sources, business_stamp)
pending = Table("da_publication", meta, pk(), C("body", blob), C("status", key))


class Store:
    def __init__(self, cfg):
        self.cfg = cfg
        if cfg.business_url and (
            make_url(cfg.url).get_backend_name() != "postgresql"
            or make_url(cfg.business_url).get_backend_name() != "mysql"
        ):
            raise ValueError("外部模式需要 PostgreSQL 和 MySQL 配对连接")
        self.engine = create_engine(cfg.url, pool_pre_ping=True, hide_parameters=True)
        self.dialect = self.engine.dialect.name
        if self.dialect == "sqlite":

            @event.listens_for(self.engine, "connect")
            def configure(conn, _):
                conn.execute("PRAGMA busy_timeout=30000")
                conn.execute("PRAGMA journal_mode=WAL")

        self.business = self.engine
        if cfg.business_url:
            self.business = create_engine(cfg.business_url, pool_pre_ping=True, hide_parameters=True)
            existing = [set(inspect(e).get_table_names()) for e in (self.engine, self.business)]
            known = set(meta.tables)
            for names, stamp in zip(existing, (control_stamp, business_stamp)):
                if names & known and stamp.name not in names:
                    raise ValueError("发现旧单库或错误库，请使用空白专用库迁移")
            if bool(existing[0] & known) != bool(existing[1] & known):
                raise ValueError("外部库未配对，禁止自动补建")
            meta.create_all(self.business, tables=list(business_tables))
            meta.create_all(self.engine, tables=[t for t in meta.tables.values() if t not in business_tables])
        else:
            meta.create_all(self.engine)
        self._check_workspace()
        if cfg.business_url:
            cache = cfg.home / "external" / self.workspace
            cache.mkdir(parents=True, exist_ok=True)
            self.cfg = replace(cfg, home=cache)

    def stamps(self):
        yield self.engine, control_stamp
        yield self.business, business_stamp

    def _check_workspace(self):
        versions = []
        for engine, table in self.stamps():
            with engine.connect() as cx:
                versions.append(cx.execute(select(table)).one_or_none())
        if versions == [None, None]:
            workspace = uid()
            for engine, table in self.stamps():
                with engine.begin() as cx:
                    cx.execute(insert(table).values(id=workspace, state="ready-v1"))
            self.workspace = workspace
            return
        if not versions[0] or versions[0] != versions[1] or versions[0].state != "ready-v1":
            raise ValueError("工作区或版本不匹配，或迁移尚未完成")
        self.workspace = uuid.UUID(hex=versions[0].id).hex

    def close(self):
        if self.business is not self.engine:
            self.business.dispose()
        self.engine.dispose()

    def route(self, table):
        return self.business if table in business_tables else self.engine

    def get(self, tab, ident):
        with self.route(tab).connect() as con:
            row = con.execute(select(tab).where(tab.c.id == ident)).mappings().first()
        if not row:
            raise LookupError("记录已删除或不存在")
        return dict(row)

    def dataset(self, v):
        row = self.get(datasets, v)
        if row["state"] != "published":
            raise ValueError("请先确认并发布数据版本")
        return row["summary"]

    def result(self, ident, sid=None, *, table=False):
        row = self.get(results, ident)
        if bool(row["sid"] and row["sid"].startswith("tab_")) != table:
            raise LookupError("请使用对应类型的结果接口")
        if sid is not None and row["sid"] != sid:
            raise LookupError("不允许跨会话引用")
        data = json.loads(row["body"])
        if row["checksum"] != digest(data):
            raise ValueError("结果校验失败，请重新计算")
        return data

    def save_result(self, con, run, data):
        con.execute(
            insert(results).values(
                id=run["id"],
                rid=run["id"],
                sid=run["sid"],
                v=run["v"],
                body=json.dumps(data, ensure_ascii=False, allow_nan=False),
                checksum=digest(data),
            )
        )
        if self.business is self.engine and data.get("new_members"):
            con.execute(
                insert(members),
                [dict(cid=run["id"], customer=x) for x in data["new_members"]],
            )

    def readonly(self, statement, args, limit=5000):
        deadline = time.monotonic() + min(10, self.cfg.tool_timeout)
        with self.business.connect() as con:
            sqlite = self.business.dialect.name == "sqlite"
            if sqlite:
                conn = con.connection.driver_connection
                conn.execute("PRAGMA query_only=ON")
                conn.set_progress_handler(
                    lambda: int(time.monotonic() > deadline), 5000
                )
            elif self.business.dialect.name == "postgresql":
                con.exec_driver_sql("SET TRANSACTION READ ONLY")
                con.exec_driver_sql("SET LOCAL statement_timeout = '10s'")
            elif self.business.dialect.name == "mysql":
                con.exec_driver_sql("SET TRANSACTION READ ONLY")
            try:
                rows = con.execute(statement, args).mappings().fetchmany(limit + 1)
                if len(rows) > limit:
                    raise ValueError("超过结果上限，请缩小范围")
                return [dict(row) for row in rows]
            finally:
                if sqlite:
                    conn.set_progress_handler(None, 0)
                    conn.execute("PRAGMA query_only=OFF")
