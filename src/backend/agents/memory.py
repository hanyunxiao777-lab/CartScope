"""Explicit, version-local knowledge. No implicit ingestion of chat transcripts."""

import math
import re
import time
from collections import Counter
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import insert, select, update

from ..agents.planning import METRICS
from ..store import knowledge as t
from ..store import uid


class Entry(BaseModel):
    kind: Literal["定义", "案例", "纠错", "模板"]
    term: str = Field(min_length=2, max_length=60)
    content: str = Field(min_length=2, max_length=180)
    confirmed: Literal[True]


def entries(db, v):
    with db.engine.connect() as cx:
        return [
            dict(r)
            for r in cx.execute(
                select(t)
                .where(t.c.v == v, t.c.active == 1)
                .order_by(t.c.created.desc())
            ).mappings()
        ]


def register(app, db, prefix):
    @app.get(prefix + "/library/{v}")
    def library(v: str):
        db.dataset(v)
        return entries(db, v)

    @app.post(prefix + "/library/{v}")
    def save(v: str, e: Entry):
        db.dataset(v)
        if re.search(
            r"@|sk-|客户号|客户编号|客户ID|\d{5,}", e.term + e.content, re.IGNORECASE
        ):
            raise ValueError("请使用脱敏的术语、方法或问题")
        if not e.term.strip() or not e.content.strip():
            raise ValueError("请输入完整内容")
        if e.kind == "定义" and (
            e.content not in METRICS.values() or e.term in METRICS.values()
        ):
            raise ValueError("只能把新简称映射到标准指标")
        with db.engine.begin() as cx:
            cx.execute(
                update(t)
                .where(t.c.v == v, t.c.term == e.term, t.c.kind == e.kind)
                .values(active=0)
            )
            cx.execute(
                insert(t).values(
                    id=uid(),
                    v=v,
                    kind=e.kind,
                    term=e.term,
                    content=e.content,
                    created=time.time(),
                    active=1,
                )
            )
        return entries(db, v)

    @app.delete(prefix + "/library/{v}/{ref}")
    def revoke(v: str, ref: str):
        with db.engine.begin() as cx:
            cx.execute(update(t).where(t.c.v == v, t.c.id == ref).values(active=0))
        return entries(db, v)


def tokens(s):
    s = re.sub(r"\W", "", s.lower())
    return Counter(s[i : i + 2] for i in range(len(s) - 1))


def rank(q, entries, method="hybrid"):
    if method == "none":
        return []
    items = [r for r in entries if r["kind"] in ("案例", "纠错")]
    if not items:
        return []
    vec = [tokens(r["term"]) for r in items]
    query = tokens(q)
    df = Counter(k for v in vec for k in v)
    avg = sum(map(lambda x: sum(x.values()), vec)) / len(items) or 1

    def weight(k):
        return math.log(1 + (len(items) - df[k] + 0.5) / (df[k] + 0.5))

    def norm(v):
        return math.sqrt(sum((weight(k) * x) ** 2 for k, x in v.items())) or 1

    bm = []
    cos = []
    for v in vec:
        bm.append(
            sum(
                weight(k)
                * v[k]
                * 2.2
                / (v[k] + 1.2 * (0.25 + 0.75 * sum(v.values()) / avg))
                for k in query
            )
        )
        cos.append(
            sum(x * v[k] * weight(k) ** 2 for k, x in query.items())
            / norm(v)
            / norm(query)
        )
    # Preserve word order in bigrams, but allow reordered Chinese phrases.
    chars = set(re.findall(r"[一-鿿]", q))
    coverage = []
    for item in items:
        key = set(re.findall(r"[一-鿿]", item["term"]))
        common = len(chars & key)
        coverage.append(common / len(key) if common >= 2 else 0)
    peak = max(bm) or 1
    scores = {
        "bm25": bm,
        "tfidf": cos,
        "hybrid": [x / peak + y + z for x, y, z in zip(bm, cos, coverage)],
    }[method]
    return [
        items[i]
        for i in sorted(range(len(items)), key=lambda i: -scores[i])
        if scores[i] > 0
        and (
            cos[i] >= 0.2
            or items[i]["term"] in q
            or (method == "hybrid" and coverage[i] >= 0.5)
        )
    ][:3]


def resolve(db, v, q):
    items = entries(db, v)
    defs = {
        e["term"]: e["content"] for e in items if e["kind"] == "定义" and e["term"] in q
    }
    pattern = sorted(set(defs) | set(METRICS.values()), key=len, reverse=True)
    return re.sub(
        "|".join(map(re.escape, pattern)), lambda m: defs.get(m[0], m[0]), q
    ), rank(q, items)
