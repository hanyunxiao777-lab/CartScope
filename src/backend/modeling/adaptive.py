"""Local model selection with isolated development, validation and final cohorts."""

import re
from typing import Literal, TypedDict

import numpy as np
import pandas as pd
from pydantic import Field
from langgraph.graph import END, START, StateGraph
from sklearn.cluster import KMeans
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import ExtraTreesClassifier, ExtraTreesRegressor
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression, Ridge
from sklearn.metrics import (
    adjusted_rand_score,
    f1_score,
    mean_absolute_error,
    silhouette_score,
)
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler
from threadpoolctl import threadpool_limits

from ..modeling.business import proposals
from ..analysis.discovery import AFTER, SENSITIVE, Options, discover
from ..datasets.tables import dates, numeric


class AutoOptions(Options):
    priority: Literal["robust","precision","contacts","profit","coverage"]="robust"
    min_recall: float | None = Field(None, gt=0, le=1)
    objective: Literal["default", "recall", "profit", "accuracy", "macro_f1", "precision", "rmse", "pareto"] = (
        "default"
    )
    tolerance: float = Field(default=1, ge=0, le=100)
    budget: float = Field(default=20, gt=0, le=100)
    reward: float = Field(default=10, gt=0, le=1e8)
    cost: float = Field(default=3, ge=0, le=1e8)
    miss: float = Field(default=0, ge=0, le=1e8)
    strategy: Literal["off", "rank", "stack", "both"] = "off"
    rank_group: int = Field(default=-1, ge=-1)
    deep: bool = False
    history: int = -1
    task: Literal["auto", "classification", "regression", "cluster", "stats"] = "auto"


class State(TypedDict):
    stage: str


class Insufficient(Exception):
    pass


def require(ok, reason):
    if not ok:
        raise Insufficient(reason)


def route(df, opt):
    if (
        len(df) > 100000
        or len(df.columns) != len(opt.roles)
        or max(opt.target, opt.entity, opt.time) >= len(df.columns)
    ):
        raise ValueError("请核对列数，最多分析 10 万行")
    if opt.strategy != "off" and (
        not opt.deep or opt.objective not in ("recall", "profit", "pareto")
    ):
        raise ValueError("扩展模型需要选择深度实验的预算召回、模拟净值或帕累托目标")
    if opt.rank_group >= 0:
        i = opt.rank_group
        if (
            opt.strategy not in ("rank", "both")
            or i >= len(df.columns)
            or i == opt.target
            or opt.roles[i] not in ("类别", "标识")
            or AFTER.search(df.columns[i])
            or df.iloc[:, i].isna().any()
            or df.iloc[:, i].astype(str).str.strip().eq("").any()
        ):
            raise ValueError("排序批次需使用非目标、无缺失的类别或标识字段")
    if opt.history != -1 and not (
        0 <= opt.history < len(df.columns)
        and opt.roles[opt.history] == "标识"
        and opt.time >= 0
        and not AFTER.search(df.columns[opt.time])
        and opt.target >= 0
        and opt.task not in ("cluster", "stats")
    ):
        raise ValueError("历史窗口需要实体标识、预测时点和监督学习目标")
    if opt.time >= 0 and opt.entity >= 0:
        raise ValueError("时间留出与实体隔离请选择一项")
    for i, r in [(opt.time, "时间"), (opt.entity, "标识")]:
        if i >= 0 and opt.roles[i] != r:
            raise ValueError("留出字段角色不符")
    if opt.target >= 0 and (
        SENSITIVE.search(df.columns[opt.target])
        or opt.roles[opt.target] not in ("数值", "金额", "类别")
    ):
        raise ValueError("不能用标识或忽略列作为目标")
    if opt.task == "stats":
        return "stats"
    if opt.task == "cluster":
        if opt.target >= 0:
            raise ValueError("聚类不使用目标，请先清空目标")
        return "cluster"
    if opt.target < 0:
        if opt.task != "auto":
            raise ValueError("监督学习需要选择目标")
        return (
            "cluster"
            if len(df) >= 120 and sum(r in ("数值", "金额") for r in opt.roles) >= 2
            else "stats"
        )
    if opt.task != "auto":
        return opt.task
    raw = df.iloc[:, opt.target]
    return (
        "classification"
        if (
            opt.roles[opt.target] == "类别"
            or raw.nunique() == 2
            or (
                raw.nunique() <= 10
                and re.fullmatch(
                    r"target|label|class|标签|类别",
                    df.columns[opt.target],
                    re.IGNORECASE,
                )
            )
        )
        else "regression"
    )


