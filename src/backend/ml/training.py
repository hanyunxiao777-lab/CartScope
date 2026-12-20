"""One version-bound, aggregate-only ensemble backtest."""

import hashlib
import time
from datetime import date, timedelta

import numpy as np

from ..modeling import repurchase as rp
from ..datasets.ingest import SCALE
from ..store import digest
from . import outcomes, snapshot
from .audit import audit
from .budget import choose, compare, strategies
from .diagnostics import explain, summarize
from .ensemble import PARAMS, blend, roll

BUDGETS = (10, 20, 30)
TOLS = (0, 0.25, 0.5)


def calendar(meta):
    start, valid, tests = rp.schedule(
        date.fromisoformat(meta["first"]), date.fromisoformat(meta["last"])
    )
    dev = [valid.replace(day=1) - timedelta(days=1), valid]
    if start + timedelta(days=90) >= dev[0]:
        raise ValueError("历史不足以建立两期独立于训练的验证截面")
    days = set(dev + tests)
    while start + timedelta(days=90) < tests[-1]:
        days.add(start)
        start = rp.month_end(rp.month_start(start, 1))
    return sorted(days), dev, tests


def summarize_window(frame, y, f, weights, attrs, clock, model_hash):
    spenders = frame.amount.sort_index().nlargest(len(frame) // 5).index
    models = {}
    for code, p in {
        "X1": f.X_extended,
        "G1": f.G_extended,
        "L1": f.L_extended,
        "E": f @ weights,
    }.items():
        ids = p.sort_index().sort_values(ascending=False, kind="stable").index
        models[code] = summarize(frame, y, [{"customer": i} for i in ids], spenders)
    return {
        "n": len(y),
        "positives": int(y.repeat.sum()),
        "gross": int(y.gross_scaled.sum()) / SCALE,
        "models": models,
        "features": attrs,
        "seconds": clock,
        "model_hash": model_hash,
    }


def train(db, v, rid, emit):
    started = time.monotonic()
    meta = db.dataset(v)
    if meta.get("currency", "GBP") != "GBP":
        raise ValueError("当前仅支持 GBP 交易")
    days, dev, tests = calendar(meta)
    frames, labels, preds, training, checks = {}, {}, {}, {}, {}
    validation = {}
    report = {}
    fits = 0

    def truth(d):
        y = outcomes(db, v, d, frames[d]["extended"].index)
        if len(y) < 10 or not y.repeat.sum() or not y.gross_scaled.sum():
            raise ValueError(f"{d} 候选不足十人或缺少正向复购")
        return y

    for i, d in enumerate(days):
        emit("features", {"cutoff": str(d), "step": i + 1, "total": len(days)})
        frames[d] = {}
        for key, size in (("extended", 45), ("compact", 17)):
            x, m = snapshot(db, v, d, key)
            if len(x.columns) != size:
                raise ValueError("配方字段不完整")
            frames[d][key] = x
            checks[f"{d}/{key}"] = digest(m)
        if d not in tests:
            labels[d] = truth(d)
    for d in dev + tests:
        if d == tests[0]:
            weights, trace = blend({t: (preds[t][0], labels[t].repeat) for t in dev})
            frozen = {}
            for b in BUDGETS:
                rows = [
                    compare(dict(strategies(*preds[t], weights, b)), labels[t])
                    for t in dev
                ]
                frozen[str(b)] = {str(tol): choose(rows, tol) for tol in TOLS}
            emit("freeze", {"fits": fits})
        attrs = []
        hashes = []
        clock = {}
        last = time.monotonic()

        def observe(
            name, model, test, values, day=d, attrs=attrs, hashes=hashes, clock=clock
        ):
            nonlocal fits, last
            fits += 1
            clock[name] = time.monotonic() - last
            emit("fit", {"model": name, "cutoff": str(day), "step": fits, "total": 35})
            if day in tests and name == "X_extended":
                attrs.extend(explain(model, test, values))
                hashes.append(
                    hashlib.sha256(
                        model.steps[-1][1].get_booster().save_raw()
                    ).hexdigest()
                )
            last = time.monotonic()

        f, money, dates = roll(frames, labels, d, tests, observe=observe)
        training[str(d)] = list(map(str, dates))
        preds[d] = (f, money)
        if d in dev:
            validation[str(d)] = {
                name: float(np.mean((f[name] - labels[d].repeat) ** 2)) for name in f
            }
        else:
            labels[d] = truth(d)
            report[str(d)] = summarize_window(
                frames[d]["extended"], labels[d], f, weights, attrs, clock, hashes[0]
            )
    results = {}
    for b in BUDGETS:
        emit("budget", {"budget": b})
        masks = {d: dict(strategies(*preds[d], weights, b)) for d in tests}
        picks = frozen[str(b)]
        names = sorted(set(picks.values()) | {"E_cap0.3", "X_value", "E"})
        details = audit(tests, labels, masks, frames, names)
        results[str(b)] = {
            "picks": picks,
            "audit": details,
            "windows": {str(d): compare(masks[d], labels[d]) for d in tests},
        }
    emit("publish", {"fits": fits})
    return {
        "version": v,
        "run": rid,
        "windows": report,
        "budgets": results,
        "weights": weights.to_dict(),
        "trace": trace,
        "validation": validation,
        "training": training,
        "checks": checks,
        "params": PARAMS,
        "fits": fits,
        "elapsed": time.monotonic() - started,
        "role": "exploratory_backtest",
        "auto_promote": False,
    }
