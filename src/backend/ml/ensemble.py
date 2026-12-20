"""Offline rolling predictions keyed by cutoff and customer."""

from datetime import timedelta

import numpy as np
import pandas as pd
from xgboost import XGBRegressor

from ..datasets.ingest import SCALE
from ..modeling.repurchase import fit_pipeline

PARAMS = {"X": [100, 3], "G": [50, 15], "L": [0.1]}


def aligned(series, index):
    if (
        not index.is_unique
        or index.hasnans
        or not series.index.is_unique
        or len(series) != len(index)
    ):
        raise ValueError("客户键重复或数量不符")
    x = series.reindex(index).to_numpy(dtype=float)
    if not np.isfinite(x).all() or (x < 0).any() or (x > 1).any():
        raise ValueError("客户缺失或概率越界")
    return x


def roll(frames, labels, day, tests, extras=None, *, observe=None):
    dates = sorted(d for d in frames if d not in tests and d + timedelta(days=90) < day)
    if not dates:
        raise ValueError("缺少成熟训练期")
    y = np.concatenate(
        [aligned(labels[d].repeat, frames[d]["extended"].index) for d in dates]
    )
    amounts = (
        np.concatenate(
            [
                labels[d].gross_scaled.reindex(frames[d]["extended"].index).to_numpy()
                for d in dates
            ]
        )
        / SCALE
    )
    if (
        not np.array_equal(y, amounts > 0)
        or len(np.unique(y)) != 2
        or not np.isfinite(amounts).all()
        or (amounts < 0).any()
    ):
        raise ValueError("标签异常或训练集只有一类")
    index = frames[day]["extended"].index
    out = pd.DataFrame(index=index)
    recipes = {"extended": None, "compact": None}
    if extras:
        if len(extras) > 3 or recipes.keys() & extras.keys():
            raise ValueError("追加配方超限或重名")
        recipes.update(extras)
    for recipe, columns in recipes.items():

        def features(d, columns=columns, recipe=recipe):
            f = frames[d]["extended" if columns is not None else recipe]
            keys = frames[d]["extended"].index
            if not f.index.is_unique or not f.index.sort_values().equals(
                keys.sort_values()
            ):
                raise ValueError("配方客户不一致")
            return f.loc[keys, columns] if columns is not None else f.loc[keys]

        train = pd.concat([features(d) for d in dates])
        test = features(day)
        if not test.columns.equals(train.columns):
            raise ValueError("训练和预测列不一致")
        for code, params in PARAMS.items():
            model = fit_pipeline(code, params).fit(train, y)
            out[code + "_" + recipe] = model.predict_proba(test)[:, 1]
            if observe:
                observe(code + "_" + recipe, model, test, out[code + "_" + recipe])
            aligned(out[code + "_" + recipe], index)
        if recipe == "extended":
            reg = XGBRegressor(
                n_estimators=100,
                max_depth=3,
                learning_rate=0.05,
                n_jobs=1,
                random_state=17,
                objective="reg:gamma",
            )
            reg.fit(train.iloc[y > 0], amounts[y > 0])
            money = pd.Series(reg.predict(test), index=index)
            if observe:
                observe("gamma", reg, test, money)
            if not np.isfinite(money).all() or (money <= 0).any():
                raise ValueError("金额预测异常")
    return out, money, dates


def blend(validation):
    names = sorted(next(iter(validation.values()))[0].columns)
    blocks = []
    for f, y in validation.values():
        if sorted(f.columns) != names or not f.columns.is_unique or not len(y):
            raise ValueError("候选不完整")
        blocks.append(
            (np.stack([aligned(f[c], y.index) for c in names]), aligned(y, y.index))
        )
    votes = np.zeros(len(names), dtype=int)
    trace = []
    for i in range(1, 31):
        errors = np.mean(
            [np.mean(((votes @ a + a) / i - y) ** 2, axis=1) for a, y in blocks], axis=0
        )
        j = errors.argmin()
        votes[j] += 1
        trace.append(
            {"model": names[j], "brier": float(errors[j]), "votes": votes.tolist()}
        )
    return pd.Series(votes / 30, index=names), trace
