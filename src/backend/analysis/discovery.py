"""Offline, schema-driven subgroup exploration. Never evaluate expressions from a file."""

import math
import re
from typing import Literal, TypedDict

import numpy as np
import pandas as pd
from langgraph.graph import StateGraph, START, END
from pydantic import BaseModel, ConfigDict, Field
from scipy import stats

from ..datasets.tables import dates, numeric


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    roles: list[Literal["标识", "类别", "数值", "金额", "忽略", "空列", "时间"]] = (
        Field(max_length=128)
    )
    target: int = Field(default=-1, ge=-1)
    positive: str = Field(default="", max_length=256)
    time: int = Field(default=-1, ge=-1)
    entity: int = Field(default=-1, ge=-1)


EVENT = re.compile(
    r"是否购买|是否转化|是否逾期|是否流失|是否退款|^(is_?)?(revenue|paid|purchase[d]?|converted|churn|late|returned|success|label|target)$",
    re.I,
)
PRIVATE = re.compile(r"@|sk-|api[_ -]?key|\d{7,}", re.IGNORECASE)
SENSITIVE = re.compile(
    r"手机号|电话|邮箱|姓名|身份证|地址|编号|订单号|客户号|(^|_)id$|uid$|customerid|userid|orderid|phone|email|password|token",
    re.I,
)
AFTER = re.compile(
    r"pagevalues|退款时间|签收时间|实际送达|delivered_customer|payment_time|购买时间|支付时间|成交时间|结果时间",
    re.I,
)
YES = {
    "true",
    "1",
    "1.0",
    "yes",
    "是",
    "成功",
    "已购买",
    "已转化",
    "已支付",
    "逾期",
    "流失",
    "y",
}


def suggest(df, fields):
    events = []
    money = []
    times = []
    entities = []
    for i, f in enumerate(fields):
        name = f["name"]
        if f["role"] in ("标识", "空列") or SENSITIVE.search(name):
            if f["unique"] < len(df) and re.search(
                "客户|用户|会员|customer|user|uid|session|会话", name, re.I
            ):
                entities.append(i)
            continue
        if f["unique"] == 2:
            vals = list(df.iloc[:, i].dropna().unique())
            if all(len(x) <= 80 for x in vals):
                f["levels"] = vals
                if EVENT.search(name):
                    events.append(i)
        if f["role"] == "金额":
            money.append(i)
        if f["role"] == "时间" and not AFTER.search(name):
            times.append(i)
    targets = events or money
    idx = targets[0] if len(targets) == 1 else -1
    matches = (
        [v for v in fields[idx].get("levels", []) if v.lower() in YES]
        if idx >= 0
        else []
    )
    return dict(
        target=idx,
        positive=matches[0] if len(matches) == 1 else "",
        time=times[0] if len(times) == 1 else -1,
        entity=entities[0] if len(entities) == 1 else -1,
        ambiguous=len(targets) > 1,
    )


def prepare(df, opt):
    if len(opt.roles) != len(df.columns) or max(
        opt.target, opt.time, opt.entity
    ) >= len(df.columns):
        raise ValueError("表头发生变化，请重新上传")
    for idx, allowed in [
        (opt.time, ["时间"]),
        (opt.entity, ["标识"]),
        (opt.target, ["类别", "数值", "金额"]),
    ]:
        if idx >= 0 and opt.roles[idx] not in allowed:
            raise ValueError("所选字段与角色不匹配")
    if opt.target >= 0 and SENSITIVE.search(df.columns[opt.target]):
        raise ValueError("不能将标识字段设为分析目标")
    if opt.target < 0:
        if opt.positive:
            raise ValueError("请先选择分析目标")
        return None
    raw = df.iloc[:, opt.target]
    if opt.positive:
        if raw.nunique() != 2 or not raw.eq(opt.positive).any():
            raise ValueError("请核对事件取值")
        y = raw.eq(opt.positive).astype("Float64").where(raw.notna()).astype(float)
    else:
        if opt.roles[opt.target] == "类别":
            raise ValueError("类别目标需选择一个二分类事件")
        y = numeric(raw)
    if y.notna().sum() == 0:
        raise ValueError("目标无有效数值")
    return y


