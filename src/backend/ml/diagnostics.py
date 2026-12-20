"""Aggregate diagnostics for completed, local repurchase experiments."""

from datetime import date, timedelta

import joblib
import numpy as np
import pandas as pd
from sqlalchemy import func, select
from xgboost import DMatrix

from .. import assets
from ..datasets.ingest import SCALE
from ..modeling.repurchase import EXTENDED, file_hash
from ..store import digest, lines, runs
from . import outcomes

CODES = ("X1", "G1", "L1")


def explain(pipe, frame, expected):
    estimator = pipe.steps[-1][1]
    booster = estimator.get_booster()
    prep = pipe[:-1]
    matrix = DMatrix(prep.transform(frame), nthread=1)
    scores = booster.predict(matrix)
    if not np.allclose(scores, expected, atol=1e-6, rtol=1e-6):
        raise ValueError("特征与存档评分不一致，请重新回测")
    contributions = booster.predict(matrix, pred_contribs=True)
    if not np.allclose(
        contributions.sum(axis=1),
        booster.predict(matrix, output_margin=True),
        atol=1e-5,
    ):
        raise ValueError("SHAP 加和校验失败")
    gain = booster.get_score(importance_type="total_gain")
    total = sum(gain.values()) or 1
    names = prep.get_feature_names_out()
    result = []
    for j, name in enumerate(names):
        values = contributions[:, j].astype(float)
        result.append(
            {
                "name": str(name),
                "gain": float(gain.get(f"f{j}", 0) / total),
                "magnitude": float(np.abs(values).mean()),
                "positive": float(np.maximum(values, 0).mean()),
                "negative": float(np.minimum(values, 0).mean()),
            }
        )
    return result


def summarize(frame, truth, order, spenders):
    ids = pd.Index([r["customer"] for r in order])
    if not ids.is_unique or not ids.sort_values().equals(frame.index.sort_values()):
        raise ValueError("客户集合不匹配")
    y = truth.loc[ids, "repeat"].to_numpy()
    a = truth.loc[ids, "gross_scaled"].to_numpy()
    x = frame.loc[ids]
    n = len(y)
    if not n or not y.sum() or not a.sum():
        raise ValueError("窗口没有正例或正向销售额，无法计算覆盖率")
    groups = {
        "一单": x.orders_180 == 1,
        "二至四单": x.orders_180.between(2, 4),
        "五单以上": x.orders_180 >= 5,
        "有取消记录": x.cancel_share > 0,
    }
    groups["消费前20%"] = pd.Series(ids.isin(spenders), index=ids)
    curve = []
    for pct in range(5, 101, 5):
        k = n * pct // 100
        hits = int(y[:k].sum())
        amount = int(a[:k].sum())
        row = {
            "pct": pct,
            "k": k,
            "hits": hits,
            "amount": amount / SCALE,
            "recall": hits / int(y.sum()),
            "share": amount / int(a.sum()),
            "lift": hits * n / (k * int(y.sum())) if k else None,
        }
        if pct in (10, 20, 30):
            row["groups"] = {}
            for label, mask in groups.items():
                m = mask.to_numpy()
                row["groups"][label] = {
                    "n": int(m.sum()),
                    "k": int(m[:k].sum()),
                    "p": int(y[m].sum()),
                    "h": int(y[:k][m[:k]].sum()),
                    "amount": int(a[:k][m[:k]].sum()) / SCALE,
                }
        curve.append(row)
    return curve


def diagnostics(db, rid, v, window):
    run = db.get(runs, rid)
    if run["task"] != "train" or run["status"] != "succeeded" or run["v"] != v:
        raise ValueError("版本不符或训练未完成")
    report = db.result(rid)
    if (
        report["run_id"] != rid
        or report["version_id"] != v
        or window not in report["windows"]
    ):
        raise ValueError("请重新选择回测窗口")
    cutoff = date.fromisoformat(window)
    data = report["windows"][window]
    directory = db.cfg.home / "models" / rid
    path = directory / f"{cutoff}-X1.joblib"
    rec = data["models"]["X1"]
    assets.restore(db, path)
    if not path.is_file() or file_hash(path) != rec["sha256"]:
        raise ValueError("模型缺失或摘要不符，请重新训练")
    features = directory / f"features-{cutoff}.csv"
    assets.restore(db, features)
    if not features.is_file():
        raise ValueError("特征快照缺失，请重新训练")
    frame = pd.read_csv(
        features,
        dtype=str,
        keep_default_na=False,
        index_col="customer",
    )[EXTENDED].replace("", np.nan).astype(float)
    if digest(list(frame.index)) != data["candidate_hash"]:
        raise ValueError("客户快照校验失败")
    truth = outcomes(db, v, cutoff, frame.index)
    if truth.repeat.to_dict() != data["labels"]:
        raise ValueError("复购标签已变更，请重新训练")
    expected = pd.Series({r["customer"]: r["score"] for r in rec["order"]}).loc[
        frame.index
    ]
    attrs = explain(joblib.load(path), frame, expected)
    c = lines.c
    stmt = (
        select(c.customer)
        .where(
            c.v == v,
            c.kind == "sale",
            c.day <= str(cutoff),
            c.day >= str(cutoff - timedelta(days=179)),
            c.customer.is_not(None),
        )
        .group_by(c.customer)
        .order_by(func.sum(c.amount).desc(), c.customer)
        .limit(len(frame) // 5)
    )
    with db.business.connect() as con:
        spenders = con.scalars(stmt).all()
    curves = {
        c: summarize(frame, truth, data["models"][c]["order"], spenders) for c in CODES
    }
    return {
        "run": rid,
        "version": v,
        "window": window,
        "features": attrs,
        "models": curves,
        "n": len(frame),
        "positives": int(truth.repeat.sum()),
        "gross": int(truth.gross_scaled.sum()) / SCALE,
        "model_hash": rec["sha256"],
        "seconds": {c: data["models"][c]["train_s"] for c in CODES},
    }
