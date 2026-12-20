"""Local ML tools. No evaluation labels or individual records in a forecast response."""

import functools
import operator
from datetime import date, timedelta

import numpy as np
import pandas as pd

from ..modeling.repurchase import fit_pipeline
from ..store import digest
from . import outcomes, snapshot
from .budget import allocate
from .ensemble import PARAMS, roll


def review(report, body):
    budget = report["budgets"][str(body["budget"])]
    name = budget["picks"][str(body["loss"])]
    if body["strict"]:
        name = "X"
    rows = []
    for day, methods in budget["windows"].items():
        x = methods["X"]
        r = methods[name]
        w = report["windows"][day]
        rows.append(
            {
                "day": day,
                "n": w["n"],
                "positive": w["positives"],
                "gross": w["gross"],
                "k": r["k"],
                "hits": r["hits"],
                "base_hits": x["hits"],
                "amount": r.get("amount", r.get("gbp")),
                "base_amount": x.get("amount", x.get("gbp")),
                "recall_pp": r["recall_pp"],
                "share_pp": r["share_pp"],
                "fallback": r["fallback"],
            }
        )
    worst = min(r["recall_pp"] for r in rows)
    gain = sum(r["share_pp"] for r in rows) / len(rows)
    ci = budget["audit"].get(name, {}).get("ci95", {})
    ok = worst >= -body["loss"]
    target = gain >= body["target"]
    uncertain = any(
        not ci.get(k) or ci[k][0] < limit
        for k, limit in [("share", body["target"]), ("recall", -body["loss"])]
    )
    reason = (
        "要求硬约束，未来无法保证"
        if body["strict"]
        else "验证期没有可行增益"
        if name == "X"
        else "至少一期复购损失超限"
        if not ok
        else "金额覆盖未达目标"
        if not target
        else "置信区间仍跨越门槛"
        if uncertain
        else "需要独立样本再验证"
    )
    return {
        "mode": "history",
        "policy": name,
        "baseline": "X",
        "rows": rows,
        "share_pp": gain,
        "recall_pp": sum(r["recall_pp"] for r in rows) / len(rows),
        "worst": worst,
        "amount_delta": sum(r["amount"] - r["base_amount"] for r in rows),
        "hit_delta": sum(r["hits"] - r["base_hits"] for r in rows),
        "constraint_met": ok,
        "target_met": target and ok,
        "uncertainty": uncertain,
        "ci": ci,
        "reason": reason,
        "recommendation": "保留 X 基准",
        "evidence": report["run"],
        "weights": report["weights"],
        "role": report["role"],
    }


def predict(db, body, report, emit):
    cutoff = date.fromisoformat(body["day"])
    if (
        max(date.fromisoformat(d) for d in report["validation"]) + timedelta(days=90)
        >= cutoff
    ):
        raise ValueError("预测日早于验证标签成熟日")
    v = body["version"]
    dates = sorted(
        date.fromisoformat(d)
        for d in report["training"][max(report["training"])]
        if date.fromisoformat(d) + timedelta(days=90) < cutoff
    )
    frames, ys = {}, {}
    for i, d in enumerate(dates + [cutoff]):
        emit("snapshot", {"step": i + 1, "total": len(dates) + 1, "cutoff": str(d)})
        frames[d] = {}
        for recipe in ("extended", "compact"):
            f, manifest = snapshot(db, v, d, recipe)
            if d != cutoff and digest(manifest) != report["checks"][f"{d}/{recipe}"]:
                raise ValueError("训练快照已改变，请重新回测")
            frames[d][recipe] = f
        if d != cutoff:
            ys[d] = outcomes(db, v, d, f.index)

    def observe(name, *_):
        emit("fit", {"model": name})

    matrix, money, _ = roll(frames, ys, cutoff, [cutoff], observe=observe)
    weights = pd.Series(report["weights"])
    scores = matrix @ weights
    return {
        "ids": list(matrix.index),
        "x": matrix.X_extended.tolist(),
        "e": scores.tolist(),
        "m": money.tolist(),
    }


def optimize(body, report, cache):
    b = body["budget"]
    selected = report["budgets"][str(b)]["picks"][str(body["loss"])]
    name = "X" if body["strict"] else selected
    if body.get("fixed"):
        name = cache["policy"]
    p = pd.Series(cache[name[0].lower()], index=cache["ids"])
    m = pd.Series(cache["m"], index=p.index)
    key = name.partition("_")[2]
    mode = "prob" if not key else "value" if key == "value" else key[:3]
    factor = float(key[3:]) if mode in ("cap", "log") else 0
    if body.get("fixed"):
        mask = p.index.isin(cache["selected"])
        reason = cache.get("fallback")
    else:
        mask, reason = allocate(p, m, b, mode, factor)
    chosen = p[mask]
    if chosen.empty:
        raise ValueError("当前预算入选人数为零")
    cache.update(selected=list(chosen.index), policy=name, fallback=reason)
    return {
        "mode": "forecast",
        "policy": name,
        "simulation": name != "X",
        "fallback": reason,
        "n": len(p),
        "k": len(chosen),
        "expected_hits": float(chosen.sum()),
        "expected_amount": float((chosen * m.loc[chosen.index]).sum()),
        "due": str(date.fromisoformat(body["day"]) + timedelta(days=90)),
        "snapshot": digest(cache["ids"]),
        "list_hash": digest(cache["selected"]),
        "evidence": report["run"],
        "reason": "仅为预测，不能保证未来复购或营销增收。非基准策略只作模拟，名单导出限定 X 基准。",
    }


def explore(db, body, report, emit):
    # Select a hypothesis from validation errors only. Never inspect a test window.
    v = body["version"]
    dev = sorted(report["validation"])
    val = report["validation"][dev[0]]
    groups = [
        (
            "去掉商品复购率组",
            [
                "sku_rate",
                "max_rate",
                "mean_pop",
                "last_rate",
                "rep_share",
                "top_share",
                "entropy",
                "weighted_rate",
            ],
        ),
        ("去掉生命周期估计", ["alive", "purchase90"]),
    ]
    if val["X_extended"] < val["X_compact"]:
        groups.reverse()
    frames, labels = {}, {}
    for d in sorted(
        set(
            dev
            + functools.reduce(operator.iadd, (report["training"][t] for t in dev), [])
        )
    ):
        day = date.fromisoformat(d)
        frames[d] = snapshot(db, v, day, "extended")[0]
        labels[d] = outcomes(db, v, day, frames[d].index).repeat
    trials = []
    for hypothesis, drop in groups[: body["rounds"]]:
        errors = []
        for t in dev:
            emit("validation", {"cutoff": t, "round": len(trials) + 1})
            dates = report["training"][t]
            train = pd.concat([frames[d] for d in dates]).drop(columns=drop)
            model = fit_pipeline("X", PARAMS["X"]).fit(
                train, pd.concat([labels[d] for d in dates])
            )
            p = model.predict_proba(frames[t][train.columns])[:, 1]
            errors.append(float(np.mean((p - labels[t].to_numpy()) ** 2)))
        keep = all(
            e < report["validation"][t]["X_extended"] for e, t in zip(errors, dev)
        )
        trials.append({"hypothesis": hypothesis, "errors": errors, "keep": keep})
        if keep:
            break
    return {
        "trials": trials,
        "baseline": [report["validation"][d]["X_extended"] for d in dev],
        "stop": "两期 Brier 均改善，保留为候选，未替换模型"
        if trials[-1]["keep"]
        else "授权轮次用完，未取得一致改善",
    }
