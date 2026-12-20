"""Binary decision policies. Scores need not be calibrated probabilities."""

import numpy as np
from sklearn.metrics import f1_score

METRICS = {
    "pareto": "预算内召回率",
    "recall": "预算内召回率",
    "profit": "模拟净值 / 样本",
    "accuracy": "准确率",
    "precision": "约束精确率",
    "macro_f1": "Macro F1",
}


def capacity(n, opt):
    return n if opt.objective in ("accuracy", "macro_f1", "precision") else int(n * opt.budget // 100)


def choose(scores, threshold, opt):
    scores = np.asarray(scores)
    order = np.argsort(-scores, kind="stable")[: capacity(len(scores), opt)]
    selected = np.zeros(len(scores), dtype=bool)
    if threshold is not None:
        selected[order] = scores[order] >= threshold
    return selected


def utility(tp, count, positives, n, opt):
    if opt.objective in ("recall", "pareto"):
        return tp / max(1, positives)
    if opt.objective == "precision":
        return tp / np.maximum(1, count)
    if opt.objective == "macro_f1":
        tn = n - positives - count + tp
        return tp / np.maximum(1, positives + count) + tn / np.maximum(1, 2*n - positives - count)
    if opt.objective == "accuracy":
        return (n - positives - count + 2 * tp) / n
    return (tp * opt.reward - count * opt.cost - (positives - tp) * opt.miss) / n


def fit_threshold(y, scores, opt):
    if opt.objective in ("recall", "pareto"):
        return 0.0
    order = np.argsort(-scores, kind="stable")[: capacity(len(scores), opt)]
    if not order.size:
        return None
    ordered = scores[order]
    # Only consider whole score ties, except at the hard budget boundary.
    ends = np.r_[np.flatnonzero(ordered[1:] != ordered[:-1]) + 1, len(order)]
    truth = np.asarray(y) == opt.positive
    hits = np.r_[0, truth[order].cumsum()[ends - 1]]
    values = utility(hits, np.r_[0, ends], int(truth.sum()), len(y), opt)
    if opt.objective == "precision":
        # Keep ties intact. Prefer higher recall if precision ties.
        eligible = hits >= opt.min_recall * int(truth.sum()) - 1e-10
        counts=np.r_[0,ends]
        priority=getattr(opt,"priority","robust")
        key={"contacts":-counts,"profit":hits*(opt.reward+opt.miss)-counts*opt.cost,"coverage":hits}.get(priority,values)
        tie=hits if priority=="robust" else -counts
        best=int(np.lexsort((tie, values, np.where(eligible,key,-np.inf)))[-1])
    else:
        best = int(np.argmax(values))
    if best == 0:
        return None
    if ends[best - 1] == len(order):
        return 0.0
    return float(ordered[ends[best - 1] - 1])


def fold_recall(folds, threshold, opt):
    values = []
    for labels, scores in folds:
        positive = np.asarray(labels) == opt.positive
        if positive.any():
            values.append(float(choose(scores,threshold,opt)[positive].mean()))
    return dict(recalls=values, spread=float(np.std(values,ddof=1)) if len(values)>1 else 0.)


def reserve_threshold(y, scores, opt, folds=()):
    if opt.objective != "precision":
        return None
    n = int((np.asarray(y) == opt.positive).sum())
    floor = opt.min_recall
    folds = list(folds)
    primary = fit_threshold(y,scores,opt)
    evidence = fold_recall(folds,primary,opt)
    # Keep prior finite-sample buffer, widening only for observed fold variability.
    guard = min(1., floor + max(evidence["spread"],1.645*np.sqrt(floor*(1-floor)/max(n,1))))
    backup = fit_threshold(y,scores,opt.model_copy(update={"min_recall":float(guard)}))
    return dict(primary=primary, positives=n, guard=float(guard), backup=backup,
                primary_folds=evidence, backup_folds=fold_recall(folds,backup,opt))


def recall_risk(stats, folds, floor, temporal=False):
    n = stats["hits"] + stats["missed"]
    r = stats["recall"]
    # Wilson lower score at z=1 and empirical drift scale, not a guarantee.
    lower = (n*r+.5-np.sqrt(n*r*(1-r)+.25))/(n+1) if n else 0.
    bound = max(0.,min(float(lower),r-folds["spread"]))
    worst=min(folds.get("recalls",[]),default=None)
    if temporal and worst is not None:
        bound=min(bound,worst)
    return dict(temporal=temporal,worst_fold=worst,positives=n,recall=r,spread=folds["spread"],lower=bound,
                margin=bound-floor,at_risk=bool(bound<floor))


def business_key(stats,opt):
    p=stats.get("precision") or 0.
    n=stats["selected"]
    hits=stats.get("hits",round(p*n))
    utility={"profit":hits*(opt.reward+opt.miss)-n*opt.cost,"coverage":stats["recall"],"contacts":-n}
    return (utility.get(opt.priority,p),p,-n)


def restore_threshold(policy, plan, x, y):
    if not plan:
        return
    opt = policy.opt
    scores = policy.model.scores(x,opt.positive)
    policy.threshold = plan["primary"]
    primary = summary(y,choose(scores,policy.threshold,opt),opt)
    risk = recall_risk(primary,plan["primary_folds"],opt.min_recall,getattr(opt,"time",-1)>=0)
    audit = dict(plan, primary_validation=primary, primary_risk=risk,risk=risk,status="primary")
    if risk["at_risk"]:
        backup = summary(y,choose(scores,plan["backup"],opt),opt)
        alt = recall_risk(backup,plan["backup_folds"],opt.min_recall,getattr(opt,"time",-1)>=0)
        failed = primary["recall"] < opt.min_recall
        audit.update(backup_validation=backup, backup_risk=alt)
        if failed:
            audit["status"]="infeasible"
        priority=getattr(opt,"priority","robust")
        safer=len(plan["primary_folds"]["recalls"])>=2 and not alt["at_risk"]
        if priority!="robust" and not failed:
            safer=business_key(backup,opt)>business_key(primary,opt) or (safer and business_key(backup,opt)==business_key(primary,opt))
        if backup["recall"] >= opt.min_recall and (failed or safer):
            policy.threshold = plan["backup"]
            audit.update(status="recovered" if failed else "buffered",risk=alt)
    policy.threshold_audit = audit


def value(y, selected, opt):
    truth = np.asarray(y) == opt.positive
    return float(
        utility(
            int((selected & truth).sum()),
            int(selected.sum()),
            int(truth.sum()),
            len(y),
            opt,
        )
    )


def summary(y, selected, opt):
    truth = np.asarray(y) == opt.positive
    tp = int((selected & truth).sum())
    n = int(selected.sum())
    fn = int(truth.sum()) - tp
    return {
        "selected": n,
        "hits": tp,
        "missed": fn,
        "fp": n - tp,
        "recall": tp / max(1, tp + fn),
        "precision": tp / n if n else None,
        "macro_f1": float(f1_score(truth, selected, average="macro")),
        "accuracy": float((truth == selected).mean()),
        "net": tp * opt.reward - n * opt.cost - fn * opt.miss,
        "value": value(y, selected, opt),
    }


class Policy:
    def __init__(self, model, threshold, opt):
        self.model = model
        self.threshold = threshold
        self.opt = opt

    def predict(self, x):
        scores = self.model.scores(x, self.opt.positive)
        return choose(scores, self.threshold, self.opt)


def robust_choice(records, floor):
    """One change in true positives at the leader's fixed contact volume."""
    valid = [r for r in records if r["recall"] >= floor and r["selected"]]
    if not valid:
        return None
    leader = max(valid,key=lambda r:(r["precision"], r["selected"]))
    tolerance = 1 / leader["selected"]
    near = [r for r in valid if leader["precision"]-r["precision"] <= tolerance+1e-12]
    chosen = max(near,key=lambda r:(r["recall"],-r["spread"],r["precision"]))
    return dict(leader=leader["name"],chosen=chosen["name"],tolerance=tolerance,
                near=[r["name"] for r in near],records=records)


def finish(finalists, x, y, va, te, opt, result):
    from ..modeling.adaptive import importance

    constrained = opt.objective == "precision"
    eligible = finalists
    if constrained:
        eligible = [f for f in finalists if summary(
            y.loc[va], f[2].predict(x.loc[va, f[3]]), opt
        )["recall"] >= opt.min_recall]
    best = min(eligible or finalists, key=lambda t: t[1])
    search = result.get("search", {})
    if constrained and eligible and search:
        spreads = {f"E{r['id']}":float(np.std(r["fold_scores"])) for r in search["experiments"] if r.get("fold_scores")}
        records = []
        for n, _, m, c in eligible:
            stats = summary(y.loc[va],m.predict(x.loc[va,c]),opt)
            records.append(dict(name=n,precision=stats["precision"],recall=stats["recall"],
                selected=stats["selected"],spread=spreads.get(n.split()[0],1.0)))
        from ..agents.experiment_policy import protect
        masks = {n:m.predict(x.loc[va,c]) for n,_,m,c in eligible}
        risks={n:m.threshold_audit["risk"] for n,_,m,_ in eligible if getattr(m,"threshold_audit",{}).get("risk")}
        safe=[r for r in records if r["name"] in risks and not risks[r["name"]]["at_risk"]]
        search["recall_risks"]=risks
        accepted, guard = protect(records, search["experiments"], masks,
                                  np.asarray(y.loc[va]) == opt.positive, search.get("recipes",{}), search.get("validation_lock",()))
        stable=[r for r in accepted if r in safe]
        if not stable and risks and all(r["name"] in risks for r in accepted):
            # No robust candidate. Minimise the estimated deficit before precision.
            best_lower=max(risks[r["name"]]["lower"] for r in accepted)
            stable=[r for r in accepted if risks[r["name"]]["lower"]==best_lower]
            guard["residual_risk"]=True
        priority=getattr(opt,"priority","robust")
        audit = robust_choice(stable or accepted,opt.min_recall)
        if priority!="robust":
            pool=accepted if priority=="precision" else records
            decision=max(pool,key=lambda r:business_key(r,opt))
            audit["chosen"]=decision["name"]
            guard["business_order"]=[r["name"] for r in sorted(pool,key=lambda r:business_key(r,opt),reverse=True)]
            guard["priority"]=priority
            guard["risk_advisory"]=True
            guard.pop("residual_risk",None)
        guard["risk_filter"] = [r["name"] for r in stable]
        search["promotion"] = guard
        if guard.get("reference") and audit:
            keep = audit["chosen"] == guard["reference"]
            guard["chosen"] = audit["chosen"]
            guard.update(action="keep_baseline" if keep else "promote",
                         reason="保留达标原始基线，未选用替代方案" if keep else "折外和验证配对增益均超过噪声，采用优化方案")
        if priority!="robust":
            label={"precision":"精确率优先，同分减少触达","contacts":"最少触达","profit":"净收益优先","coverage":"召回优先"}[priority]
            guard["reason"]=f"验证召回达标后按{label}选择，跨期风险单独提示"
            guard["action"]="keep_baseline" if guard.get("reference")==audit["chosen"] else "promote"
        if audit:
            audit["records"] = records
            audit["leader"] = max(records,key=lambda r:r["precision"])["name"]
        if audit:
            search["selection"] = audit
            best = next(v for v in eligible if v[0]==audit["chosen"])
    name, err, policy, cols = best
    # A constant policy is also eligible, including not acting at all.
    constant = (
        np.ones(len(va), dtype=bool)
        if constrained or opt.objective in ("accuracy", "macro_f1") and (y.loc[va] == opt.positive).mean() > 0.5
        else np.zeros(len(va), dtype=bool)
    )
    baseline = value(y.loc[va], constant, opt)
    abstain = not eligible or baseline >= 1 - err
    if constrained and eligible and getattr(opt,"priority","robust")!="robust":
        abstain=business_key(summary(y.loc[va],constant,opt),opt)>business_key(summary(y.loc[va],policy.predict(x.loc[va,cols]),opt),opt)
    if constrained and search:
        if abstain:
            search["promotion"] = {**search.get("promotion",{}),"action":"fallback","reason":"没有可行模型超过常量策略，执行降级"}
        search["stop_reason"] = search.get("stop") or {
            "experiment_limit":"达到轮次或组合预算","time_limit":"计算时间耗尽","fit_limit":"拟合预算耗尽",
            "invalid_actions":"连续无效动作","planner_timeout":"规划超时","agent_finalized":"Agent 主动结束"
        }.get(search.get("stop_code"),"实验已锁定")
    truth = y.loc[te]
    default = np.full(len(te), constant[0], dtype=bool)
    scores = policy.model.scores(x.loc[te, cols], opt.positive)
    selected = default if abstain else choose(scores, policy.threshold, opt)
    actual = summary(truth, selected, opt)
    control = summary(truth, choose(scores, 0.5, opt), opt)
    base = summary(truth, default, opt)
    if constrained:
        result["recall_constraint"] = {
            "priority":getattr(opt,"priority","robust"), "floor": opt.min_recall, "eligible": [f[0] for f in eligible],
            "validation_recall": 1.0 if abstain else summary(y.loc[va], policy.predict(x.loc[va, cols]), opt)["recall"],
            "test_met": actual["recall"] >= opt.min_recall,
            "fallback": abstain, "threshold_source": "constant" if abstain else "train_oof",
            "selected_policy": None if abstain else name,
            "risk": None if abstain else getattr(policy,"threshold_audit",{}).get("risk"),
            "threshold_audits": {n:m.threshold_audit for n,_,m,_ in finalists if hasattr(m,"threshold_audit")},
        }
    if search.get("recipes") and not search.get("batch"):
        for arm, enabled in (("plain", False), ("interaction", True)):
            candidates = [f for f in eligible if
                          (f[0].split(" ")[0][1:] in search["recipes"]) == enabled]
            if candidates:
                n, e, m, c = min(candidates, key=lambda f: f[1])
                result.setdefault("error_comparison", {})[arm] = {
                    "name": n, "validation": 1-e,
                    "test": summary(truth, m.predict(x.loc[te, c]), opt),
                }
    result.update(
        metric=METRICS[opt.objective],
        higher=True,
        comparison=[["常量策略", baseline]] + [[n, 1 - e] for n, e, _, _ in finalists],
        winner="常量策略" if abstain else name,
        validation=baseline if abstain else 1 - err,
        score=actual["value"],
        baseline=base["value"],
        selected_features=[] if abstain else cols,
        conclusion="验证集未超过常量策略，保留常量决策"
        if abstain
        else (
            "测试目标优于常量策略，需新批次复核"
            if actual["value"] > base["value"]
            else "测试目标未超过常量策略"
        ),
        diagnostic_title="测试集 · 业务目标对照",
        diagnostic=[
            ["常量策略", base["value"]],
            ["固定 0.5", control["value"]],
            ["最终策略", actual["value"]],
        ],
        decision={
            "objective": opt.objective,
            "positive": opt.positive,
            "budget": opt.budget,
            "reward": opt.reward,
            "cost": opt.cost,
            "miss": opt.miss,
            "capacity": capacity(len(te), opt),
            "candidate": name,
            "constant": bool(constant[0]) if abstain else None,
            "threshold": policy.threshold,
            "actual": actual,
            "control": control,
            "baseline": base,
        },
    )
    for batch in result["experiments"]:
        batch["used"] = any(c in result["selected_features"] for c in batch["fields"])
    if constrained:
        result["conclusion"] = (
            "没有验证达标且优于全选的候选，采用全选基线。" if abstain else "在验证集达标的候选中按精确率选模。"
        ) + ("测试召回达标。" if result["recall_constraint"]["test_met"] else "测试召回未达标，不能承诺该下限。")
    if not abstain and search.get("selection"):
        result["conclusion"] = result["conclusion"].replace("按精确率选模","优先精确率，近似并列时优先召回率和跨折稳定性")
    if not abstain:
        groups = {}
        for c in cols:
            key = (
                c.rsplit("·", 1)[0]
                if c in result["derived"] and not c.startswith("业务·")
                else c
            )
            groups.setdefault(key, []).append(c)
        sample = va[:800]
        result["importance"] = importance(
            policy,
            x.loc[sample, cols],
            y.loc[sample],
            lambda a, b: 1 - value(a, b, opt),
            groups,
        )
    result["trace"].append(
        "训练折外分数确定策略，验证集选模型，测试集对照相同预算下的固定 0.5"
    )
