"""Stream immutable work files to the owning database. Disk is a rebuildable cache."""
import hashlib
import os
import tempfile
from contextlib import nullcontext
from pathlib import Path

from sqlalchemy import delete, insert, select

from .store import sources, artifacts


def locate(db, path):
    key = path.resolve().relative_to(db.cfg.home.resolve()).as_posix()
    business = key.startswith(("uploads/", "ml/snapshots/", "uci/")) or (
        key.startswith("models/") and path.name.startswith(("features-", "labels-"))
    )
    table = sources if business else artifacts
    return table, key


def save(db, path, cx=None):
    table, key = locate(db, path)
    engine = db.route(table)
    context = nullcontext(cx) if cx is not None and cx.engine is engine else engine.begin()
    with context as con, path.open("rb") as f:
        con.execute(delete(table).where(table.c.path == key))
        h = hashlib.sha256()
        part = 0
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
            con.execute(insert(table).values(path=key, part=part, content=chunk))
            part += 1
        con.execute(insert(table).values(path=key, part=-1, sha256=h.hexdigest(), content=b""))


def restore(db, path):
    if path.is_file():
        return path
    table, key = locate(db, path)
    with db.route(table).connect() as con:
        expected = con.scalar(select(table.c.sha256).where(table.c.path == key, table.c.part == -1))
        if not expected:
            return path
        path.parent.mkdir(parents=True, exist_ok=True)
        h = hashlib.sha256()
        with tempfile.NamedTemporaryFile(delete=False, dir=path.parent) as f:
            tmp = Path(f.name)
        try:
            with tmp.open("wb") as out:
                query = select(table.c.content).where(table.c.path == key, table.c.part >= 0).order_by(table.c.part)
                for chunk in con.execution_options(stream_results=True).scalars(query):
                    h.update(chunk)
                    out.write(chunk)
            if h.hexdigest() != expected:
                raise ValueError("持久化文件校验失败")
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    return path


def remove(db, path):
    table, key = locate(db, path)
    with db.route(table).begin() as con:
        con.execute(delete(table).where(table.c.path == key))
    path.unlink(missing_ok=True)