def partition(df, opt, y):
    valid = y.notna()
    if opt.time >= 0:
        t = dates(df.iloc[:, opt.time]).dt.floor("D")
        valid &= t.notna()
        ordered = t[valid].sort_values()
        require(len(ordered) > 0, "时间列无法解析")
        a, b = [ordered.iloc[int(len(ordered) * q)] for q in (0.6, 0.8)]
        masks = [t < a, (t >= a) & (t < b), t >= b]
        method = f"按 {df.columns[opt.time]} 先后划分，验证从 {a.date()} 开始，测试从 {b.date()} 开始（UTC）"
    else:
        if opt.entity >= 0:
            group = df.iloc[:, opt.entity]
            valid &= group.notna()
            method = "同一实体不跨分区 · " + df.columns[opt.entity]
        else:
            cols = [
                c
                for i, c in enumerate(df)
                if i != opt.target and opt.roles[i] != "忽略" and not AFTER.search(c)
            ]
            require(bool(cols), "缺少特征")
            group = df[cols]
            method = "按非目标字段哈希隔离相同记录"
        h = pd.util.hash_pandas_object(group, index=False) % 10
        masks = [h < 6, (h >= 6) & (h < 8), h >= 8]
    return [df.index[m & valid] for m in masks], method


def engineer(df, opt, fit, y, task):
    x = {}
    kinds = {}
    omitted = []
    derived = []

    def add(name, s, kind, generated=False):
        if name in x or len(x) >= 48:
            omitted.append(name + " · 重名或超出预算")
            return
        a = s.loc[fit]
        if a.nunique() < 2 or a.notna().mean() < 0.2:
            omitted.append(name + " · 训练期恒定或缺失过多")
            return
        if kind == "cat" and (
            a.nunique() > 40 or a.dropna().astype(str).str.len().max() > 80
        ):
            omitted.append(name + " · 高基数或长文本")
            return
        if task != "cluster":
            z = pd.DataFrame({"a": a, "y": y.loc[fit]}).dropna()
            if (z.a.nunique() <= 40 and z.groupby("a").y.nunique().max() == 1) or (
                kind == "num" and task == "regression" and abs(z.a.corr(z.y)) > 0.999999
            ):
                omitted.append(name + " · 疑似标签副本")
                return
        x[name] = s.astype("string").fillna("〔缺失〕") if kind == "cat" else s
        kinds[name] = kind
        if generated:
            derived.append(name)

    for i, (name, r) in enumerate(zip(df, opt.roles, strict=True)):
        if i == opt.target:
            continue
        raw = df[name]
        if (
            i == opt.entity
            or r in ("标识", "忽略", "空列")
            or SENSITIVE.search(name)
            or AFTER.search(name)
        ):
            omitted.append(name + " · 标识、忽略列或可能事后可见")
            continue
        if r == "时间":
            t = dates(raw)
            if task != "cluster":
                add(name + "·星期", t.dt.day_of_week.astype("string"), "cat", True)
                add(name + "·月份", t.dt.month.astype("string"), "cat", True)
                add(name + "·小时", t.dt.hour.astype("string"), "cat", True)
            continue
        if r == "类别" and task == "cluster":
            continue
        s = raw if r == "类别" else numeric(raw)
        if r != "类别" and (s.loc[fit].dropna().abs() > 1e18).any():
            omitted.append(name + " · 超出建模量级")
            continue
        add(name, s, "cat" if r == "类别" else "num")
        if task == "cluster" or name not in x:
            continue
        if 0.02 <= s.loc[fit].isna().mean() <= 0.8:
            add(name + "·缺失", s.isna().astype(float), "num", True)
        if r != "类别" and s.loc[fit].nunique() > 10:
            a = s.loc[fit]
            if a.min() >= 0 and a.skew() > 1:
                add(name + "·对数", np.log1p(s.where(s >= 0)), "num", True)
            cuts = a.quantile([0.25, 0.5, 0.75]).unique()
            add(
                name + "·分位组",
                pd.cut(s, [-np.inf, *cuts, np.inf], labels=False).astype("string"),
                "cat",
                True,
            )
    if task == "cluster" and len(x) > 1:
        corr = pd.DataFrame(x).loc[fit].corr(method="spearman", min_periods=30).abs()
        keep = []
        for col in list(x):
            other = next((prev for prev in keep if corr.loc[col, prev] >= 0.95), None)
            if other is None:
                keep.append(col)
            else:
                omitted.append(
                    f"{col} · 与 {other} 训练集秩相关 {corr.loc[col, other]:.3f}，避免重复计权"
                )
                del x[col], kinds[col]
    batches = []
    if task != "cluster":
        for label, reason, values in proposals(df, opt, x, kinds, derived):
            added = []
            for key, v in values.items():
                name = "业务·" + key
                if name in x or name in df:
                    continue
                clean = v.where(np.isfinite(v) & (v.abs() <= 1e18))
                add(name, clean, "num", True)
                if name in x:
                    added.append(name)
            batches.append(dict(label=label, reason=reason, fields=added))
    return pd.DataFrame(x, index=df.index), kinds, omitted, derived, batches


