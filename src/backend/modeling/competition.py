"""Local, bounded model competition. No access to holdout labels."""

import warnings
from contextvars import ContextVar

from inspect import signature

import numpy as np
import pandas as pd
from sklearn.ensemble import ExtraTreesClassifier, ExtraTreesRegressor
from sklearn.linear_model import LogisticRegression, Ridge
from sklearn.model_selection import GroupKFold, TimeSeriesSplit
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import LabelEncoder
from sklearn.utils.class_weight import compute_sample_weight

from ..modeling.decision import reserve_threshold, restore_threshold, METRICS, Policy, choose, fit_threshold, value
from ..analysis.discovery import AFTER
from ..datasets.tables import dates


fit_guard = ContextVar("fit_guard", default=None)


def before_fit():
    guard = fit_guard.get()
    if guard is not None:
        guard()


def folds(df, opt, tr):
    if opt.time >= 0:
        days = dates(df.iloc[:, opt.time].loc[tr]).dt.floor("D")
        distinct = days.sort_values().unique()
        if len(distinct) < 4:
            return
        for train, valid in TimeSeriesSplit(n_splits=3).split(distinct):
            yield (
                days.index[days.isin(distinct[train])],
                days.index[days.isin(distinct[valid])],
            )
    else:
        cols = [
            c
            for i, c in enumerate(df)
            if i != opt.target and opt.roles[i] != "忽略" and not AFTER.search(c)
        ]
        groups = (
            df.iloc[:, opt.entity]
            if opt.entity >= 0
            else pd.util.hash_pandas_object(df[cols], index=False)
        ).loc[tr]
        if groups.nunique() < 3:
            return
        for train, valid in GroupKFold(3).split(tr, groups=groups):
            yield tr[train], tr[valid]


def estimator(family, cls, level):
    if family == "线性":
        return (
            LogisticRegression(
                **(
                    {"alpha": [1, 10, 0.1][level]}
                    if "alpha" in signature(LogisticRegression).parameters
                    else {"C": [1, 0.1, 10][level]}
                ),
                max_iter=500,
                random_state=42,
            )
            if cls
            else Ridge(alpha=[1, 10, 0.1][level], solver="lsqr")
        )
    depth = [5, 3, 7][level]
    if family == "极端随机树":
        model = ExtraTreesClassifier if cls else ExtraTreesRegressor
        return model(
            n_estimators=50,
            min_samples_leaf=5,
            max_depth=[10, 6, 14][level],
            random_state=42,
            n_jobs=1,
        )
    if family == "CatBoost":
        from catboost import CatBoostClassifier, CatBoostRegressor

        model = CatBoostClassifier if cls else CatBoostRegressor
        return model(
            iterations=70,
            depth=depth,
            learning_rate=0.09,
            random_seed=42,
            thread_count=1,
            allow_writing_files=False,
            verbose=False,
        )
    common = {
        "n_estimators": 70,
        "max_depth": depth,
        "learning_rate": 0.09,
        "random_state": 42,
        "n_jobs": 1,
    }
    if family == "XGBoost":
        from xgboost import XGBClassifier, XGBRegressor

        return (XGBClassifier if cls else XGBRegressor)(tree_method="hist", **common)
    from lightgbm import LGBMClassifier, LGBMRegressor

    return (LGBMClassifier if cls else LGBMRegressor)(
        num_leaves=min(31, 2**depth), verbosity=-1, **common
    )


class Predictor:
    def __init__(self, family, cls, level, x, y, kinds, balanced):
        from ..modeling.adaptive import preprocessor

        self.encoder = LabelEncoder() if cls else None
        target = self.encoder.fit_transform(y) if cls else y.to_numpy(dtype=float)
        self.model = make_pipeline(
            preprocessor(list(x), kinds), estimator(family, cls, level)
        )
        params = {}
        if balanced:
            params[self.model.steps[-1][0] + "__sample_weight"] = compute_sample_weight(
                "balanced", target
            )
        before_fit()
        self.model.fit(x, target, **params)

    def scores(self, x, positive):
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore", message="X does not have valid feature names, but LGBM.*"
            )
            return np.asarray(self.model.predict_proba(x))[
                :, self.encoder.transform([positive])[0]
            ]

    def predict(self, x):
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore", message="X does not have valid feature names, but LGBM.*"
            )
            out = np.asarray(self.model.predict(x)).ravel()
        return self.encoder.inverse_transform(out.astype(int)) if self.encoder else out


