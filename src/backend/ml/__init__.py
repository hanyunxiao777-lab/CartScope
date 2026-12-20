"""Offline retail feature snapshots. No training or database writes."""

from datetime import date, timedelta
from pathlib import Path
import hashlib
import json
import tempfile
import os
import pandas as pd
from sqlalchemy import select, func
from .. import assets
from ..store import lines, digest
from ..datasets.ingest import SCALE
from ..modeling import repurchase as rp
from .recipes import compute
from .catalog import describe


def read_history(db, v, cutoff):
    meta = db.dataset(v)
    if meta.get("conflicts") or not meta.get("reconciled"):
        raise ValueError("数据存在冲突或未对账")
    if not meta["first"] <= str(cutoff) <= meta["last"]:
        raise ValueError("截止日超出数据范围")
    c = lines.c
    with db.business.connect() as cx:
        data = pd.read_sql(
            select(c.customer, c.invoice, c.day, c.sku, c.kind, c.qty, c.amount)
            .where(c.v == v, c.day <= str(cutoff))
            .order_by(c.sheet, c.pos),
            cx,
        )
    data.day = pd.to_datetime(data.day)
    return meta, data


def outcomes(db, v, cutoff, index):
    end = cutoff + timedelta(days=90)
    if db.dataset(v)["last"] < str(end):
        raise ValueError("未来90天未完整观察")
    c = lines.c
    stmt = (
        select(c.customer, func.sum(c.amount))
        .where(
            c.v == v,
            c.day > str(cutoff),
            c.day <= str(end),
            c.kind == "sale",
            c.customer.is_not(None),
        )
        .group_by(c.customer)
    )
    with db.business.connect() as cx:
        values = dict(cx.execute(stmt).all())
    return pd.DataFrame(
        {
            "repeat": [int(k in values) for k in index],
            "gross_scaled": [int(values.get(k, 0)) for k in index],
        },
        index=index,
    )


def profile(db, v, cutoff):
    meta, data = read_history(db, v, cutoff)
    sales = data[data.kind.eq("sale") & data.customer.notna()]
    recent = sales[sales.day > pd.Timestamp(cutoff) - pd.Timedelta(days=180)]
    ids = recent.customer.unique()
    days = (cutoff - date.fromisoformat(meta["first"])).days + 1
    reasons = []
    if days < 180:
        reasons.append("历史不足180天")
    if not len(ids):
        reasons.append("没有可识别的活跃客户")
    valid = meta["last"] >= str(cutoff + timedelta(days=90))
    labels = outcomes(db, v, cutoff, ids) if valid else None
    try:
        rp.schedule(date.fromisoformat(meta["first"]), cutoff)
        rolling = True
    except ValueError:
        rolling = False
    if valid and len(ids) and not labels.repeat.sum():
        reasons.append("无复购正例，覆盖率不可用")
    if valid and len(ids) and not labels.gross_scaled.sum():
        reasons.append("无正向金额，金额覆盖率不可用")
    return dict(
        version=v,
        cutoff=str(cutoff),
        days=days,
        rows=len(data),
        anonymous_rows=int(data.customer.isna().sum()),
        anonymous_rate=float(data.customer.isna().mean()) if len(data) else None,
        candidates=len(ids),
        budget_sizes={str(b): len(ids) * b // 100 for b in (10, 20, 30)},
        blockers=reasons,
        rolling_history_sufficient=rolling,
        label_mature=valid,
        positives=int(labels.repeat.sum()) if valid else None,
        gross_scaled=int(labels.gross_scaled.sum()) if valid else None,
        scale=SCALE,
        currency=meta.get("currency", "GBP"),
        fields=list(data.columns),
        observed_cancellations=int(data.kind.eq("cancel").sum()),
        recipes=[]
        if days < 180 or not len(ids)
        else ["baseline", "compact", "extended"],
    )


def snapshot(db, v, cutoff, recipe="baseline"):
    meta, data = read_history(db, v, cutoff)
    if (cutoff - date.fromisoformat(meta["first"])).days < 179:
        raise ValueError("历史不足180天")
    hist = data[data.customer.notna()]
    if hist.empty:
        raise ValueError("无候选客户")
    frame, groups = compute(hist, pd.Timestamp(cutoff), recipe)
    if not frame.index.is_unique:
        raise ValueError("客户重复")
    stats = {}
    for group, fields in groups.items():
        for k in fields:
            series = frame[k]
            stats[k] = dict(
                group=group,
                missing=float(series.isna().mean()),
                distinct=int(series.nunique()),
                constant=series.nunique() <= 1,
                spec=describe(k, group),
            )
    last = str(hist.day.max().date())
    manifest = dict(
        version=v,
        cutoff=str(cutoff),
        source_hash=meta["source_hash"],
        recipe=recipe,
        revision=1,
        columns=list(frame.columns),
        column_hash=digest(list(frame.columns)),
        max_source_day=last,
        quality=stats,
        count=len(frame),
        currency=meta.get("currency", "GBP"),
    )
    return frame, manifest


def save(db, v, cutoff, recipe):
    frame, m = snapshot(db, v, cutoff, recipe)
    root = Path(db.cfg.home) / "ml" / "snapshots"
    root.mkdir(parents=True, exist_ok=True)
    content = frame.to_csv(lineterminator="\n").encode()
    m["sha256"] = hashlib.sha256(content).hexdigest()
    key = digest(m)
    dest = root / key
    with tempfile.TemporaryDirectory(dir=root) as staging:
        tmp = Path(staging) / "ready"
        tmp.mkdir()
        (tmp / "features.csv").write_bytes(content)
        (tmp / "manifest.json").write_text(
            json.dumps(m, ensure_ascii=False, allow_nan=False), "utf8"
        )
        try:
            os.rename(tmp, dest)
        except OSError:
            if not dest.is_dir():
                raise
    if (
        digest(json.loads((dest / "manifest.json").read_text("utf8"))) != key
        or hashlib.sha256((dest / "features.csv").read_bytes()).hexdigest()
        != m["sha256"]
    ):
        raise ValueError("快照摘要校验失败")
    for file in dest.iterdir():
        if file.is_file():
            assets.save(db, file)
    return dict(snapshot_id=key, **m)
