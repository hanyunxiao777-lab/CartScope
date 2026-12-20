"""Audit descriptions for frozen feature recipes."""

from dataclasses import dataclass, asdict


@dataclass(frozen=True)
class FeatureSpec:
    name: str
    group: str
    window_days: int | None
    requires: list[str]
    formula: str
    dependencies: list[str]
    entity: str = "customer"
    missing_policy: str = "保留空值，训练集拟合填充值"


RULES = {
    "days_since": "截止日减去末次购买日",
    "gap_mean": "相邻购买日间隔均值",
    "gap_std": "购买日间隔总体标准差",
    "order_delta": "近30日订单数减前30日订单数",
    "recent_share": "近30日订单数 / 近90日订单数",
    "sku_count": "去重商品数",
    "units_per_order": "件数 / 订单数",
    "cancel_share": "取消单数 / 正向与取消单数之和",
    "amount": "订单金额合计",
    "aov": "订单金额均值",
    "maximum": "最大订单金额",
    "sd": "订单金额样本标准差",
    "avg_basket": "每单不同商品数的均值",
    "first_amt": "首单金额",
    "last_amt": "末单金额",
    "first_size": "首单商品种数",
    "last_size": "末单商品种数",
    "span": "首末单相隔天数",
    "last_relative": "末单金额 / 平均订单额",
    "sku_rate": "所购商品90日复购率均值",
    "max_rate": "所购商品复购率最大值",
    "mean_pop": "其他成熟买家数加一取对数的均值",
    "last_rate": "末单商品复购率均值",
    "rep_share": "购买两单及以上的商品比例",
    "top_share": "单个商品出现订单数的最高占比",
    "entropy": "商品订单频次自然对数熵",
    "weighted_rate": "商品订单频次加权复购率",
    "slope": "六个30日桶金额的线性斜率",
    "active_months": "非零金额桶数",
    "recent_amt_share": "近30日金额占比",
    "amt_change": "相邻两个30日桶金额差",
    "last90_share": "近90日金额占比",
    "gap_cv": "至少三个购买日的间隔标准差 / 均值",
    "overdue": "距末次购买天数 / 间隔均值",
    "median_gap": "间隔中位数",
    "last_gap": "末次间隔",
    "regularity_observed": "是否至少三个购买日",
    "alive": "BG/NBD 活跃概率",
    "purchase90": "BG/NBD 未来90日至少购买一次的概率",
    "observed_age": "距首个可见购买日天数",
    "repeat_days": "购买日数减一",
    "observed_span": "首末可见购买日跨度",
}
DEPS = {
    "overdue": ["days_since", "gap_mean"],
    "gap_cv": ["gap_std", "gap_mean"],
    "last_relative": ["last_amt", "aov"],
    "recent_share": ["orders_30", "orders_90"],
    "units_per_order": ["orders_180"],
    "cancel_share": ["orders_180"],
    "purchase90": ["alive"],
}


def describe(k, group):
    raw = ["customer", "invoice", "day", "kind"]
    if group in ("F4", "F5") or k in (
        "sku_count",
        "first_size",
        "last_size",
        "avg_basket",
    ):
        raw.append("sku")
    if (
        group in ("F2", "F3", "F6")
        and "size" not in k
        and k not in ("span", "avg_basket")
    ):
        raw.append("amount")
    if k == "units_per_order":
        raw.append("qty")
    days = None if group in ("F4", "F8", "F11") or k == "weighted_rate" else 180
    if k.startswith(("orders_", "active_days_")):
        days = int(k.split("_")[-1])
        formula = "不同订单数" if k.startswith("orders") else "不同购买日数"
    else:
        formula = RULES[k]
        days = {"order_delta": 60, "recent_share": 90, "amt_change": 60}.get(k, days)
    return asdict(FeatureSpec(k, group, days, raw, formula, DEPS.get(k, [])))
