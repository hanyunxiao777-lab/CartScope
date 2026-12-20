"""Local analysis tools. Only aggregated outputs enter observations."""

from collections import Counter, defaultdict
from datetime import date, timedelta
from itertools import combinations
from statistics import median
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import case, func, select

from ..datasets.ingest import SCALE
from ..store import lines, runs


class Research(BaseModel):
    """对指定日期和市场执行分析。trend 趋势和同星期异常，segments 按订单数分群，basket 商品配对，paired 对相邻等长期间的客户净额做配对重采样。"""

    model_config = ConfigDict(extra="forbid")
    method: Literal["trend", "segments", "basket", "paired"]
    start: date
    end: date
    country: str | None = None
    minimum: int = Field(default=3, ge=2, le=10000)


class CompareModels(BaseModel):
    """比较全店历史复购回测，L1 逻辑回归、X1 XGBoost、G1 LightGBM。预算变更只需给 budget。不得用于子集或未来预测。"""

    model_config = ConfigDict(extra="forbid")
    window: date | None = None
    model: Literal["X1", "G1", "L1"] | None = None
    compare: Literal["X1", "G1", "L1"] | None = None
    budget: Literal[10, 20, 30] | None = None


def experiment(db, v, rid=None):
    if not rid:
        with db.engine.connect() as cx:
            rid = cx.scalar(
                select(runs.c.id)
                .where(
                    runs.c.task == "train", runs.c.v == v, runs.c.status == "succeeded"
                )
                .order_by(runs.c.created.desc())
                .limit(1)
            )
    if not rid:
        raise ValueError("请先在复购策略完成回测")
    data = db.result(rid)
    if data["version_id"] != v or not data.get("windows"):
        raise ValueError("回测版本无效")
    return data


def compare_rows(data, window, model, compare, budget):
    if window not in data["windows"] or model == compare:
        raise ValueError("请选择有效窗口及两个不同模型")
    rec = data["windows"][window]
    labels = rec["labels"]
    k = len(labels) * budget // 100
    if not k:
        raise ValueError("样本不足")

    def ranked(m):
        ids = [r["customer"] for r in rec["models"][m]["order"]]
        if len(ids) != len(labels) or set(ids) != set(labels):
            raise ValueError("候选不一致")
        h = sum(labels[x] for x in ids[:k])
        stats = rec["models"][m]["stats"][str(budget)]
        if (stats["K"], stats["H"]) != (k, h):
            raise ValueError("回测命中对账失败")
        return set(ids[:k]), h

    a, h = ranked(model)
    b, j = ranked(compare)
    return [
        dict(
            entity=f"{window} · {budget}% · {model} / {compare}",
            候选人数=len(labels),
            入选人数=k,
            主模型命中=h,
            对照命中=j,
            多覆盖人数=h - j,
            共同入选=len(a & b),
        )
    ]


def series(values):
    history = defaultdict(list)
    rows = []
    for day, x in sorted(values.items()):
        ref = history[date.fromisoformat(day).weekday()][-8:]
        mid = median(ref) if len(ref) >= 4 else None
        mad = median(abs(v - mid) for v in ref) if mid is not None else None
        rows.append(
            dict(
                entity=day,
                净额英镑=x / SCALE,
                同星期基准英镑=mid / SCALE if mid is not None else None,
                异常=int(abs(x - mid) > 4.4478 * mad) if mad else None,
            )
        )
        history[date.fromisoformat(day).weekday()].append(x)
    return rows


def pair_stats(orders, minimum):
    freq = Counter()
    pairs = Counter()
    total = 0
    for items in orders.values():
        total += len(items) * (len(items) - 1) // 2
        if total > 500000:
            raise ValueError("商品组合过多，请缩小范围")
        freq.update(items)
        pairs.update(combinations(sorted(items), 2))
    n = len(orders)
    return [
        dict(
            entity=f"{x} → {y}",
            订单总数=n,
            共购数=h,
            支持度=round(h / n, 6),
            置信度=round(h / freq[x], 6),
            提升度=round(h * n / freq[x] / freq[y], 6),
        )
        for (x, y), h in sorted(pairs.items(), key=lambda z: (-z[1], z[0]))[:50]
        if h >= minimum
    ]


