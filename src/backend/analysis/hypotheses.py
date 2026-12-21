"""Generate exploratory leads on one partition. Freeze before opening confirmation data."""

import numpy as np
import pandas as pd
from scipy import stats

from ..datasets.tables import numeric


def partition(d):
    n = int(0.65 * len(d))
    return d.iloc[:n], d.iloc[n:]


def measure(v):
    values = numeric(v)
    if values.count() == v.count():
        return values, None
    levels = sorted(v.dropna().astype(str).unique())
    if len(levels) != 2:
        raise ValueError("指标必须数值或二元")
    return v.astype("string").eq(levels[-1]).astype(float), levels[-1]


def discover(d):
    # Cap the work on wide tables; expose no category labels to the planner.
    sample = d.sample(min(4000, len(d)), random_state=52)
    cols = list(sample.columns[:48])
    ys = {}
    groups = {}
    leads = []
    for col in cols:
        v = sample[col]
        if 2 <= v.nunique() <= 24:
            groups[col] = v
        try:
            y, _level = measure(v)
        except ValueError:
            continue
        if y.nunique() < 2 or y.count() < 30:
            continue
        if y.is_monotonic_increasing and y.nunique() == len(y):
            continue
        ys[col] = y
    frame = pd.DataFrame(ys, index=sample.index)
    corr = frame.corr(method="spearman", min_periods=30)
    for i, x in enumerate(corr):
        for y in list(corr)[i + 1 :]:
            r = corr.at[x, y]
            if (
                not np.isfinite(r)
                or abs(r) > 0.995
                or min(frame[x].nunique(), frame[y].nunique()) <= 2
            ):
                continue
            leads.append({"kind": "rank", "x": x, "y": y, "strength": round(abs(r), 3)})
    for x, g in groups.items():
        by = frame.groupby(g)
        means = by.mean().where(by.count() >= 10)
        score = (means.max() - means.min()) / frame.std()
        for y, val in score.dropna().items():
            if (
                x == y
                or frame[y].nunique() == 2
                and means[y].dropna().isin([0, 1]).all()
            ):
                continue
            leads.append(
                {"kind": "gap", "x": x, "y": y, "strength": round(float(val), 3)}
            )
    pool = []
    for kind in ("gap", "rank"):
        subset = sorted(
            (a for a in leads if a["kind"] == kind), key=lambda a: -a["strength"]
        )
        for y in dict.fromkeys(a["y"] for a in subset):
            pool.extend([a for a in subset if a["y"] == y][:2])
    return pool[:50]


def freeze(d, x, y, kind):
    if x == y:
        raise ValueError("需要两个不同字段")
    v, level = measure(d[y])
    spec = {"x": x, "y": y, "kind": kind, "level": level}
    if level is not None:
        spec["levels"] = sorted(d[y].dropna().astype(str).unique().tolist())
    if kind == "gap":
        if not 2 <= d[x].nunique() <= 32:
            raise ValueError("分组基数不适用")
        by = v.groupby(d[x].astype("string"))
        m = by.mean()[by.count() >= 10].sort_values()
        if len(m) < 2 or m.iloc[0] == m.iloc[-1]:
            raise ValueError("至少两组有差异且各有十条有效记录")
        spec["groups"] = [str(m.index[-1]), str(m.index[0])]
    return spec


