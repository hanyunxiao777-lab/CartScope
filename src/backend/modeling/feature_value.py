"""Training-only paired assessment for binary tabular investigations."""

import numpy as np
from sklearn.metrics import average_precision_score


def assess(frame, labels, folds, *, slots, remaining, charge, display=str):
    from lightgbm import LGBMClassifier

    cols = list(frame)
    folds = list(folds)
    if (
        slots < 6
        or len(folds) != 3
        or len(cols) < 2
        or any(labels.loc[i].nunique() != 2 for pair in folds for i in pair)
    ):
        return {
            "status": "insufficient",
            "reason": "诊断拟合余量、字段或分折正负样本不足",
        }

    # Learn categorical vocabularies on each training fold only.
    def matrices(a, b):
        train = frame.loc[a].copy()
        valid = frame.loc[b].copy()
        import pandas as pd

        for c in cols:
            if not pd.api.types.is_numeric_dtype(train[c]):
                train[c] = pd.Categorical(train[c])
                valid[c] = pd.Categorical(valid[c], categories=train[c].cat.categories)
            else:
                train[c] = train[c].astype(float)
                valid[c] = valid[c].astype(float)
        train.columns = valid.columns = [f"x{i}" for i in range(len(cols))]
        return train, valid

    def fit(train, y):
        charge()
        return LGBMClassifier(
            n_estimators=50, num_leaves=15, random_state=42, n_jobs=1, verbosity=-1
        ).fit(train, y)

    def score(m, x, y):
        return float(average_precision_score(y, m.predict_proba(x)[:, 1]))

    rng = np.random.default_rng(42)
    values = [[] for _ in cols]
    baseline = []
    prevalence = []
    for a, b in folds:
        if remaining() <= 0:
            return {"status": "incomplete", "reason": "诊断时间预算不足"}
        u, v = matrices(a, b)
        m = fit(u, labels.loc[a])
        s = score(m, v, labels.loc[b])
        baseline.append(s)
        prevalence.append(float(labels.loc[b].mean()))
        for i, k in enumerate(v):
            if remaining() <= 0:
                return {"status": "incomplete", "reason": "诊断时间预算不足"}
            old = v[k].copy()
            v[k] = old.iloc[rng.permutation(len(old))].array
            values[i].append(s - score(m, v, labels.loc[b]))
            v[k] = old
    ranked = sorted(range(len(cols)), key=lambda i: -np.mean(values[i]))
    rows = []
    for pos, i in enumerate(ranked):
        drop = []
        if pos < (slots - 3) // 3:
            for j, (a, b) in enumerate(folds):
                if remaining() <= 0:
                    break
                u, v = matrices(a, b)
                k = u.columns[i]
                m = fit(u.drop(columns=k), labels.loc[a])
                drop.append(baseline[j] - score(m, v.drop(columns=k), labels.loc[b]))
        rows.append(
            dict(
                field=display(cols[i]),
                index=i,
                permutation=float(np.mean(values[i])),
                permutation_folds=values[i],
                drop_folds=drop,
                drop=float(np.mean(drop)) if len(drop) == 3 else None,
                wins=sum(d > 0 for d in drop),
            )
        )
    gains = np.subtract(baseline, prevalence)
    stable = bool(gains.mean() > gains.std(ddof=1) / np.sqrt(3))
    return dict(
        status="ok",
        metric="AP",
        baseline=baseline,
        prevalence=prevalence,
        mean_lift=float(gains.mean()),
        stable=stable,
        fields=rows,
        diagnosis="原始字段有可复验的排序信号，优先验证删列后损失稳定的字段。"
        if stable
        else "训练折未显示稳定排序优势，建议补充预测时可得信息。当前结论仅针对诊断模型。",
    )


def compact(audit):
    return {
        **{k: v for k, v in audit.items() if k != "fields"},
        "fields": [
            {k: r[k] for k in ("field", "permutation", "drop", "wins")}
            for r in audit.get("fields", [])[:10]
        ],
    }


def attach(agent, df, opt, x, y, tr, ledger, remaining, reserve):
    from ..modeling.competition import folds
    from ..analysis.discovery import AFTER

    if (
        not getattr(agent, "semantic", False)
        or not opt.positive
        or y.loc[tr].nunique() != 2
    ):
        return
    slots = (
        min(ledger["fit_limit"], agent.cfg.experiment_fits) - ledger["fits"] - reserve
    )
    cols = [
        c
        for i, c in enumerate(df)
        if c in x
        and i != opt.target
        and opt.roles[i] in ("类别", "数值")
        and not AFTER.search(c)
    ]

    def charge():
        ledger["fits"] += 1

    start = ledger["fits"]
    try:
        audit = assess(
            x.loc[tr, cols],
            y.loc[tr].eq(opt.positive).astype(int),
            folds(df.loc[tr], opt, tr),
            slots=slots,
            remaining=remaining,
            charge=charge,
            display=getattr(agent, "display_field", str),
        )
    except (ValueError, TypeError) as exc:
        audit = {"status": "unavailable", "reason": type(exc).__name__}
    audit["fits"] = ledger["fits"] - start
    ledger["feature_value"] = audit
    agent.emit("feature_value", compact(audit))
    return compact(audit)
