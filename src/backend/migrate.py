"""Offline copy into an empty installation. Never merge or overwrite a target."""
import argparse
import hashlib
import os
from configparser import ConfigParser
from dataclasses import replace
from pathlib import Path

from sqlalchemy import select, update

from . import assets
from .config import ROOT, Settings, database_url
from .store import (Store, business_stamp, control_stamp, digest,
                    meta, pending, runs, table_sessions)


def stream(store, table, destination=None):
    """Bound memory and compare unordered rows across different collations."""
    count = total = 0
    size = 500 if table.name == "da_line" else 1
    with store.route(table).connect() as cx:
        cursor = cx.execution_options(yield_per=size).execute(select(table))
        for batch in cursor.mappings().partitions(size):
            for row in batch:
                values = {k: hashlib.sha256(v).hexdigest() if isinstance(v, bytes) else v
                          for k, v in row.items()}
                total = (total + int(digest(values), 16)) % (1 << 256)
                count += 1
            if destination is not None:
                destination.execute(table.insert(), [dict(row) for row in batch])
    return count, total


def archive_local(db):
    """Explicit backfill for pre-upgrade workspaces while the service is offline."""
    if db.dialect != "sqlite":
        raise ValueError("仅允许从本地 SQLite 工作区补录旧文件")
    with db.engine.connect() as cx:
        for sid, suffix, version in cx.execute(select(
                table_sessions.c.id, table_sessions.c.suffix, table_sessions.c.version)):
            path = assets.restore(db, db.cfg.home / "uploads" / (sid + suffix))
            with path.open("rb") as file:
                if hashlib.file_digest(file, "sha256").hexdigest() != version:
                    raise ValueError("旧表格内容已变化，请先恢复原文件")
    for folder in ("uploads", "models", "exports", "ml/snapshots", "uci", "checkpoints"):
        for path in (db.cfg.home / folder).rglob("*"):
            if path.is_file() and not path.is_symlink() and path.suffix.lower() in {
                ".csv", ".tsv", ".xlsx", ".xls", ".json", ".joblib", ".html", ".sqlite", ".parquet"
            }:
                table, key = assets.locate(db, path)
                with db.route(table).connect() as cx:
                    if cx.scalar(select(table.c.sha256).where(table.c.path == key, table.c.part == -1)):
                        continue
                assets.save(db, path)


def copy_workspace(source, target):
    tables = [t for t in meta.tables.values() if t not in (control_stamp, business_stamp)]
    with source.engine.connect() as cx:
        if cx.scalar(select(pending.c.id).limit(1)) or cx.scalar(
            select(runs.c.id).where(runs.c.status.in_(["queued", "running", "publishing"])).limit(1)
        ):
            raise ValueError("请先排空队列和待发布名单")
    for table in tables:
        with target.route(table).connect() as cx:
            if cx.execute(select(*table.primary_key.columns).limit(1)).first():
                raise ValueError("目标库必须为空，拒绝覆盖")
    for state in ("copying", "ready-v1"):
        for engine, stamp in target.stamps():
            with engine.begin() as cx:
                cx.execute(update(stamp).values(state=state))
        if state == "copying":
            for table in tables:
                with target.route(table).begin() as out:
                    expected = stream(source, table, out)
                if stream(target, table) != expected:
                    raise ValueError(f"{table.name} 行数或内容校验失败")
                print(table.name, expected[0], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["archive", "to-external", "to-sqlite"])
    parser.add_argument("--config", type=Path, default=ROOT / "config.ini")
    parser.add_argument("--filename", default="restored.db")
    args = parser.parse_args()
    if os.getenv("DATAPILOT_DATABASE_URL") or os.getenv("DATAPILOT_DB"):
        parser.error("迁移前请清除旧数据库覆盖变量")
    cfg = Settings.load(args.config)
    config = ConfigParser(interpolation=None, inline_comment_prefixes=("#", ";"))
    config.read(args.config, encoding="utf-8-sig")
    external = args.action == "to-external"
    if bool(cfg.business_url) != (args.action == "to-sqlite"):
        parser.error("当前配置必须指向源库")
    if not cfg.business_url and not Path(cfg.url.database).is_file():
        parser.error("本地源库不存在，拒绝创建空源库")
    source = Store(cfg)
    try:
        if args.action == "archive":
            archive_local(source)
            return
        if external:
            archive_local(source)
        config["database"]["external_enabled"] = str(external)
        if not external:
            config["database"]["filename"] = args.filename
            if (cfg.home / args.filename).exists():
                parser.error("恢复时必须指定全新的 SQLite 文件")
        def url(role):
            return database_url(config, config["app"], cfg.home, role)
        target = Store(replace(cfg, url=url("control"), business_url=url("business") if external else None))
        try:
            copy_workspace(source, target)
        finally:
            target.close()
    finally:
        source.close()


if __name__ == "__main__":
    main()