def preprocessor(cols, kinds):
    num = [n for n in cols if kinds[n] == "num"]
    cat = [n for n in cols if kinds[n] == "cat"]
    return ColumnTransformer(
        [
            (
                "num",
                make_pipeline(SimpleImputer(strategy="median"), StandardScaler()),
                num,
            ),
            ("cat", OneHotEncoder(handle_unknown="ignore", sparse_output=True), cat),
        ],
        sparse_threshold=1.0,
    )


def importance(model, x, y, loss, cols):
    # Permute all derivatives of one input field together.
    base = loss(y, model.predict(x))
    out = []
    rng = np.random.default_rng(12)
    for name, features in cols.items():
        work = x.copy()
        values = []
        for _ in range(3):
            work[features] = x[features].iloc[rng.permutation(len(x))].to_numpy()
            values.append(loss(y, model.predict(work)) - base)
        out.append([name, float(np.mean(values))])
    return sorted(out, key=lambda a: -a[1])[:8]


def supervise(df, opt, x, y, parts, kinds, derived, task, result, planner=None):
    tr, va, te = parts
    cls = task == "classification"
    from ..modeling.decision import METRICS, finish

    if (opt.objective == "precision") != (opt.min_recall is not None):
        raise ValueError("约束精确率优化需要召回率下限")
    if opt.objective in METRICS and (
        not cls or y.loc[tr].nunique() != 2 or opt.positive not in set(y.loc[tr])
    ):
        raise ValueError("业务决策需要二分类目标和有效的正类")
    if opt.objective == "rmse" and cls:
        raise ValueError("RMSE 需要回归目标")
    if cls:
        labels = set(y.loc[tr])
        require(2 <= len(labels) <= 15, "分类需要 2–15 个类别")
        require(
            all(
                set(y.loc[idx]) == labels and y.loc[idx].value_counts().min() >= 5
                for idx in ((tr, va) if planner else parts)
            ),
            "某分区缺少类别或每类不足 5 行",
        )
        def loss(a, b):
            return 1 - f1_score(a, b, average="macro", zero_division=0)
        baseline = y.loc[tr].mode()[0]
        metric = "Macro F1"
        linear = "逻辑回归"
    else:
        require(y.loc[tr].nunique() > 1, "训练目标恒定")
        loss = mean_absolute_error
        baseline = y.loc[tr].median()
        metric = "MAE"
        linear = "岭回归"
        if opt.objective == "rmse":
            metric = "RMSE"
            def loss(a, b):
                return float(np.sqrt(np.mean((np.asarray(a) - b) ** 2)))
            baseline = y.loc[tr].mean()

    def value(v):
        return float(1 - v if cls else v)

    def naive(idx):
        return loss(y.loc[idx], np.repeat(baseline, len(idx)))

    def estimator(tree):
        if tree:
            cls_type = ExtraTreesClassifier if cls else ExtraTreesRegressor
            return cls_type(
                n_estimators=50,
                max_depth=10,
                min_samples_leaf=5,
                random_state=42,
                n_jobs=1,
            )
        return (
            LogisticRegression(max_iter=500, class_weight="balanced", random_state=42)
            if cls
            else Ridge(alpha=1, solver="lsqr")
        )

    raw = [c for c in x if c not in derived]
    trials = [("多数类" if cls else "训练中位数", naive(va), None, [])]

    def evaluate(name, tree, cols):
        nonlocal last_prediction
        model = make_pipeline(preprocessor(cols, kinds), estimator(tree))
        model.fit(x.loc[tr, cols], y.loc[tr])
        last_prediction = model.predict(x.loc[va, cols])
        err = loss(y.loc[va], last_prediction)
        trials.append((name, err, model, cols))
        return err

    batches = result["experiments"]
    business = {c for batch in batches for c in batch["fields"]}
    finalists = []
    if opt.objective == "rmse":
        trials[0] = ("训练均值", naive(va), None, [])
    if planner is not None:
        if (cls and len(labels) == 2 and opt.objective in ("accuracy", "default")
                and getattr(planner, "auto_metric", False)):
            positive = opt.positive or y.loc[tr].value_counts().idxmin()
            if positive not in labels:
                raise ValueError("无效正类")
            opt = opt.model_copy(update={"objective": "macro_f1", "positive": positive})
        dev = tr.union(va)
        finalists = planner.search(
            df.loc[dev],
            opt,
            task,
            x.loc[dev],
            kinds,
            batches,
            y.loc[dev],
            tr,
            va,
            loss,
            result,
            metric,
        )
        from ..modeling.error_analysis import apply
        for recipes in result["search"].get("recipes", {}).values():
            apply(x, kinds, recipes)
        if opt.objective == "macro_f1":
            opt = finalists[0][2].opt
        if cls:
            require(
                set(y.loc[te]) == labels and y.loc[te].value_counts().min() >= 5,
                "测试分区类别不足",
            )
    elif opt.deep or opt.objective != "default":
        from ..modeling.competition import compete

        finalists = compete(
            df, opt, task, x, kinds, batches, y.loc[tr.union(va)], tr, va, loss, result
        )
    if opt.objective in METRICS:
        if not finalists:
            raise ValueError("无法完成业务三折对照，请检查每折的样本量、类别和特征")
        if opt.objective == "pareto":
            from ..modeling.frontier import optimize

            if opt.cost <= 0:
                raise ValueError("帕累托成本比较需要正的触达成本")
            optimize(finalists, x, y, va, te, opt, result)
        else:
            finish(finalists, x, y, va, te, opt, result)
        return
    if finalists:
        trials.extend(finalists)
        winner = min(trials, key=lambda t: t[1])
    else:
        last_prediction = np.repeat(baseline, len(va))
        base = [c for c in x if c not in business]
        if raw and raw != base:
            evaluate(linear + " · 原始", False, raw)
        selected = base
        best = evaluate(linear, False, base) if base else trials[0][1]
        reference = last_prediction
        for batch in batches:
            if not batch["fields"]:
                batch.update(decision="无有效候选，检查重复记录、缺失率与特征预算")
                continue
            candidate = selected + batch["fields"]
            err = evaluate(linear + " + " + batch["label"], False, candidate)
            delta = float(best - err)
            keep = delta > max(1e-10, 0.001 if cls else best * 0.005)
            gains = []
            for pos in np.array_split(np.arange(len(va)), 3):
                truth = y.loc[va[pos]]
                if cls and set(truth) != labels:
                    continue
                gains.append(
                    float(
                        loss(truth, reference[pos]) - loss(truth, last_prediction[pos])
                    )
                )
            batch["segment_gains"] = gains
            batch["review"] = (
                "分段类别不全"
                if len(gains) < 3
                else "三段均改善"
                if min(gains) > 0
                else "改善未覆盖全部分段"
            )
            batch.update(
                before=value(best),
                after=value(err),
                gain=delta,
                decision="进入下一轮" if keep else "增益不足，剔除",
            )
            if keep:
                selected, best = candidate, err
                reference = last_prediction
        if base:
            evaluate("极端随机树", True, base)
        if selected != base:
            evaluate("极端随机树 + 业务", True, selected)
        winner = min(
            (t for t in trials if set(t[3]) <= set(selected)), key=lambda t: t[1]
        )
    name, err, model, cols = winner
    result["selected_features"] = cols
    for batch in batches:
        batch["used"] = any(c in cols for c in batch["fields"])
    result.update(
        metric=metric,
        higher=cls,
        winner=name,
        comparison=[[n, value(v)] for n, v, _, _ in trials],
        baseline=value(naive(te)),
        validation=value(err),
    )
    if model is None:
        result.update(
            score=result["baseline"],
            conclusion="验证集上没有候选优于朴素基线，保留基线，不解读特征重要性",
        )
        return
    pred = model.predict(x.loc[te, cols])
    testloss = loss(y.loc[te], pred)
    result.update(
        score=value(testloss),
        conclusion="测试表现优于基线，建议在新批次继续验证"
        if testloss < naive(te)
        else "测试表现没有超过基线，暂不建议用于决策",
    )
    # Explanations use validation only, never feed into model selection.
    sample = va[: min(800, len(va))]
    groups = {}
    for c in cols:
        key = c.rsplit("·", 1)[0] if c in derived and c not in business else c
        groups.setdefault(key, []).append(c)
    result["importance"] = importance(
        model, x.loc[sample, cols], y.loc[sample], loss, groups
    )
    if cls:
        result["diagnostic"] = [
            [str(k)[:60], float((pred[y.loc[te].to_numpy() == k] == k).mean())]
            for k in sorted(labels)
        ]
        result["diagnostic_title"] = "测试集各类召回率"
    else:
        errors = np.abs(pred - y.loc[te].to_numpy())
        result["diagnostic"] = [
            [f"P{q}", float(np.percentile(errors, q))] for q in (25, 50, 75, 90, 95)
        ]
        result["diagnostic_title"] = "测试集绝对误差分位数"
        result["error_distribution"] = error_distribution(errors)


