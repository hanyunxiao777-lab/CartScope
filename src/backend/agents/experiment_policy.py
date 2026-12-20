"""Evidence for search and promotion. No test partition or model access."""

import numpy as np


def paired_gain(scores, reference):
    if not scores or not reference or len(scores) != len(reference) or len(scores) < 2:
        return None
    delta = np.subtract(scores, reference)
    if not np.isfinite(delta).all():
        return None
    gain = float(delta.mean())
    se = float(delta.std(ddof=1) / np.sqrt(len(delta)))
    return dict(gain=gain, se=se, lower=gain - se, upper=gain + se)


def progress(trials, pending):
    """One standard error is a practical noise scale, not a confidence bound."""
    if not trials:
        return dict(action="explore", reason="尚无新增特征对照，先验证可检验的业务假设")
    best = max(trials, key=lambda g: g["stability"]["score"])
    lower = best["stability"]["score"]
    upper = max(g["stability"]["score"] + 2 * g["stability"]["se"] for g in trials)
    if pending:
        action, reason = "verify", "先完成用户要求的消融，验证贡献后再决定是否扩展"
    elif upper <= 0:
        action, reason = (
            "stop",
            "已试方案的平均配对增益加一个标准误均不为正，停止当前搜索",
        )
    elif lower > 0:
        action, reason = "refine", "存在超过折间噪声的增益，仅在有新假设时继续"
    else:
        action, reason = (
            "reconsider",
            "收益仍在折间波动范围内，若没有独立的新假设则停止",
        )
    return dict(
        action=action,
        reason=reason,
        leader=best["id"],
        best_lower=lower,
        best_upper=upper,
    )


def sequential(rows, maximize):
    valid = [
        r
        for r in rows
        if r.get("status") == "ok" and r.get("constraint", {}).get("met", True)
    ]
    if not valid:
        return dict(action="recover", reason="尚无可行方案，优先解决约束或训练失败")
    sign = 1 if maximize else -1
    base = valid[0]
    leader = max(valid, key=lambda r: sign * r["validation"])
    gain = sign * (leader["validation"] - base["validation"])
    action = "explore" if len(valid) == 1 else "refine" if gain > 0 else "reconsider"
    return dict(
        action=action,
        reference=base["id"],
        leader=leader["id"],
        gain=gain,
        feasible=len(valid),
        reason="仅当有独立新假设时继续，约束未满足的实验不算改进",
    )


def protect(records, rows, masks, truth, recipes, locked=()):
    """Compare validation precision on the same rows; no raw masks leave this call."""
    by_id = {r["id"]: r for r in rows}

    def row(r):
        token = r["name"].split()[0].removeprefix("E")
        return by_id.get(int(token), {}) if token.isdigit() else {}

    def raw(r):
        e = row(r)
        return (
            e.get("features") == "base"
            and not e.get("tune")
            and e.get("extension", "off") == "off"
            and not e.get("interactions")
            and str(e.get("id")) not in recipes
        )

    bases = [r for r in records if raw(r)]
    if not bases:
        return records, dict(
            action="no_feasible_baseline",
            reason="没有满足召回下限的原始基线，仅比较可行方案",
        )

    # Original experiment order defines the reference, not validation performance.
    def priority(r):
        i = row(r)["id"]
        return locked[i - 1] if locked else i

    base = min(bases, key=priority)

    def influence(r):
        return masks[r["name"]] * (truth - r["precision"]) / r["selected"]

    accepted = [base]
    checks = []
    for r in records:
        if r is base:
            continue
        gain = r["precision"] - base["precision"]
        noise = float(np.linalg.norm(influence(r) - influence(base)))
        cv = paired_gain(row(r).get("fold_scores"), row(base).get("fold_scores"))
        control = by_id.get(row(r).get("based_on"), {})
        feature_cv = paired_gain(row(r).get("fold_scores"), control.get("fold_scores"))
        reasons = []
        if gain <= max(noise, 1 / base["selected"], 1 / r["selected"]):
            reasons.append("验证精确率增益未超过配对噪声或单个命中的影响")
        if not cv or cv["lower"] <= 0:
            reasons.append("相对可行基线的折外增益不稳定")
        if feature_cv and feature_cv["lower"] <= 0:
            reasons.append("相对直接对照的特征增益不稳定")
        direct = next(
            (b for b in bases if row(b).get("id") == row(r).get("based_on")), None
        )
        direct_check = None
        if direct is not None and direct is not base:
            diff = r["precision"] - direct["precision"]
            uncertainty = float(np.linalg.norm(influence(r) - influence(direct)))
            direct_check = dict(name=direct["name"], gain=diff, noise=uncertainty)
            if diff <= max(uncertainty, 1 / direct["selected"], 1 / r["selected"]):
                reasons.append("验证集未证实相对直接基线的额外收益")
        if not reasons:
            accepted.append(r)
        checks.append(
            dict(
                candidate=r["name"],
                gain=gain,
                noise=noise,
                cv=cv,
                feature_cv=feature_cv,
                direct=direct_check,
                passed=not reasons,
                reasons=reasons,
            )
        )
    return accepted, dict(reference=base["name"], checks=checks)
