"""Versioned retail recipes ported from pilot 01; no experiment dependencies."""

import numpy as np
import pandas as pd
from scipy.optimize import minimize
from scipy.special import gammaln, betaln, expit
from ..modeling import repurchase as rp
from ..datasets.ingest import SCALE


def bg(x, age, span):
    # BG/NBD with time measured in months, one event per purchase day.
    x, age, span = map(np.asarray, (x, age / 30, span / 30))

    def comp(z):
        r, alpha, a, b = np.exp(z)
        live = (
            gammaln(r + x)
            - gammaln(r)
            + r * np.log(alpha)
            - (r + x) * np.log(alpha + age)
            + betaln(a, b + x)
            - betaln(a, b)
        )
        odds = np.where(
            x > 0,
            np.log(a)
            - np.log(b + np.maximum(x - 1, 0))
            + (r + x) * np.log((alpha + age) / (alpha + span)),
            -np.inf,
        )
        return live, odds

    def loss(z):
        ll, odds = comp(z)
        return -np.mean(ll + np.logaddexp(0, odds)) + 1e-5 * np.sum(z * z)

    res = minimize(loss, np.zeros(4), method="L-BFGS-B", bounds=[(-6, 8)] * 4)
    if not res.success:
        raise ValueError("BG/NBD 未收敛，请换用 compact")
    r, alpha, _, _ = np.exp(res.x)
    alive = expit(-comp(res.x)[1])
    prob = alive * (1 - ((alpha + age) / (alpha + age + 3)) ** (r + x))
    if not np.all((prob >= 0) & (prob <= 1)):
        raise ValueError("概率异常")
    return alive, prob


def compute(hist, t, recipe):
    hist = hist[hist.day <= t]
    groups = {"base": rp.EXTENDED}
    base = rp.features(hist, t)
    if base.empty:
        raise ValueError("无候选客户")
    if recipe == "baseline":
        return base, groups
    if recipe == "compact":
        dates = hist[hist.kind.eq("sale")].groupby("customer").day
        base["observed_age"] = (t - dates.min()).dt.days
        base["repeat_days"] = dates.nunique() - 1
        base["observed_span"] = (dates.max() - dates.min()).dt.days
        groups["F11"] = list(base.columns[-3:])
        return base.astype(float), groups
    if recipe != "extended":
        raise ValueError("未知配方")
    users = base.index
    sale = hist.loc[
        hist.kind.eq("sale"), ["customer", "sku", "invoice", "day", "amount"]
    ].copy()
    sale["amount"] = sale.amount / SCALE
    recent = sale[sale.day > t - pd.Timedelta(days=180)]
    o = (
        recent.groupby(["customer", "invoice"], as_index=False)
        .agg(day=("day", "min"), amt=("amount", "sum"), size=("sku", "nunique"))
        .sort_values(["customer", "day", "invoice"])
    )
    g = o.groupby("customer")
    first, last = g.first(), g.last()

    def add(k, **fields):
        groups[k] = list(fields)
        for name, v in fields.items():
            base[name] = v

    add(
        "F2",
        amount=g.amt.sum(),
        aov=g.amt.mean(),
        maximum=g.amt.max(),
        sd=g.amt.std(),
        avg_basket=g["size"].mean(),
    )
    add(
        "F3",
        first_amt=first.amt,
        last_amt=last.amt,
        first_size=first["size"],
        last_size=last["size"],
        span=(last.day - first.day).dt.days,
        last_relative=last.amt / base.aov,
    )
    # Mature first observed user-SKU pair, followed for 90 days; leave focal user's own outcome out.
    pair = sale[["customer", "sku", "day"]].drop_duplicates().sort_values("day")
    pairs = ["customer", "sku"]
    pair["again"] = pair.groupby(pairs).day.shift(-1)
    mature = pair.drop_duplicates(pairs)
    mature = mature[mature.day <= t - pd.Timedelta(days=90)].copy()
    if mature.empty:
        raise ValueError("无成熟商品对，请换用 compact")
    mature["hit"] = ((mature.again - mature.day).dt.days <= 90).astype(float)
    stats = mature.groupby("sku").hit.agg(["sum", "count"])
    own = (
        recent.groupby(pairs, as_index=False)
        .invoice.nunique()
        .join(stats, on="sku")
        .join(mature.set_index(pairs).hit, on=pairs)
    )
    n = own["count"].fillna(0) - own.hit.notna().astype(int)
    h = own["sum"].fillna(0) - own.hit.fillna(0)
    own["rate"] = (h + 20 * mature.hit.mean()) / (n + 20)
    own["pop"] = np.log1p(n)
    own["rep"] = (own.invoice > 1).astype(float)
    own["share"] = own.invoice / own.groupby("customer").invoice.transform("sum")
    own["ent"] = -own.share * np.log(own.share)
    own["weighted"] = own.share * own.rate
    latest = recent[recent.invoice.eq(recent.customer.map(last.invoice))][
        pairs
    ].drop_duplicates()
    lr = latest.merge(own, on=pairs).groupby("customer").rate.mean()
    p = own.groupby("customer")
    add(
        "F4",
        sku_rate=p.rate.mean(),
        max_rate=p.rate.max(),
        mean_pop=p["pop"].mean(),
        last_rate=lr,
    )
    add(
        "F5",
        rep_share=p.rep.mean(),
        top_share=p.share.max(),
        entropy=p.ent.sum(),
        weighted_rate=p.weighted.sum(),
    )
    months = (
        o.assign(bin=(t - o.day).dt.days // 30)
        .groupby(["customer", "bin"])
        .amt.sum()
        .unstack()
        .reindex(index=users, columns=range(6))
        .fillna(0)
    )
    add(
        "F6",
        slope=months.dot((2.5 - np.arange(6)) / 17.5),
        active_months=(months > 0).sum(axis=1),
        recent_amt_share=months[0] / base.amount,
        amt_change=months[0] - months[1],
        last90_share=months.iloc[:, :3].sum(axis=1) / base.amount,
    )
    gaps = (
        o[["customer", "day"]]
        .drop_duplicates()
        .groupby("customer")
        .day.diff()
        .dt.days.groupby(o.drop_duplicates(["customer", "day"]).customer)
    )
    add(
        "F7",
        gap_cv=(base.gap_std / base.gap_mean).where(base.active_days_180 >= 3),
        overdue=base.days_since / base.gap_mean,
        median_gap=gaps.median(),
        last_gap=gaps.last(),
        regularity_observed=(base.active_days_180 >= 3).astype(int),
    )
    lifetime = sale.groupby("customer").day.agg(["min", "max", "nunique"])
    age = (t - lifetime["min"]).dt.days
    freq = lifetime["nunique"] - 1
    span = (lifetime["max"] - lifetime["min"]).dt.days
    alive, prob = bg(freq, age, span)
    add(
        "F8",
        alive=pd.Series(alive, index=lifetime.index),
        purchase90=pd.Series(prob, index=lifetime.index),
    )

    base = base.astype(float)
    if np.isinf(base.values).any():
        raise ValueError("无穷特征值")
    return base, groups