def partition(df, opt, y):
    valid = y.notna()
    note = "固定种子随机留出 30%"
    if opt.entity >= 0:
        ids = df.iloc[:, opt.entity]
        valid &= ids.notna()
        if ids[valid].nunique() < 2:
            return valid, valid & False, "可用实体不足"
        units = ids[valid].unique()
        hold = np.random.default_rng(42).permutation(units)[
            : max(1, round(len(units) * 0.3))
        ]
        test = valid & ids.isin(hold)
        note = f"按 {df.columns[opt.entity]} 隔离实体，指标仍按记录统计"
    elif opt.time >= 0:
        t = dates(df.iloc[:, opt.time]).dt.floor("D")
        valid &= t.notna()
        if not valid.any():
            raise ValueError("没有可用日期，请核对时间列")
        cut = t[valid].sort_values().iloc[int(0.7 * valid.sum())]
        test = valid & (t >= cut)
        note = f"{df.columns[opt.time]} 从 {cut.date()} 起复验（UTC）"
    else:
        # Identical rows stay together, including duplicates.
        predictors = df[
            [
                c
                for i, c in enumerate(df)
                if i != opt.target and opt.roles[i] != "忽略" and not AFTER.search(c)
            ]
        ]
        if predictors.empty:
            return valid, valid & False, "没有可用的切分字段，未执行留出验证"
        keys = pd.util.hash_pandas_object(predictors, index=False)
        test = valid & (keys % 10 < 3)
        note = "按非目标列哈希约留出 30%，相同记录不跨组"
        if keys.nunique() < 30:
            test = valid & (np.random.default_rng(42).random(len(df)) < 0.3)
            note = "特征组合较少，按行随机留出约 30%，重复记录可能跨组"
    return valid & ~test, test, note


def features(df, opt, train, y, report):
    out = []
    skipped = report["skipped"]

    def add(name, x, kind, source):
        ref = x[train].dropna()
        if ref.nunique() < 2:
            return
        if kind == "类别" and ref.astype(str).str.len().max() > 80:
            skipped.append(name + " · 长文本")
            return
        if kind == "类别" and ref.nunique() > 30:
            skipped.append(name + " · 高基数")
            return
        if y is not None:
            z = pd.DataFrame({"x": x, "y": y})[train].dropna()
            if (
                len(z) >= 20
                and z.x.nunique() <= 30
                and z.groupby("x").y.nunique().max() == 1
            ):
                skipped.append(name + " · 疑似目标副本")
                return
            if kind == "数值" and len(z) >= 20 and abs(z.x.corr(z.y)) > 0.999999:
                skipped.append(name + " · 近乎完全线性映射")
                return
        out.append((name, x, kind, source))

    for i, (name, role) in enumerate(zip(df.columns, opt.roles, strict=True)):
        if i == opt.target:
            continue
        if (
            role in ("忽略", "空列", "标识")
            or SENSITIVE.search(name)
            or AFTER.search(name)
        ):
            skipped.append(name + " · 标识、忽略列或疑似事后字段")
            continue
        if len(out) >= 40:
            skipped.append(name + " · 特征预算已满")
            continue
        raw = df.iloc[:, i]
        if role == "时间":
            t = dates(raw)
            add(
                name + "·星期",
                t.dt.day_of_week.map(dict(enumerate("一二三四五六日"))),
                "类别",
                i,
            )
            add(name + "·月份", t.dt.month.astype("Int64").astype("string"), "类别", i)
            continue
        x = numeric(raw) if role in ("数值", "金额") else raw
        if x[train].isna().mean() >= 0.05 and x[train].notna().mean() >= 0.05:
            add(
                name + "·完整性", x.isna().map({True: "缺失", False: "有效"}), "类别", i
            )
        if role in ("数值", "金额") and x[train].nunique() <= 5:
            x = x.astype("string")
            role = "类别"
        add(name, x, "类别" if role == "类别" else "数值", i)
    return out[:40]


def splits(features, train):
    for name, x, kind, src in features:
        if kind == "类别":
            for v in x[train].value_counts().head(6).index:
                yield f"{name} = {v}", src, x.eq(v).fillna(False), x.notna()
        else:
            for t in x[train].quantile([0.25, 0.5, 0.75]).unique():
                yield f"{name} > {float(t)}", src, x.gt(t), x.notna()


