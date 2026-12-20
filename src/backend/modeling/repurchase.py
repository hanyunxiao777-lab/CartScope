"""E5. Labels are joined only by the offline backtest."""

import hashlib
import itertools
import json
import time
from datetime import date, timedelta

import joblib
import numpy as np
import pandas as pd
import psutil
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sqlalchemy import select

from .. import assets
from ..agents.planning import month_end, month_start
from ..store import digest, lines

VALID = date(2010, 11, 30)
WINDOWS = [date(2011, m, 1) for m in (3, 6, 9)]
BASIC = [f"{name}_{w}" for w in (30, 90, 180) for name in ("orders", "active_days")]
EXTENDED = BASIC + [
    "days_since",
    "gap_mean",
    "gap_std",
    "order_delta",
    "recent_share",
    "sku_count",
    "units_per_order",
    "cancel_share",
]
GRIDS = {
    "L": [(c,) for c in (0.01, 0.1, 1, 10)],
    "X": list(itertools.product((50, 100), (3, 5))),
    "G": list(itertools.product((50, 100), (7, 15))),
}


def transactions(db, v, until):
    c = lines.c
    stmt = select(c.customer, c.day, c.invoice, c.kind, c.sku, c.qty).where(
        c.v == v, c.customer.is_not(None), c.day <= str(until)
    )
    with db.business.connect() as con:
        df = pd.read_sql(stmt, con)
    df["day"] = pd.to_datetime(df.day)
    return df


def features(df, t):
    end = pd.Timestamp(t)
    window = df[df.day.between(end - pd.Timedelta(days=179), end)]
    items = window[window.kind == "sale"]
    orders = items.drop_duplicates(["customer", "invoice"])
    out = pd.DataFrame(
        index=pd.Index(sorted(orders.customer.unique()), name="customer")
    )
    for w in (30, 60, 90, 180):
        recent = orders[orders.day > end - pd.Timedelta(days=w)].groupby("customer")
        out[f"orders_{w}"] = recent.size().reindex(out.index, fill_value=0)
        out[f"active_days_{w}"] = recent.day.nunique().reindex(out.index, fill_value=0)
    days = (
        orders[["customer", "day"]].drop_duplicates().sort_values(["customer", "day"])
    )
    gaps = days.groupby("customer").day.diff().dt.days.groupby(days.customer)
    out["days_since"] = (end - days.groupby("customer").day.max()).dt.days
    out["gap_mean"] = gaps.mean()
    out["gap_std"] = gaps.std(ddof=0)
    out["order_delta"] = 2 * out.orders_30 - out.orders_60
    out["recent_share"] = out.orders_30 / out.orders_90.replace(0, np.nan)
    out["sku_count"] = items.groupby("customer").sku.nunique()
    out["units_per_order"] = items.groupby("customer").qty.sum() / out.orders_180
    cancels = (
        window[window.kind == "cancel"]
        .groupby("customer")
        .invoice.nunique()
        .reindex(out.index, fill_value=0)
    )
    out["cancel_share"] = cancels / (out.orders_180 + cancels)
    return out[EXTENDED].astype("float64")


def labels(df, t, index, last):
    if t + timedelta(days=90) > last:
        raise ValueError("未来 90 天尚未完整观察")
    end = pd.Timestamp(t)
    future = df[
        (df.day > end) & (df.day <= end + pd.Timedelta(days=90)) & (df.kind == "sale")
    ]
    return pd.Series(index.isin(future.customer).astype(int), index=index)


def fit_pipeline(code, params):
    pre = [
        SimpleImputer(strategy="median", add_indicator=True, keep_empty_features=True)
    ]
    if code == "L":
        penalty = (
            {"alpha": 1 / params[0]}
            if "alpha" in LogisticRegression().get_params()
            else {"C": params[0]}
        )
        return make_pipeline(
            *pre,
            StandardScaler(),
            LogisticRegression(**penalty, max_iter=2000, random_state=17),
        )
    common = dict(n_estimators=params[0], learning_rate=0.05, n_jobs=1, random_state=17)
    if code == "X":
        from xgboost import XGBClassifier

        return make_pipeline(
            *pre,
            XGBClassifier(max_depth=params[1], objective="binary:logistic", **common),
        )
    from lightgbm import LGBMClassifier

    return make_pipeline(
        *pre,
        LGBMClassifier(
            num_leaves=params[1], objective="binary", verbosity=-1, **common
        ),
    )


