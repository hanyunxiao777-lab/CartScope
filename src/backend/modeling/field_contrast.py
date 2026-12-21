"""Paired validation on original numeric features only, with a fixed estimator."""
import numpy as np
import pandas as pd
from sklearn.ensemble import ExtraTreesClassifier, ExtraTreesRegressor
from sklearn.impute import SimpleImputer
from sklearn.metrics import f1_score, mean_squared_error
from sklearn.pipeline import make_pipeline

from ..analysis.discovery import AFTER, PRIVATE, SENSITIVE
from .adaptive import numeric


def compare(frame, opt, task, fields, partitions):
    (train, valid, _), split = partitions
    available = [c for i, c in enumerate(frame)
                 if i not in (opt.target, opt.entity, opt.time, opt.history)
                 and opt.roles[i] in ("数值", "金额")
                 and not (AFTER.search(c) or PRIVATE.search(c) or SENSITIVE.search(c))]
    selected = []
    for field in dict.fromkeys(fields):
        matches = [c for c in available if c.endswith(field)]
        if not field or len(matches) != 1 or matches[0] in selected:
            return {"missing_or_ambiguous": field}
        selected.append(matches[0])
    base = [c for c in available if c not in selected]
    if not base or not selected:
        return {"error": "缺少基线或候选数值列"}
    x = pd.DataFrame({c: numeric(frame[c]) for c in available})
    if x.loc[train].isna().all().any():
        return {"error": "训练分区存在全空字段"}
    y = frame.iloc[:, opt.target]
    classification = task == "classification"
    y = y.astype(str) if classification else numeric(y)
    estimator = ExtraTreesClassifier if classification else ExtraTreesRegressor
    scores = []
    for added in dict.fromkeys([(), *((c,) for c in selected), tuple(selected)]):
        cols = base + list(added)
        model = make_pipeline(SimpleImputer(strategy="median"),
                              estimator(n_estimators=48, min_samples_leaf=3,
                                        random_state=42, n_jobs=1))
        model.fit(x.loc[train, cols], y.loc[train])
        pred = model.predict(x.loc[valid, cols])
        score = (f1_score(y.loc[valid], pred, average="macro", zero_division=0)
                 if classification else np.sqrt(mean_squared_error(y.loc[valid], pred)))
        if not np.isfinite(score):
            return {"error": "验证指标不可用"}
        scores.append(dict(added=list(added), validation=float(score)))
    return dict(model=estimator.__name__, base=base, split=split,
                sizes=[len(train), len(valid)], metric="Macro F1" if classification else "RMSE",
                higher=classification, trials=scores)