def estimate(d, s):
    g = d[s["x"]]
    y = d[s["y"]]
    if s["level"] is not None:
        if not y.dropna().astype(str).isin(s["levels"]).all():
            raise ValueError("二元指标出现新取值")
        y = y.astype("string").eq(s["level"]).astype(float)
    else:
        y = numeric(y)
    y = y.reset_index(drop=True)
    g = g.reset_index(drop=True)
    result = {}
    if s["kind"] == "gap":
        masks = [
            g.astype("string").eq(k).fillna(False) & y.notna() for k in s["groups"]
        ]
        ns = [int(m.sum()) for m in masks]
        if min(ns) < 10:
            raise ValueError("指定组缺失或样本不足")
        means = [float(y[m].mean()) for m in masks]
        value = means[0] - means[1]
        influence = sum(
            sign * (y - mu).where(m, 0.0) / n
            for sign, mu, m, n in zip([1, -1], means, masks, ns)
        )
        scale = np.sqrt(np.mean([y[m].var() for m in masks]))
        if not scale > 0:
            raise ValueError("组内无变化，可能由定义直接决定")
        result.update(counts=ns, means=means, n=sum(ns), standard=float(value / scale))
    else:
        x = numeric(g)
        good = x.notna() & y.notna()
        n = int(good.sum())
        if n < 30:
            raise ValueError("有效样本不足")

        def ranks(v):
            r = v[good].rank()
            return (r - r.mean()) / r.std(ddof=0)

        a, b = ranks(x), ranks(y)
        value = float((a * b).mean())
        influence = ((a * b - value * (a * a + b * b) / 2) / n).reindex(
            y.index, fill_value=0
        )
        result.update(n=n, standard=value)
    # Bartlett-weighted long-run variance; row order is retained, not a guarantee of independence.
    v = influence.to_numpy(float)
    lags = min(14, int(np.sqrt(len(v))))
    variance = v @ v + 2 * sum(
        (1 - j / (lags + 1)) * (v[j:] @ v[:-j]) for j in range(1, lags + 1)
    )
    if not np.isfinite(variance) or variance <= 1e-24:
        raise ValueError("无法估算不确定性")
    se = float(np.sqrt(variance))
    result.update(
        effect=float(value),
        p=float(2 * stats.norm.sf(abs(value / se))),
        ci95=[float(value - 1.96 * se), float(value + 1.96 * se)],
    )
    return result


def confirm(nodes, test):
    candidates = []
    for n in nodes:
        r = n["result"]
        if "spec" not in r:
            continue
        try:
            r["check"] = estimate(test, r["spec"])
            candidates.append(r)
        except (KeyError, ValueError) as e:
            r.update(verdict="无法复核", issue=str(e))
    prev = 0
    total = sum("spec" in n["result"] for n in nodes)
    for i, r in enumerate(sorted(candidates, key=lambda r: r["check"]["p"])):
        b = r["check"]
        a = r["initial"]
        prev = max(prev, min(1.0, b["p"] * (total - i)))
        b["holm"] = prev
        r["verdict"] = (
            "方向反转"
            if a["effect"] * b["effect"] <= 0
            else "证据不足"
            if prev > 0.05 or a["p"] > 0.05
            else "同向复现"
        )
        r["points"] = [["探索", a["effect"]], ["留出", b["effect"]]]
    return candidates


def sensitivity(d, s, control):
    if not control or control in (s["x"], s["y"]) or control not in d:
        return None
    g = d[control]
    if g.nunique() > 12:
        values = numeric(g)
        if values.nunique() < 4:
            return []
        g = pd.qcut(values, 4, duplicates="drop")
    effects = []
    for _, part in d.groupby(g, observed=True):
        try:
            effects.append(estimate(part, s)["effect"])
        except ValueError:
            continue
    return effects


def describe(r):
    s = r["spec"]
    a = r["initial"]
    b = r.get("check")
    y = s["y"] + (f"={s['level']} 占比" if s["level"] is not None else "")
    title = (
        f"{s['x']} 与 {y} 的秩相关"
        if s["kind"] == "rank"
        else f"{s['x']} 分组（{' 减 '.join(s['groups'])}）的 {y} 均值差"
    )
    if not b:
        return f"{title} · 留出样本不足"
    text = f"{title} · 探索 {a['effect']:.3g}，留出 {b['effect']:.3g}，近似 95% 区间 [{b['ci95'][0]:.3g}, {b['ci95'][1]:.3g}]，校正 p={b['holm']:.3g}"
    if "sensitivity" in r:
        z = r["sensitivity"]
        text += (
            f"。按 {r['control']} 分层后有 {sum(v * b['effect'] > 0 for v in z)}/{len(z)} 个有效层同向"
            if z
            else "。分层样本不足"
        )
    return text