def error_distribution(errors):
    counts, edges = np.histogram(errors, bins="sturges")
    return [[f"[{lo:.8g}, {hi:.8g}" + ("]" if i == len(counts)-1 else ")"), int(n)]
            for i, (lo, hi, n) in enumerate(zip(edges, edges[1:], counts))]


def cluster(x, parts, result, training_groups=None):
    require(x.shape[1] >= 2, "聚类至少需要两个有效数值特征")
    tr, va, te = parts
    from sklearn.preprocessing import QuantileTransformer
    candidates = {
        "standard": StandardScaler(),
        "quantile": QuantileTransformer(n_quantiles=min(len(tr), 256), random_state=42),
    }

    def score(z, labels, k):
        counts = np.bincount(labels, minlength=k)
        if counts.min() < max(3, 0.03 * len(z)):
            return None
        return float(
            silhouette_score(z, labels, sample_size=min(1500, len(z)), random_state=42)
        )

    trials = []
    for method, scaler in candidates.items():
        transform = make_pipeline(SimpleImputer(strategy="median"), scaler)
        a = transform.fit_transform(x.loc[tr])
        b = transform.transform(x.loc[va])
        for k in range(2, min(7, len(np.unique(a, axis=0)) + 1)):
            model = KMeans(n_clusters=k, n_init=5, random_state=42).fit(a)
            val = score(b, model.predict(b), k)
            if val is not None:
                trials.append((val, k, model, method, transform))
    require(bool(trials), "未找到在验证集中有足够样本的分群")
    val, k, model, method, transform = max(trials, key=lambda t: t[0])
    a = transform.transform(x.loc[tr])
    c = transform.transform(x.loc[te])
    labels = model.predict(c)
    test = score(c, labels, k)
    require(test is not None, "分群在测试集出现过小或空群")
    other = KMeans(n_clusters=k, n_init=5, random_state=71).fit(a)
    stability = float(adjusted_rand_score(labels, other.predict(c)))
    require(
        val >= 0.2 and test >= 0.2 and stability >= 0.7,
        "聚类分离度或换种子稳定性不足，仅保留描述统计",
    )
    if training_groups is not None:
        training_groups["cluster"] = pd.Series(model.labels_ + 1, index=tr)
        # Apply the frozen winner only after validation, test and stability checks.
        if x.index.is_unique:
            training_groups["population"] = pd.Series(
                model.predict(transform.transform(x)) + 1, index=x.index)
    centers = StandardScaler().fit_transform(model.cluster_centers_)
    result.update(
        metric="轮廓系数",
        higher=True,
        comparison=[[f"{name} K = {n}", s] for s, n, _, name, _ in trials],
        winner=f"{method} K = {k}",
        validation=val,
        score=test,
        stability=stability,
        importance=sorted(
            [
                [name, float(v)]
                for name, v in zip(x.columns, centers.var(axis=0), strict=True)
            ],
            key=lambda p: -p[1],
        )[:8],
        diagnostic_title="测试集分群人数（行）",
        diagnostic=[[f"群 {i + 1}", int((labels == i).sum())] for i in range(k)],
        segments=[
            {
                "group": i + 1,
                "traits": [
                    [x.columns[j], float(centers[i, j])]
                    for j in np.argsort(-abs(centers[i]))[:3]
                ],
            }
            for i in range(k)
        ],
        conclusion="按标准化数值分群。中心偏离以各群中心的标准差计，群编号没有等级含义",
    )