def evaluate(y, mask, valid, rows, binary, verify=False):
    a = y[rows & valid & mask]
    b = y[rows & valid & ~mask]
    n, m = len(a), len(b)
    if min(n, m) < max(15, 0.05 * (n + m)):
        return None
    delta = float(a.mean() - b.mean())
    result = dict(
        n=n, other=m, value=float(a.mean()), base=float(b.mean()), delta=delta
    )
    if verify:
        if binary:
            p = stats.fisher_exact(
                [[int(a.sum()), n - int(a.sum())], [int(b.sum()), m - int(b.sum())]]
            ).pvalue
        else:
            p = (
                stats.ttest_ind(a, b, equal_var=False).pvalue
                if a.var() + b.var() > 0
                else 1.0
            )
        result["p"] = float(p) if np.isfinite(p) else 1.0
    return result


def ranked(rules, y, train, binary):
    result = []
    for rule in rules:
        d = evaluate(y, rule[2], rule[3], train, binary)
        if d:
            score = abs(d["delta"]) * math.sqrt(
                d["n"] * d["other"] / (d["n"] + d["other"])
            )
            if score > 0:
                result.append((score, rule, d))
    return sorted(result, key=lambda t: -t[0])


def combinations(top):
    for i, (_, a, _) in enumerate(top):
        for _, b, _ in top[:i]:
            if a[1] == b[1]:
                continue
            for sign in [True, False]:
                for other in [True, False]:

                    def condition(label, positive):
                        if positive:
                            return label
                        if " > " in label:
                            return " ≤ ".join(label.rsplit(" > ", 1))
                        return " ≠ ".join(label.split(" = ", 1))

                    name = condition(a[0], sign) + " 且 " + condition(b[0], other)
                    yield (
                        name.strip(),
                        -1,
                        (a[2] == sign) & (b[2] == other),
                        a[3] & b[3],
                    )


class Flow(TypedDict):
    step: str


