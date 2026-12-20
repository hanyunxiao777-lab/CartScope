"""Optional, fixed ranking and stacking candidates for binary business decisions."""

import numpy as np
import pandas as pd
from scipy.special import expit
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from ..modeling.adaptive import engineer, preprocessor
from ..modeling.competition import Predictor, before_fit, folds
from ..modeling.decision import Policy, fit_threshold, value

BASE = {
    "XGBoost": (2, True),
    "LightGBM": (0, False),
    "CatBoost": (0, False),
    "极端随机树": (0, True),
    "线性": (0, False),
}
RANK = ("LambdaRank", "Pairwise")
FAILURES = (ImportError, RuntimeError, ValueError, TypeError)


class RankModel:
    def __init__(self, name, z, kinds, y, group):
        from lightgbm import LGBMRanker
        from xgboost import XGBRanker

        if group is None:
            codes = np.random.default_rng(42).permutation(len(y)) // 128
        else:
            codes = pd.factorize(group)[0]
        order = np.argsort(codes, kind="stable")
        sizes = np.unique(codes, return_counts=True)[1]
        hits = np.add.reduceat(y[order], np.r_[0, sizes.cumsum()[:-1]])
        if not ((hits > 0) & (hits < sizes)).any():
            raise ValueError("批次内没有可比较的正负样本")
        self.prep = preprocessor(list(z), kinds)
        data = self.prep.fit_transform(z)
        self.light = name == "LambdaRank"
        if self.light:
            model = LGBMRanker(
                objective="lambdarank",
                n_estimators=90,
                num_leaves=15,
                learning_rate=0.05,
                lambdarank_truncation_level=max(1, len(y) // 50),
                random_state=42,
                n_jobs=1,
                verbosity=-1,
            )
        else:
            model = XGBRanker(
                objective="rank:pairwise",
                n_estimators=90,
                max_depth=4,
                learning_rate=0.06,
                tree_method="hist",
                n_jobs=1,
                random_state=42,
            )
        before_fit()
        model.fit(data[order], y[order], group=sizes)
        self.model = model.booster_ if self.light else model

    def margin(self, x):
        data = self.prep.transform(x)
        return (
            self.model.predict(data, num_threads=1)
            if self.light
            else self.model.predict(data)
        )

    def scores(self, x, positive):
        # Monotone score for the policy interface, not a calibrated probability.
        return expit(self.margin(x).astype(float))


def matrix(models, x, positive):
    return pd.DataFrame(
        {
            name: model.margin(x) if name in RANK else model.scores(x, positive)
            for name, model in models.items()
        },
        index=x.index,
    )


class Stack:
    def __init__(self, models, oof, labels):
        self.models = models
        self.head = make_pipeline(StandardScaler(), LogisticRegression(max_iter=500))
        before_fit()
        self.head.fit(oof[list(models)], labels)

    def scores(self, x, positive):
        return self.head.predict_proba(matrix(self.models, x, positive))[:, 1]


def extend(df, opt, x, kinds, y, tr, va, data, result):
    stacking = opt.strategy in ("stack", "both")
    ranking = opt.strategy in ("rank", "both")
    group = None if opt.rank_group < 0 else df.iloc[:, opt.rank_group]
    audit = result["advanced"] = {
        "strategy": opt.strategy,
        "candidates": [],
        "skipped": [],
        "group": (
            str(group.name)
            if group is not None
            else "模拟批次 · 固定种子，每组最多 128 条"
        )
        if ranking
        else None,
    }
    skipped = audit["skipped"]

    def fit(train, z, types):
        models = {}
        if stacking:
            for name, (level, balanced) in BASE.items():
                try:
                    models[name] = Predictor(
                        name, True, level, z.loc[train], y.loc[train], types, balanced
                    )
                except FAILURES:
                    continue
        if ranking:
            for name in RANK:
                try:
                    models[name] = RankModel(
                        name,
                        z.loc[train],
                        types,
                        y.loc[train].eq(opt.positive).to_numpy(dtype=int),
                        None if group is None else group.loc[train],
                    )
                except FAILURES:
                    continue
        return models

    def fit_heads(models, oof):
        heads = {}
        if not stacking or oof.empty or y.loc[oof.index].nunique() != 2:
            return heads
        base = [n for n in BASE if n in models and n in oof and oof[n].notna().all()]
        ranks = [n for n in RANK if n in models and n in oof and oof[n].notna().all()]
        if len(base) < 2:
            return heads
        for name, cols in [("Stacking", base), ("Ranking + Stacking", base + ranks)]:
            if name != "Stacking" and not ranks:
                continue
            heads[name] = Stack(
                {k: models[k] for k in cols}, oof, y.loc[oof.index].eq(opt.positive)
            )
        return heads

    def nested(train):
        inner = []
        for a, b in folds(df, opt, train):
            if len(a) < 20 or y.loc[a].nunique() != 2:
                continue
            z, types, *_ = engineer(df, opt, a, y, "classification")
            inner.append(matrix(fit(a, z, types), z.loc[b], opt.positive))
        return pd.concat(inner) if inner else pd.DataFrame()

    frames = []
    for train, valid, z, types, _ in data:
        models = fit(train, z, types)
        frame = matrix(models, z.loc[valid], opt.positive)
        if stacking and opt.objective != "recall":
            # No outer validation label can enter the inner base fits or the head.
            for name, head in fit_heads(models, nested(train)).items():
                frame[name] = head.scores(z.loc[valid], opt.positive)
        frames.append(frame)
    oof = pd.concat(frames)
    audit["meta_rows"] = len(oof) if stacking else 0
    full = fit(tr, x, kinds)
    candidates = {n: full[n] for n in RANK if n in full}
    candidates.update(fit_heads(full, oof))
    requested = (list(RANK) if ranking else []) + (["Stacking"] if stacking else [])
    if stacking and ranking:
        requested.append("Ranking + Stacking")
    finalists = []
    for name in requested:
        model = candidates.get(name)
        needs_oof = opt.objective != "recall" or name in RANK
        if model is None or (needs_oof and (name not in oof or oof[name].isna().any())):
            skipped.append(name + " · 折内样本、批次正负对或可用模型不足")
            continue
        labels = y.loc[oof.index].to_numpy()
        scores = None
        if needs_oof:
            scores = oof[name].to_numpy(dtype=float)
            if name in RANK:
                scores = expit(scores)
        threshold = (
            0.0 if opt.objective == "recall" else fit_threshold(labels, scores, opt)
        )
        policy = Policy(model, threshold, opt)
        if opt.objective == "pareto":
            policy.oof = labels, scores
        val = value(y.loc[va], policy.predict(x.loc[va]), opt)
        audit["candidates"].append(
            {
                "name": name,
                "validation": val,
                "threshold": threshold,
                "inputs": list(model.models) if isinstance(model, Stack) else [],
            }
        )
        finalists.append((name, 1 - val, policy, list(x)))
    result["trace"].append(
        f"扩展候选 {len(finalists)} 个，按相同验证目标与基础模型比较"
    )
    return finalists