def paired(delta):
    if len(delta) < 10:
        raise ValueError("至少需要十名两期都有记录的客户")
    x = np.array(delta) / SCALE
    rng = np.random.default_rng(17)
    means = [rng.choice(x, len(x)).mean() for _ in range(500)]
    lo, hi = np.percentile(means, [2.5, 97.5])
    return [
        dict(
            entity="两期均有交易的客户",
            样本数=len(x),
            人均净额差英镑=round(float(x.mean()), 2),
            下界英镑=round(float(lo), 2),
            上界英镑=round(float(hi), 2),
        )
    ]


def research(db, v, a):
    c = lines.c
    start = a.start
    if a.method == "paired":
        start -= timedelta(days=(a.end - start).days + 1)
    summary = db.dataset(v)
    if a.end < a.start or str(start) < summary["first"] or str(a.end) > summary["last"]:
        raise ValueError("日期超出覆盖范围")
    net = func.sum(case((c.kind == "sale", c.amount), else_=-c.amount))
    if a.method == "trend":
        q = select(c.day, net).group_by(c.day)
    elif a.method == "basket":
        q = select(c.invoice, c.sku).distinct().where(c.kind == "sale")
    elif a.method == "segments":
        q = (
            select(c.customer, func.count(c.invoice.distinct()))
            .where(c.customer.is_not(None), c.kind == "sale")
            .group_by(c.customer)
        )
    else:
        after = c.day >= str(a.start)
        q = (
            select(c.customer, after, net)
            .where(c.customer.is_not(None))
            .group_by(c.customer, after)
        )
    q = q.where(c.v == v, c.day.between(str(start), str(a.end)))
    if a.country:
        q = q.where(c.country == a.country)
    with db.business.connect() as cx:
        items = cx.execute(q.limit(100001)).all()
    if len(items) > 100000:
        raise ValueError("请缩小时间范围")
    if a.method == "trend":
        rows = series(dict(items))
    elif a.method == "segments":
        counts = Counter(
            "单次" if n == 1 else "两至四次" if n <= 4 else "五次以上" for _, n in items
        )
        rows = [
            dict(entity=k, 客户数=n, 占比=round(n / len(items), 6))
            for k, n in sorted(counts.items())
        ]
    elif a.method == "basket":
        orders = defaultdict(set)
        for invoice, sku in items:
            orders[invoice].add(sku)
        rows = pair_stats(orders, a.minimum)
    else:
        values = defaultdict(dict)
        for customer, period, value in items:
            values[customer][period] = value
        rows = paired(
            [r[True] - r[False] for _, r in sorted(values.items()) if len(r) == 2]
        )
    if not rows:
        raise ValueError("样本不足或未达到支持门槛")
    return rows, str(q)


NOTES = {
    "trend": "按交易日。至少四个同星期历史观测，偏差中位数为零或历史不足时异常留空。",
    "segments": "按可识别客户的正向订单数分组。",
    "paired": "对相邻等长期间做客户配对，500 次重采样的 95% 区间，仅作探索。",
    "basket": "正向订单内商品去重，按编码顺序展示方向，最多五十组。",
    "budget": "历史回测仅衡量名单覆盖，不代表营销增量。",
}


def run(work, a):
    p = work.parent
    if any(
        p.get(k)
        for k in ("sku", "cohort_id", "saved_id", "customer", "exclude_country")
    ):
        raise ValueError("此工具不支持继承指定子集，请另开全店分析")
    if isinstance(a, Research):
        if p.get("country") and not a.country:
            a = a.model_copy(update={"country": p["country"]})
        rows, sql = research(work.db, work.version, a)
        params = a.model_dump(mode="json")
    else:
        if p.get("country"):
            raise ValueError("回测仅适用于全店")
        old = p.get("experiment", {})
        data = experiment(work.db, work.version, old.get("rid"))
        w = str(a.window or old.get("window") or max(data["windows"]))
        spec = dict(
            window=w,
            model=a.model or old.get("model", "X1"),
            compare=a.compare or old.get("compare", "L1"),
            budget=a.budget or old.get("budget", 20),
        )
        rows = compare_rows(data, **spec)
        sql = "回测排序与标签逐项对账"
        params = dict(
            method="budget", start=w, end=w, experiment=dict(rid=data["run_id"], **spec)
        )
    plan = dict(
        **params,
        operation="insight",
        dimension="custom",
        metrics=[k for k in rows[0] if k != "entity"],
        comparison="off",
    )
    evidence = dict(
        sql=sql, params=dict(v=work.version, **params), raw=rows, rows=len(rows)
    )
    return work.record(plan, rows, [evidence])
