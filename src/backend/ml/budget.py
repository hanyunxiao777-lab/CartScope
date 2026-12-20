"""Budget-only computations. No model fitting or database calls."""

import numpy as np
import pandas as pd

from ..datasets.ingest import SCALE
from .ensemble import aligned


def allocate(prob, money, budget, mode="prob", factor=0.0):
    if not 0 <= budget <= 100 or not np.isfinite(factor) or factor < 0:
        raise ValueError("预算或参数异常")
    keys = prob.index
    p = aligned(prob, keys)
    m = money.reindex(keys).to_numpy(dtype=float)
    if len(money) != len(p) or not np.isfinite(m).all() or (m <= 0).any():
        raise ValueError("条件金额异常")
    k = int(len(p) * budget // 100)
    ids = keys.to_numpy(dtype=str)

    def top(s):
        return np.lexsort((ids, -s))[:k]

    base = top(p)
    v = p * m

    def result(idx, reason=None):
        return pd.Series(np.isin(np.arange(len(p)), idx), index=keys), reason

    if mode == "prob" or not k or k == len(p):
        return result(base)
    if mode == "value":
        return result(top(v))
    if mode == "log":
        with np.errstate(over="ignore"):
            score = p + factor * np.log1p(v)
        return (
            result(top(score)) if np.isfinite(score).all() else result(base, "overflow")
        )
    if mode != "cap" or factor > 100:
        raise ValueError("未知策略或容忍度越界")
    floor = p[base].sum() - factor / 100 * p.sum()
    # Scale to avoid overflow in value sums and multiplier search.
    v = v / max(1.0, v.max())
    best = base
    lo = hi = 0.0

    def candidate(lam):
        score = v + lam * p
        order = np.lexsort((ids, -score))
        if score[order[k - 1]] == score[order[k]]:
            return None
        return order[:k]

    for _ in range(64):
        idx = candidate(hi)
        if idx is None:
            return result(base, "boundary_tie")
        if p[idx].sum() >= floor:
            best = idx
            break
        lo, hi = hi, max(1.0, hi * 2)
    else:
        return result(base, "no_bracket")
    if hi:
        for _ in range(60):
            mid = (hi + lo) / 2
            if mid in (lo, hi):
                break
            idx = candidate(mid)
            if idx is None:
                break
            if p[idx].sum() >= floor:
                hi = mid
                if v[idx].sum() > v[best].sum():
                    best = idx
            else:
                lo = mid
    if p[best].sum() < floor:
        return result(base, "recheck")
    return result(best)


def strategies(f, m, weights, budget):
    if (
        not weights.index.is_unique
        or set(weights.index) != set(f.columns)
        or not np.isclose(weights.sum(), 1)
        or (weights < 0).any()
    ):
        raise ValueError("权重异常")
    for c in f:
        aligned(f[c], f.index)
    for name, p in [("X", f.X_extended), ("E", f @ weights)]:
        yield name, allocate(p, m, budget)
        yield name + "_value", allocate(p, m, budget, "value")
        for mode, grid in [
            (
                "log",
                [0.002, 0.005, 0.01, 0.015, 0.02, 0.03, 0.04, 0.05, 0.075, 0.1, 0.15],
            ),
            ("cap", [0.05, 0.1, 0.2, 0.3, 0.4, 0.5]),
        ]:
            for a in grid:
                yield f"{name}_{mode}{a}", allocate(p, m, budget, mode, a)


def metrics(mask, y):
    selected = aligned(mask, y.index)
    h = int(selected @ y.repeat.to_numpy())
    k = int(selected.sum())
    a = int(y.gross_scaled[selected.astype(bool)].sum())
    n = int(y.repeat.sum())
    total = int(y.gross_scaled.sum())
    return {
        "k": k,
        "hits": h,
        "amount": a / SCALE,
        "precision": h / k if k else None,
        "recall": h / n if n else None,
        "share": a / total if total else None,
    }


def compare(choices, y):
    rows = {}
    for name, (mask, reason) in choices.items():
        rows[name] = dict(**metrics(mask, y), fallback=reason)
    for row in rows.values():
        for key in ("recall", "share"):
            row[key + "_pp"] = (
                None if row[key] is None else 100 * (row[key] - rows["X"][key])
            )
    return rows


def choose(validation, tolerance):
    if not validation or not np.isfinite(tolerance) or tolerance < 0:
        raise ValueError("验证期或容忍度异常")
    candidates = {}
    for name in sorted(validation[0]):
        rows = [v[name] for v in validation]
        if all(
            r["recall_pp"] is not None
            and r["recall_pp"] >= -tolerance
            and r["share_pp"] is not None
            and not r["fallback"]
            for r in rows
        ):
            gain = float(np.mean([r["share_pp"] for r in rows]))
            if gain > 0:
                candidates[name] = gain
    return max(candidates, key=candidates.get) if candidates else "X"