def build_features(df, opt, task, result, *, partitions=None):
    y = pd.Series(1, index=df.index) if task == "cluster" else df.iloc[:, opt.target]
    if task == "regression":
        y = numeric(y)
        require(y.dropna().abs().max() <= 1e18, "目标数值超出建模范围")
    parts, method = partitions if partitions is not None else partition(df, opt, y)
    if opt.time >= 0:
        clock = dates(df.iloc[:, opt.time])
        parts[1] = clock.loc[parts[1]].sort_values().index
    result.update(
        split=method,
        sizes=[len(i) for i in parts],
        excluded=len(df) - sum(map(len, parts)),
    )
    require(
        min(map(len, parts)) >= 25 and len(parts[0]) >= 60,
        "训练集需 60 行，验证和测试集各需 25 行",
    )
    x, kinds, omitted, derived, batches = engineer(df, opt, parts[0], y, task)
    result["experiments"] = batches
    result.update(features=list(x), derived=derived, skipped=omitted)
    require(x.shape[1] > 0, "无可用特征")
    return x, kinds, y, parts


def run(df, opt, *, prepared=None, planner=None, training_groups=None):
    result = {
        "trace": [],
        "rows": len(df),
        "target": df.columns[opt.target] if 0 <= opt.target < len(df.columns) else "",
    }
    cache = {}

    def step(next_stage, note):
        result["trace"].append(note)
        return {"stage": next_stage}

    def plan(state):
        task = route(df, opt)
        if opt.objective != "default" and task not in ("classification", "regression"):
            raise ValueError("业务优化需要监督学习目标")
        result["task"] = task
        return step(
            "stats" if task == "stats" else "build",
            {
                "stats": "保留分布与统计检验",
                "classification": "离散目标，比较分类模型",
                "regression": "数值目标，比较回归模型",
                "cluster": "没有目标，检查数值分群结构",
            }[task],
        )

    def build(state):
        task = result["task"]
        if prepared is None:
            x, kinds, y, parts = build_features(df, opt, task, result)
        else:
            from copy import deepcopy

            _, evidence, inputs = prepared
            result.update(deepcopy(evidence))
            x, kinds, y, parts = inputs
        derived = result["derived"]
        cache.update(x=x, kinds=kinds, y=y, parts=parts)
        return step(
            "group" if task == "cluster" else "fit",
            f"训练集确定 {x.shape[1]} 个字段，含 {len(derived)} 个衍生特征。缺失数值用训练中位数填补",
        )

    def fit(state):
        supervise(
            df=df,
            opt=opt,
            **cache,
            derived=result["derived"],
            task=result["task"],
            result=result,
            planner=planner,
        )
        return step("done", "验证集选模型，测试集仅复核锁定的决策与对照方案")

    def group(state):
        cluster(cache["x"], cache["parts"], result, training_groups)
        return step("done", "比较不同群数，复核测试分离度及第二个随机种子")

    def fallback(state):
        o = Options(**opt.model_dump(include=set(Options.model_fields)))
        if o.target >= 0 and o.roles[o.target] == "类别" and not o.positive:
            o = o.model_copy(update={"target": -1})
        result["stats"] = discover(df, o)
        result["task"] = "stats"
        return step("done", "已生成统计报告")

    graph = StateGraph(State)
    for name, fn in [
        ("plan", plan),
        ("build", build),
        ("fit", fit),
        ("group", group),
        ("stats", fallback),
    ]:
        graph.add_node(name, fn)
    graph.add_edge(START, "plan")
    for n in ("plan", "build"):
        graph.add_conditional_edges(n, lambda s: s["stage"])
    for n in ("fit", "group", "stats"):
        graph.add_edge(n, END)
    with threadpool_limits(limits=1):
        try:
            graph.compile().invoke({"stage": "start"})
        except Insufficient as e:
            result["fallback_from"] = result["task"]
            result["trace"].append(str(e))
            fallback({})
    return result