def discover(df, opt):
    y = prepare(df, opt)
    binary = bool(opt.positive)
    report = dict(
        rows=len(df),
        target=df.columns[opt.target] if y is not None else "",
        positive=opt.positive,
        trace=[],
        skipped=[],
        findings=[],
        charts=[],
        features=[],
        duplicates=int(df.duplicated().sum()),
    )
    if y is not None or len(df) >= 100:
        train, test, method = partition(
            df, opt, y if y is not None else pd.Series(1.0, index=df.index)
        )
        report.update(
            train=int(train.sum()),
            test=int(test.sum()),
            split=method,
            excluded=int(len(df) - train.sum() - test.sum()),
        )
    else:
        train = pd.Series(True, index=df.index)
    store = {}

    def log(step, text):
        report["trace"].append(text)
        return {"step": step}

    def engineer(state):
        fs = features(df, opt, train, y, report)
        store["fs"] = fs
        report["features"] = [f"{name} · {kind}" for name, _, kind, _ in fs]
        return log(
            "features", f"构造 {len(fs)} 个特征，排除 {len(report['skipped'])} 项"
        )

    def profile(state):
        if y is not None:
            report.update(mean=float(y.mean()), valid=int(y.count()))
            if binary:
                report["charts"].append(
                    dict(
                        title="事件分布 · 记录数",
                        bars=[
                            ["事件", int(y.sum())],
                            ["其他", int(y.count() - y.sum())],
                        ],
                    )
                )
            else:
                counts, edges = np.histogram(y.dropna(), bins=8)
                report["charts"].append(
                    dict(
                        title="目标分布 · 记录数",
                        bars=[
                            [f"{edges[i]:.4g} – {edges[i + 1]:.4g}", int(n)]
                            for i, n in enumerate(counts)
                        ],
                    )
                )
        for name, x, kind, _ in store["fs"]:
            if len(report["charts"]) >= 3:
                break
            if kind == "类别":
                bars = [
                    [str(k)[:80], int(n)] for k, n in x.value_counts().head(6).items()
                ]
                report["charts"].append(dict(title=name + " · 频次前六", bars=bars))
            elif y is None:
                counts, edges = np.histogram(x.dropna(), bins=6)
                report["charts"].append(
                    dict(
                        title=name + " · 分布",
                        bars=[
                            [f"{edges[i]:.4g} – {edges[i + 1]:.4g}", int(n)]
                            for i, n in enumerate(counts)
                        ],
                    )
                )
        if y is None:
            if len(df) >= 100 and min(train.sum(), test.sum()) >= 30:
                return log("associations", "无指定目标，检查数值关联与重复信号")
            return log("end", "无指定目标且分区样本不足，仅报告分布")
        if (
            min(train.sum(), test.sum()) < 30
            or y[train].nunique() < 2
            or not store["fs"]
        ):
            return log("end", "有效分区不足 30 行、目标恒定或缺少可用特征，仅报告分布")
        return log(
            "scan", "二分类事件 · 比较发生率" if binary else "连续目标 · 比较均值"
        )

    def associations(state):
        cols = {name: x for name, x, kind, _ in store["fs"] if kind == "数值"}
        report["links"] = []
        if len(cols) < 2:
            return log("end", "不足两个连续变量，保留分布结果")
        d = pd.DataFrame(cols)
        corr = d.loc[train].corr(method="spearman", min_periods=30)
        candidates = sorted(
            [
                (abs(corr.iloc[i, j]), a, b)
                for i, a in enumerate(cols)
                for j, b in enumerate(cols)
                if j > i and abs(corr.iloc[i, j]) >= 0.5
            ],
            reverse=True,
        )
        for _, a, b in candidates[:5]:
            sample = d.loc[test, [a, b]].dropna()
            if len(sample) < 30 or sample.nunique().min() < 2:
                continue
            r = float(sample[a].corr(sample[b], method="spearman"))
            v = float(corr.loc[a, b])
            report["links"].append(
                dict(
                    a=a,
                    b=b,
                    discovery=v,
                    validation=r,
                    n=len(sample),
                    stable=abs(r) >= 0.5 and r * v > 0,
                )
            )
        return log(
            "end",
            f"发现集检查 {len(cols) * (len(cols) - 1) // 2} 对数值关联，前五个候选中 {sum(x['stable'] for x in report['links'])} 对在复验集同向且 |ρ| ≥ 0.5",
        )

    def scan(state):
        top = ranked(splits(store["fs"], train), y, train, binary)
        store["top"] = top[:10]
        more = len({a[1][1] for a in top[:10]}) >= 2 and train.sum() >= 120
        return log(
            "cross" if more else "verify",
            f"发现集筛出 {len(top)} 条有效单条件，保留前十",
        )

    def cross(state):
        extra = ranked(combinations(store["top"]), y, train, binary)
        store["top"] = sorted(store["top"] + extra, key=lambda t: -t[0])
        return log("verify", f"对不同来源字段做双条件交叉，得到 {len(extra)} 条候选")

    def verify(state):
        seen = []
        for _, rule, d in store["top"]:
            name, src, mask, valid = rule
            z = (mask & valid & train).to_numpy()
            if any(
                min((z != prev).sum(), ((z == prev) & train.to_numpy()).sum())
                < 0.04 * train.sum()
                for prev in seen
            ):
                continue
            seen.append(z)
            v = evaluate(y, mask, valid, test, binary, True)
            report["findings"].append(dict(rule=name, discovery=d, validation=v))
            if len(seen) >= 5:
                break
        for row in report["findings"]:
            v = row["validation"]
            row["stable"] = bool(
                v
                and v["delta"] * row["discovery"]["delta"] > 0
                and v["p"] * len(seen) < 0.05
            )
        report["findings"].sort(key=lambda f: not f["stable"])
        return log(
            "end",
            f"留出复验 {len(seen)} 条，{sum(r['stable'] for r in report['findings'])} 条通过方向及多重检验",
        )

    graph = StateGraph(Flow)
    for fn in [engineer, profile, associations, scan, cross, verify]:
        graph.add_node(fn.__name__, fn)
    graph.add_edge(START, "engineer")
    graph.add_edge("engineer", "profile")
    for name in ["profile", "scan"]:
        graph.add_conditional_edges(
            name, lambda s: END if s["step"] == "end" else s["step"]
        )
    graph.add_edge("associations", END)
    graph.add_edge("cross", "verify")
    graph.add_edge("verify", END)
    graph.compile().invoke({"step": "start"})
    return report
