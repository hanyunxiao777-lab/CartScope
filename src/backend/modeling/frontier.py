"""Calibration on out-of-fold scores and validation-only constrained allocation."""

import numpy as np
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression

from ..modeling.decision import capacity, summary


def diagnostics(y, p):
    bins = np.minimum((p * 10).astype(int), 9)
    rows = []
    for i in np.unique(bins):
        idx = bins == i
        rows.append([int(idx.sum()), float(p[idx].mean()), float(y[idx].mean())])
    return {
        "brier": float(np.mean((y - p) ** 2)),
        "ece": sum(n * abs(a - b) for n, a, b in rows) / len(y),
        "bins": rows,
    }


def calibrators(y, p):
    methods = {"原始": lambda x: x}
    if len(np.unique(p)) < 2 or min(int(y.sum()), int((~y).sum())) < 10:
        return methods
    sigmoid = LogisticRegression().fit(p[:, None], y)
    if sigmoid.coef_[0, 0] > 0:
        methods["Platt"] = lambda x: sigmoid.predict_proba(x[:, None])[:, 1]
    if len(y) >= 200 and len(np.unique(p)) >= 10:
        iso = IsotonicRegression(out_of_bounds="clip").fit(p, y.astype(float))
        methods["保序回归"] = iso.predict
    return methods


def ranking(prob, raw):
    return np.lexsort((np.arange(len(raw)), -raw, -prob))


def pareto(truth, candidates, opt):
    """Positive costs: for any reach keep the most hits, then drop dominated prefixes."""
    limit = capacity(len(truth), opt)
    total = int(truth.sum())
    names = list(candidates)
    curves = np.array(
        [
            np.r_[0, truth[ranking(*pair)[:limit]].cumsum()]
            for pair in candidates.values()
        ]
    )
    hits = curves.max(axis=0)
    frontier = []
    for k in np.r_[0, np.flatnonzero(np.diff(hits) > 0) + 1]:
        tp = int(hits[k])
        count = int(k)
        frontier.append(
            {
                "model": names[int(curves[:, k].argmax())],
                "selected": count,
                "recall": tp / total,
                "hits": tp,
                "cost": count * opt.cost,
                "net": tp * opt.reward - count * opt.cost - (total - tp) * opt.miss,
            }
        )
    floor = max(0, frontier[-1]["recall"] - opt.tolerance / 100)
    feasible = [i for i, r in enumerate(frontier) if r["recall"] >= floor - 1e-12]
    best = max(feasible, key=lambda i: (frontier[i]["net"], -frontier[i]["selected"]))
    return frontier, best, floor


def allocate(pair, point, n, opt):
    # Lock validation share, not the number of contacts, across differently sized cohorts.
    size = len(pair[0])
    count = min(capacity(size, opt), point["selected"] * size // n)
    mask = np.zeros(size, dtype=bool)
    mask[ranking(*pair)[:count]] = True
    return mask


def optimize(finalists, x, y, va, te, opt, result):
    valid = y.loc[va].to_numpy() == opt.positive
    scores = {}
    audits = []
    models = {}
    for name, _, policy, cols in finalists:
        labels, oof = policy.oof
        methods = calibrators(labels == opt.positive, oof)
        raw = policy.model.scores(x.loc[va, cols], opt.positive)
        checks = {k: diagnostics(valid, f(raw)) for k, f in methods.items()}
        chosen = min(checks, key=lambda k: checks[k]["brier"])
        scores[name] = (methods[chosen](raw), raw)
        models[name] = (policy.model, cols, methods[chosen])
        audits.append({"model": name, "method": chosen, "validation": checks})
    ensemble = "校准等权集成"

    def combine(pairs):
        if len(pairs) > 1:
            pairs[ensemble] = tuple(
                np.mean(arr, axis=0) for arr in zip(*pairs.values())
            )

    combine(scores)
    points, index, floor = pareto(valid, scores, opt)
    point = points[index]
    winner = point["model"]
    full = max(
        scores,
        key=lambda name: int(
            valid[ranking(*scores[name])[: capacity(len(va), opt)]].sum()
        ),
    )
    chosen = list(models) if winner == ensemble else [winner]
    used = list(dict.fromkeys(c for key in chosen for c in models[key][1]))
    # All choices frozen before looking at the test cohort.
    test = {}
    for key, (model, cols, transform) in models.items():
        raw = model.scores(x.loc[te, cols], opt.positive)
        test[key] = (transform(raw), raw)
    combine(test)
    truth = y.loc[te]
    target = truth.to_numpy() == opt.positive
    for row in audits:
        p, r = test[row["model"]]
        row["test"] = {
            "raw": diagnostics(target, r),
            "selected": diagnostics(target, p),
        }

    def assess(pair, mask):
        d = summary(truth, mask, opt)
        d.update(
            cost=opt.cost * d["selected"],
            cutoff=float(pair[0][mask].min()) if mask.any() else None,
        )
        return d

    def full_mask(pair):
        mask = np.zeros(len(te), dtype=bool)
        mask[ranking(*pair)[: capacity(len(te), opt)]] = True
        return mask

    selected = assess(test[winner], allocate(test[winner], point, len(va), opt))
    reference = assess(test[full], full_mask(test[full]))
    p, r = test[winner]
    raw_pair = (r, r)
    raw_result = assess(raw_pair, allocate(raw_pair, point, len(va), opt))
    meets = selected["recall"] + opt.tolerance / 100 >= reference["recall"] - 1e-12
    result["frontier"] = {
        "points": points,
        "index": index,
        "floor": floor,
        "tolerance": opt.tolerance,
        "validation_size": len(va),
        "test_size": len(te),
        "budget": opt.budget,
        "positive": opt.positive,
        "reward": opt.reward,
        "cost": opt.cost,
        "miss": opt.miss,
        "calibration": audits,
        "raw": diagnostics(target, r),
        "calibrated": diagnostics(target, p),
        "selected": selected,
        "reference": reference,
        "reference_model": full,
        "raw_policy": raw_result,
        "meets": meets,
    }
    result.update(
        winner=winner,
        selected_features=used,
        metric="预算内召回率",
        higher=True,
        score=selected["recall"],
        baseline=reference["recall"],
        validation=point["recall"],
        comparison=[
            [
                key,
                float(
                    valid[ranking(*pair)[: capacity(len(va), opt)]].sum() / valid.sum()
                ),
            ]
            for key, pair in scores.items()
        ],
        diagnostic_title="测试集模拟净值",
        diagnostic=[
            ["满预算", reference["net"]],
            ["同配额原始分数", raw_result["net"]],
            ["推荐方案", selected["net"]],
        ],
        conclusion="测试召回达到容差要求"
        if meets
        else "测试召回低于容差下限，暂不采用缩量方案",
    )
    for batch in result["experiments"]:
        batch["used"] = any(c in used for c in batch["fields"])
    result["trace"].append(
        "训练折外拟合校准器，验证集选校准方法与前沿配额，测试集仅复核锁定方案"
    )