def rank(model, x):
    if x.empty:
        raise ValueError("无可评分客户")
    values = model.predict_proba(x)[:, 1]
    if not np.isfinite(values).all():
        raise ValueError("预测分数无效")
    return sorted(
        [dict(customer=str(c), score=float(s)) for c, s in zip(x.index, values)],
        key=lambda row: (-row["score"], row["customer"]),
    )


def metrics(order, y, budget):
    n = len(order)
    k = n * budget // 100
    ids = [r["customer"] for r in order]
    truth = y.loc[ids].to_numpy()
    p, h = int(truth.sum()), int(truth[:k].sum())
    return dict(
        N=n,
        K=k,
        P=p,
        H=h,
        recall=h / p if p else None,
        precision=h / k if k else None,
        lift=h * n / (k * p) if k * p else None,
        ap=float(average_precision_score(truth, [r["score"] for r in order]))
        if p
        else None,
    )


def file_hash(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def schedule(first, last):
    if (
        first <= date(2010, 5, 31) - timedelta(days=179)
        and last >= WINDOWS[-1] + timedelta(days=90)
        and last.year == 2011
    ):
        return date(2010, 5, 31), VALID, WINDOWS
    start = month_end(first + timedelta(days=179))
    windows = [last - timedelta(days=n) for n in (272, 181, 90)]
    valid = windows[0] - timedelta(days=91)
    if start + timedelta(days=90) >= valid:
        raise ValueError("历史不足以完成独立训练、验证与三个测试期")
    return start, valid, windows


def evaluate(db, v, rid, emit):
    summary = db.dataset(v)
    first, last = map(date.fromisoformat, (summary["first"], summary["last"]))
    start, valid, windows = schedule(first, last)
    df = transactions(db, v, last)
    folder = db.cfg.home / "models" / rid
    folder.mkdir(parents=True, exist_ok=True)
    snapshots = {}

    def sample(t):
        if t not in snapshots:
            x = features(df, t)
            y = labels(df, t, x.index, last)
            x.to_csv(folder / f"features-{t}.csv")
            y.to_csv(folder / f"labels-{t}.csv")
            snapshots[t] = x, y
        return snapshots[t]

    def training(t):
        dates = []
        s = start
        while s + timedelta(days=90) < t:
            dates.append(s)
            s = month_end(month_start(s, 1))
        train = pd.concat([sample(s)[0] for s in dates])
        y = pd.concat([sample(s)[1] for s in dates])
        if y.nunique() != 2:
            raise ValueError("训练集需要同时包含复购和未复购客户")
        return train, y, str(dates[-1] + timedelta(days=90))

    tx, ty, _ = training(valid)
    vx, vy = sample(valid)
    trials, best = {}, {}
    for code, grid in GRIDS.items():
        for i, cols in enumerate([BASIC, EXTENDED]):
            name = code + str(i)
            trials[name] = []
            for params in grid:
                emit("validation", dict(model=name, params=params))
                model = fit_pipeline(code, params).fit(tx[cols], ty)
                pred = rank(model, vx[cols])
                score = metrics(pred, vy, 20)["recall"]
                if score is None:
                    raise ValueError("验证集无正例")
                trials[name].append(dict(params=list(params), recall=score))
            best[name] = max(trials[name], key=lambda r: r["recall"])
    preferred = max(["L1", "X1", "G1"], key=lambda name: best[name]["recall"])
    reports = {}
    for t in windows:
        tx, ty, visible = training(t)
        test, y = sample(t)
        if not y.sum():
            raise ValueError(f"{t} 没有复购正例，不能汇总三期覆盖率")
        rows = {}
        for name in [*best, "LF", "XF", "GF"]:
            emit("backtest", dict(cutoff=str(t), model=name))
            cols = BASIC if name[1] == "0" else EXTENDED
            params = best[name if name[1] != "F" else name[0] + "0"]["params"]
            started = time.perf_counter()
            model = fit_pipeline(name[0], params).fit(tx[cols], ty)
            mid = time.perf_counter()
            order = rank(model, test[cols])
            finish = time.perf_counter()
            stats = {str(b): metrics(order, y, b) for b in (10, 20, 30)}
            for k, r in enumerate(order, 1):
                r["rank"] = k
            selected = {r["customer"] for r in order[: len(order) // 5]}
            slices = {}
            for key, mask in [
                ("single", test.orders_180 == 1),
                ("repeat", test.orders_180 > 1),
            ]:
                sub = y[mask]
                p = int(sub.sum())
                h = int(sub[sub.index.isin(selected)].sum())
                slices[key] = dict(N=len(sub), P=p, H=h, recall=h / p if p else None)
            path = folder / f"{t}-{name}.joblib"
            joblib.dump(model, path)
            final = model.steps[-1][1]
            rows[name] = dict(
                stats=stats,
                order=order,
                groups=slices,
                params=params,
                sha256=file_hash(path),
                train_s=mid - started,
                predict_s=finish - mid,
                rss_mb=round(psutil.Process().memory_info().rss / 1024**2, 2),
                converged=bool(final.n_iter_[0] < final.max_iter)
                if name[0] == "L"
                else None,
            )
        reports[str(t)] = dict(
            models=rows,
            labels={str(k): int(v) for k, v in y.items()},
            labels_through=visible,
            candidate_hash=digest(list(test.index)),
        )
    summary_table = {}
    for name in rows:
        vals = [r["models"][name]["stats"]["20"]["recall"] for r in reports.values()]
        summary_table[name] = dict(mean=sum(vals) / 3, worst=min(vals))
    contrasts = []
    for a, b in [("X1", "L1"), ("G1", "L1"), ("X1", "G1")] + [
        (k + "F", k + "0") for k in GRIDS
    ]:
        diffs = []
        for t, report in reports.items():
            left, right = [report["models"][m]["stats"]["20"] for m in (a, b)]
            diffs.append(
                dict(
                    window=t,
                    hits=left["H"] - right["H"],
                    delta_pp=100 * (left["recall"] - right["recall"]),
                )
            )
        contrasts.append(
            dict(
                pair=[a, b],
                differences=diffs,
                wins=sum(d["hits"] > 0 for d in diffs),
                unstable=any(d["hits"] > 0 for d in diffs)
                and any(d["hits"] < 0 for d in diffs),
            )
        )
    manifest = dict(
        version_id=v,
        run_id=rid,
        features=EXTENDED,
        seed=17,
        validation=trials,
        validation_day=str(valid),
        preferred=preferred,
        windows=reports,
        summary=summary_table,
        contrasts=contrasts,
    )
    (folder / "report.json").write_text(
        json.dumps(manifest, ensure_ascii=False, allow_nan=False), "utf8"
    )
    return manifest


def forecast(db, source, cutoff, model):
    t = date.fromisoformat(cutoff)
    v = source["version_id"]
    last = date.fromisoformat(db.dataset(v)["last"])
    options = [k for k in source["windows"] if k <= cutoff]
    if not options or t > last or model not in source["validation"]:
        raise ValueError("无适用的模型或日期")
    window = max(options)
    path = db.cfg.home / "models" / source["run_id"] / f"{window}-{model}.joblib"
    assets.restore(db, path)
    if file_hash(path) != source["windows"][window]["models"][model]["sha256"]:
        raise ValueError("模型摘要不符")
    x = features(transactions(db, v, t), t)
    order = rank(joblib.load(path), x[BASIC if model.endswith("0") else EXTENDED])
    for k, r in enumerate(order, 1):
        r["rank"] = k
    return dict(
        version_id=v, cutoff=cutoff, model=model, trained_for=window, order=order
    )


def budget(data, b, model=None, window=None, compare=None):
    if b not in (10, 20, 30):
        raise ValueError("预算仅支持 10、20、30")
    if "windows" not in data:
        order = data["order"]
        return dict(
            mode="forecast",
            model=data["model"],
            cutoff=data["cutoff"],
            N=len(order),
            selected=order[: len(order) * b // 100],
        )
    report = data["windows"][window]
    rec = report["models"][model]
    def ids(name):
        return {
            r["customer"]
            for r in report["models"][name]["order"][: len(rec["order"]) * b // 100]
        }
    selected = ids(model)
    result = dict(
        mode="backtest",
        stats=rec["stats"][str(b)],
        selected=rec["order"][: len(selected)],
    )
    if b > 10:
        a, c = rec["stats"][str(b - 10)], rec["stats"][str(b)]
        n, h = c["K"] - a["K"], c["H"] - a["H"]
        result.update(added=n, extra_hits=h, extra_precision=h / n if n else None)
    if compare:
        second = ids(compare)
        result.update(
            common=len(selected & second),
            only_first=sorted(selected - second),
            only_second=sorted(second - selected),
            hits_delta=result["stats"]["H"]
            - report["models"][compare]["stats"][str(b)]["H"],
        )
    return result