def explore_open(
    d, ask, question, limit, emit, grain, workflow=None, external=False, memory=None, team=None
):
    from ..analysis.explore import Step, profile, reusable

    train, test = (d, None) if external else partition(d)
    if len(train) < 30:
        raise ValueError("开放验证至少需要30条探索样本，请改用描述统计")
    leads = discover(train)
    nodes = []
    seen = set()
    calls = 0 if workflow else 1
    stop = "预算耗尽"
    format_issue = ""
    snapshot = profile(train)
    emit("plan", {"reason": f"探索区 {len(train)} 行，候选关系 {len(leads)} 条"})
    from ..agents.harness import ExecutionLoop
    for _ in ExecutionLoop.exploration(team, limit, nodes, workflow, spent=1):
        if workflow:
            actions = workflow
        else:
            calls += 1
            history = [
                {
                    "step": n["step"],
                    "id": n["id"],
                    "feedback": n["result"].get("initial", n["result"].get("issue")),
                }
                for n in nodes
            ]
            try:
                actions = ask(
                    {
                        "question": question,
                        "phase": "hypotheses",
                        "profile": snapshot,
                        "candidates": leads,
                        "history": history,
                        "remaining": limit - len(nodes),
                        "format_issue": format_issue,
                        "confirmed": (memory or {}).get("confirmed", ""),
                    }
                )["steps"][:3]
            except (ValueError, KeyError, TypeError):
                actions = []
            if not isinstance(actions, list) or not actions:
                format_issue = (
                    "请仅返回一个合法JSON对象，steps中先写一个最有价值的假设。"
                )
                emit("replan", {"reason": format_issue})
                continue
            format_issue = ""
        done = False
        for raw in actions:
            if len(nodes) >= limit:
                break
            i = len(nodes) + 1
            node = {
                "id": i,
                "closed": False,
                "status": "rejected",
                "step": {"op": "invalid", "why": "参数无效", "parent": 0},
            }
            try:
                a = Step.model_validate(raw)
                if a.op == "finish":
                    done = True
                    stop = "已锁定，开始留出验证"
                    break
                if a.op not in ("gap", "rank") or not a.alternative or not a.falsifier:
                    raise ValueError("需用gap或rank，并说明alternative与falsifier")
                if a.control and (a.control not in train or a.control in (a.x, a.y)):
                    raise ValueError("分层字段须为另一有效字段")
                if a.parent >= i or a.parent and nodes[a.parent - 1]["status"] != "ok":
                    raise ValueError("引用无效")
                node["step"] = a.model_dump(exclude_defaults=True) | {
                    "parent": a.parent
                }
                key = (
                    a.op,
                    tuple(sorted([a.x, a.y])) if a.op == "rank" else (a.x, a.y),
                )
                if key in seen:
                    raise ValueError("已验证，请选另一假设或结束")
                seen.add(key)
                spec = freeze(train, a.x, a.y, a.op)
                initial = team.execute(a.op, lambda: estimate(train, spec), arguments=raw, replay=bool(workflow)) if team else estimate(train, spec)
                node.update(
                    status="ok",
                    result={
                        "method": "Spearman" if a.op == "rank" else "两组均值差",
                        "spec": spec,
                        "initial": initial,
                        "control": a.control,
                    },
                )
            except (ValueError, KeyError, TypeError) as exc:
                node["result"] = {
                    "issue": str(exc)[:90]
                    if type(exc) is ValueError
                    else "字段或提案结构无效"
                }
            nodes.append(node)
            if team:
                team.observe_node(node)
            emit("tool", {"tool": node["step"]["op"], "reason": node["step"]["why"]})
        if done:
            break
    findings = []
    if test is not None:
        if team:
            team.job = None
            team.execute('confirm', lambda: confirm(nodes, test), replay=True)
        else:
            confirm(nodes, test)
        for n in nodes:
            r = n["result"]
            if "spec" not in r:
                continue
            extra = sensitivity(test, r["spec"], r["control"])
            if extra is not None:
                r["sensitivity"] = extra
                if (
                    r["verdict"] == "同向复现"
                    and len(extra) >= 2
                    and any(v * r["check"]["effect"] <= 0 for v in extra)
                ):
                    r["verdict"] = "分层方向不一致"
            if r["verdict"] == "同向复现":
                if abs(r["check"]["standard"]) < (
                    0.2 if r["spec"]["kind"] == "gap" else 0.1
                ):
                    r["verdict"] = "可复现但效应较小"
                elif extra is not None and len(extra) < 2:
                    r["verdict"] = "总体复现，分层证据不足"
            findings.append(
                {"ref": n["id"], "text": r["verdict"] + " · " + describe(r)}
            )
        findings.sort(key=lambda v: v["text"].startswith("同向复现"), reverse=True)
    if not any(n["status"] == "ok" for n in nodes):
        raise ValueError("未形成可检验的假设，请检查样本或字段")
    return {
        "task": "explore",
        "profile": snapshot,
        "grain": grain,
        "nodes": nodes,
        "stop": stop,
        "calls": calls,
        "findings": findings,
        "workflow": reusable(nodes),
        "discovery": {
            "train": len(train),
            "holdout": 0 if external else len(test),
            "candidates": len(leads),
        },
    }
