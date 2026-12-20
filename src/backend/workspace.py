"""Read models for the local workbench. Only published versions are cached."""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from functools import lru_cache
from threading import Lock
from typing import Literal

from fastapi import APIRouter
from sqlalchemy import case, func, select

from .analysis.analytics import fmt
from .datasets.ingest import SCALE
from .agents.planning import COUNTRIES, month_start
from .store import lines, runs, sessions

MARKETS = {v: k for k, v in COUNTRIES.items()}


def history(db):
    # One narrow query even if a session has hundreds of turns.
    ranked = (
        select(
            runs.c.sid,
            runs.c.created.label("updated"),
            runs.c.payload["question"].as_string().label("title"),
            func.count().over(partition_by=runs.c.sid).label("turn_count"),
            func.row_number()
            .over(partition_by=runs.c.sid, order_by=(runs.c.created.desc(), runs.c.id))
            .label("position"),
        )
        .where(runs.c.task == "ask")
        .subquery()
    )
    updated = func.coalesce(ranked.c.updated, sessions.c.created)
    stmt = (
        select(
            sessions,
            ranked.c.title,
            updated.label("updated"),
            func.coalesce(ranked.c.turn_count, 0).label("turn_count"),
        )
        .outerjoin(ranked, (ranked.c.sid == sessions.c.id) & (ranked.c.position == 1))
        .order_by(updated.desc(), sessions.c.id)
    )
    with db.engine.connect() as cx:
        return [dict(row) for row in cx.execute(stmt).mappings()]


def monthly_totals(db, version):
    c = lines.c
    month = func.substr(c.day, 1, 7)
    stmt = (
        select(
            month.label("month"),
            c.country,
            func.sum(case((c.kind == "sale", c.amount), else_=0)).label("gross"),
            func.sum(case((c.kind == "cancel", c.amount), else_=0)).label("cancel"),
            func.sum(case((c.kind == "sale", c.qty), else_=0)).label("units"),
        )
        .where(c.v == version)
        .group_by(month, c.country)
    )
    with db.business.connect() as cx:
        return cx.execute(stmt).all()


def values(gross, cancel, units):
    return dict(
        net_sales=fmt(Decimal(gross - cancel) / SCALE),
        gross_sales=fmt(Decimal(gross) / SCALE),
        cancel_amount=fmt(Decimal(cancel) / SCALE),
        units=int(units),
    )


def overview(rows, summary, months):
    first, last = (date.fromisoformat(summary[k]) for k in ("first", "last"))
    start = max(first, month_start(last, 1 - months)) if months else first
    buckets = defaultdict(lambda: [0, 0, 0])
    markets = defaultdict(int)
    for month, country, gross, cancel, units in rows:
        if month < start.isoformat()[:7]:
            continue
        bucket = buckets[month]
        bucket[0] += gross
        bucket[1] += cancel
        bucket[2] += units
        markets[country] += gross - cancel
    totals = values(*(sum(row[i] for row in buckets.values()) for i in range(3)))
    series = []
    cursor = month_start(start)
    while cursor <= last:
        nxt = month_start(cursor, 1)
        key = cursor.isoformat()[:7]
        end = nxt - timedelta(days=1)
        series.append(
            dict(
                month=key,
                start=max(start, cursor),
                end=min(last, end),
                partial=cursor < start or end > last,
                observed=key in buckets,
                **values(*buckets.get(key, (0, 0, 0))),
            )
        )
        cursor = nxt
    ranked = sorted(markets.items(), key=lambda item: (-item[1], item[0] or ""))
    return dict(
        start=start,
        end=last,
        totals=totals,
        series=series,
        market_count=len(ranked),
        markets=[
            dict(
                country=k,
                label=MARKETS.get(k, k or "未知市场"),
                net_sales=fmt(Decimal(v) / SCALE),
                can_filter=k in MARKETS,
            )
            for k, v in ranked[:6]
        ],
    )


def router(db):
    api = APIRouter()
    # A version is content-addressed. Keep the aggregate local to this app/DB.
    lock = Lock()

    @lru_cache(maxsize=6)
    def grouped(version):
        return monthly_totals(db, version)

    @api.get("/imports/{version}/overview")
    def dashboard(version: str, months: Literal["0", "6", "12"] = "0"):
        summary = db.dataset(version)
        with lock:
            rows = grouped(version)
        return overview(rows, summary, int(months))

    @api.get("/sessions")
    def list_sessions():
        return history(db)

    return api