def compete(
    df,
    opt,
    task,
    x,
    kinds,
    batches,
    y,
    tr,
    va,
    loss,
    result,
    *,
    recipes=(),
    fixed_balance=None,
    family_only=None,
    business_features=True,
    tune=True,
):
    from ..modeling.adaptive import engineer

    cls = task == "classification"
    labels = set(y.loc[tr]) if cls else None
    data = []
    for train, valid in folds(df, opt, tr):
        if (
            len(train) < 20
            or len(valid) < 5
            or (cls and any(set(y.loc[i]) != labels for i in (train, valid)))
        ):
            continue
        # Preserve rolling history; only use training rows to estimate cutoffs.
        z, types, _, _, groups = engineer(df, opt, train, y, task)
        if recipes:
            from ..modeling.error_analysis import apply
            if any(r[k] not in z for r in recipes for k in ("left","right")):
                return []
            apply(z, types, recipes)
        data.append((train, valid, z, types, groups))
    if len(data) != 3:
        result["trace"].append("三个训练折无法完整覆盖类别或样本不足，改用快速模式")
        return []

    def base(z, groups):
        extra = {c for b in groups for c in b["fields"]}
        return [c for c in z if c not in extra]

    original = base(x, batches)
    if not original or any(not base(z, g) for _, _, z, _, g in data):
        result["trace"].append("缺少可对照的基础字段，改用快速模式")
        return []
    audit = result["competition"] = []
    trials = []

    def score(errors):
        avg = float(np.mean(errors))
        return 1 - avg if cls else avg

    business = opt.objective in METRICS
    reserves = {}
    thresholds = {}
    alternatives = {}
    predictions = {}
    weighting = {}

    def cv_for_family(family, fields, level=0):
        errors = []
        oof = []
        for train, valid, z, types, groups in data:
            cols = base(z, groups) + fields
            if not cols:
                raise ValueError("empty fold")
            model = Predictor(
                family,
                cls,
                level,
                z.loc[train, cols],
                y.loc[train],
                types,
                weighting[family],
            )
            if business:
                oof.append(
                    (
                        y.loc[valid].to_numpy(),
                        model.scores(z.loc[valid, cols], opt.positive),
                    )
                )
            else:
                errors.append(loss(y.loc[valid], model.predict(z.loc[valid, cols])))
        if business:
            truth, scores = map(np.concatenate, zip(*oof))
            if opt.objective == "pareto":
                predictions[family, tuple(fields), level, weighting[family]] = (
                    truth,
                    scores,
                )
            if opt.objective == "macro_f1":
                alternatives[family, tuple(fields), level, weighting[family]] = fit_threshold(
                    truth, scores, opt.model_copy(update={"objective": "accuracy"})
                )
            threshold = fit_threshold(truth, scores, opt)
            reserves[family, tuple(fields), level, weighting[family]] = reserve_threshold(truth, scores, opt, oof)
            thresholds[family, tuple(fields), level, weighting[family]] = threshold
            errors = [1 - value(a, choose(b, threshold, opt), opt) for a, b in oof]
        return np.asarray(errors)

    families = (
        [family_only]
        if family_only
        else ["线性", "极端随机树", "XGBoost", "LightGBM", "CatBoost"]
    )
    for family in families:
        record = {"family": family, "groups": [], "tuning": []}
        audit.append(record)
        try:
            chosen = []
            weighting[family] = bool(fixed_balance)
            current = cv_for_family(family, chosen)
            if fixed_balance is not None:
                record["balanced"] = fixed_balance
            if cls and fixed_balance is None:
                weighting[family] = True
                weighted = cv_for_family(family, chosen)
                record.update(unweighted=score(current), weighted=score(weighted))
                weighting[family] = bool(
                    weighted.mean() < current.mean() and (weighted < current).sum() >= 2
                )
                record["balanced"] = weighting[family]
                if weighting[family]:
                    current = weighted
            record["base"] = score(current)
            for batch in batches if business_features else []:
                fields = batch["fields"]
                item = {"label": batch["label"], "kept": False}
                record["groups"].append(item)
                if not fields or not all(
                    set(fields) <= {c for b in g for c in b["fields"]}
                    for _, _, _, _, g in data
                ):
                    item["reason"] = "各折有效特征不一致"
                    continue
                candidate = cv_for_family(family, chosen + fields)
                gains = current - candidate
                keep = bool(
                    (gains > 0).sum() >= 2
                    and gains.mean()
                    > max(1e-10, 0.001 if cls else 0.005 * current.mean())
                )
                item.update(
                    kept=keep,
                    gains=gains.tolist(),
                    before=score(current),
                    after=score(candidate),
                    reason="保留" if keep else "跨折改善不足",
                )
                if keep:
                    current = candidate
                    chosen.extend(fields)
            # Reverse ablation detects groups made redundant by later additions.
            if sum(g["kept"] for g in record["groups"]) > 1:
                for item, batch in reversed(
                    list(zip(record["groups"], batches, strict=True))
                ):
                    if not item["kept"]:
                        continue
                    reduced = [c for c in chosen if c not in batch["fields"]]
                    without = cv_for_family(family, reduced)
                    effects = without - current
                    item["ablation"] = effects.tolist()
                    if (effects > 0).sum() < 2 or effects.mean() <= max(
                        1e-10, 0.001 if cls else 0.005 * without.mean()
                    ):
                        item.update(kept=False, reason="反向消融未通过")
                        chosen, current = reduced, without
            record.update(fields=chosen, cv=score(current))
            trials.append((family, float(current.mean()), chosen, current, record))
        except ImportError:
            record["error"] = "依赖不可用，已跳过"
        except (ValueError, TypeError, RuntimeError) as exc:
            record["error"] = "训练失败 · " + type(exc).__name__
    if not trials:
        result["trace"].append("深度候选均不可用，回退快速模式")
        return []
    finalists = []
    for rank, (family, _, fields, current, record) in enumerate(
        sorted(trials, key=lambda v: v[1])
    ):
        level = 0
        if tune and rank < 2:
            for i, label in [(1, "强约束"), (2, "弱约束")]:
                try:
                    candidate = cv_for_family(family, fields, i)
                except (ValueError, TypeError, RuntimeError) as exc:
                    record["tuning"].append(
                        {"label": label, "error": type(exc).__name__}
                    )
                    continue
                record["tuning"].append({"label": label, "score": score(candidate)})
                if (
                    candidate.mean() < current.mean()
                    and (candidate < current).sum() >= 2
                ):
                    level, current = i, candidate
        setting = ["默认", "强约束", "弱约束"][level]
        parameter = {
            "线性": ("C", [1, 0.1, 10]) if cls else ("alpha", [1, 10, 0.1]),
            "极端随机树": ("max_depth", [10, 6, 14]),
            "CatBoost": ("depth", [5, 3, 7]),
        }.get(family, ("max_depth", [5, 3, 7]))
        record.update(
            setting=setting,
            final_cv=score(current),
            fold_scores=[score([v]) for v in current],
            parameter=f"{parameter[0]}={parameter[1][level]}",
        )
        cols = original + fields
        try:
            model = Predictor(
                family, cls, level, x.loc[tr, cols], y.loc[tr], kinds, weighting[family]
            )
            if business:
                threshold = thresholds[family, tuple(fields), level, weighting[family]]
                model = Policy(model, threshold, opt)
                if opt.objective == "macro_f1":
                    model.accuracy_threshold = alternatives[family, tuple(fields), level, weighting[family]]
                if opt.objective == "pareto":
                    model.oof = predictions[
                        family, tuple(fields), level, weighting[family]
                    ]
                restore_threshold(model, reserves[family, tuple(fields), level, weighting[family]], x.loc[va, cols], y.loc[va])
                record["threshold"] = model.threshold
                err = 1 - value(y.loc[va], model.predict(x.loc[va, cols]), opt)
            else:
                err = loss(y.loc[va], model.predict(x.loc[va, cols]))
        except (ValueError, TypeError, RuntimeError) as exc:
            record["error"] = "复训失败 · " + type(exc).__name__
            continue
        record["validation"] = score([err])
        finalists.append((family + " · " + setting, err, model, cols))
    if not finalists:
        result["trace"].append("复训失败，改用快速模式")
        return []
    result["trace"].append(
        f"训练集三折筛选业务特征，前两名尝试两档参数，{len(finalists)} 个模型参加独立验证"
    )
    if opt.strategy != "off":
        from ..modeling.rank_stack import extend

        finalists.extend(extend(df, opt, x, kinds, y, tr, va, data, result))
    return finalists
