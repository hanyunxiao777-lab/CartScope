"""Plan deltas. The model never supplies SQL, session IDs or file locations."""

import json
import re
from datetime import date, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..agents.retail_prompt import RETAIL_CONTEXT
from ..config import api_key

Metric = Literal[
    "net_sales", "gross_sales", "cancel_amount", "aov", "orders", "customers", "units"
]
Dimension = Literal[
    "period", "country", "customer", "sku", "month", "week", "day", "invoice"
]
METRICS = {
    "net_sales": "净销售额",
    "gross_sales": "销售总额",
    "cancel_amount": "取消金额",
    "aov": "客单价",
    "orders": "订单数",
    "customers": "购买人数",
    "units": "销售件数",
}
COUNTRIES = {
    "英国": "United Kingdom",
    "法国": "France",
    "德国": "Germany",
    "荷兰": "Netherlands",
    "澳大利亚": "Australia",
    "日本": "Japan",
    "西班牙": "Spain",
    "葡萄牙": "Portugal",
    "意大利": "Italy",
    "瑞士": "Switzerland",
    "瑞典": "Sweden",
    "比利时": "Belgium",
    "爱尔兰": "EIRE",
    "挪威": "Norway",
    "新加坡": "Singapore",
    "美国": "USA",
    "中国": "China",
}


class Delta(BaseModel):
    model_config = ConfigDict(extra="forbid")
    metrics: list[Metric] | None = Field(default=None, max_length=7)
    dimension: Dimension | None = None
    start: date | None = None
    end: date | None = None
    country: str | None = Field(default=None, max_length=96)
    exclude_country: str | None = Field(default=None, max_length=96)
    whole_order: bool | None = Field(
        default=None,
        description="仅统计含指定 SKU 的正向整单销售额，须指定 sku 与 gross_sales",
    )
    sku: str | None = Field(default=None, max_length=96)
    customer: str | None = Field(default=None, max_length=96)
    limit: int | None = Field(default=None, ge=1, le=100)
    comparison: Literal["mom", "yoy", "off"] | None = None
    operation: Literal["query", "diagnose", "retention"] | None = None
    cohort: Literal["clear", "same", "exclude", "top"] | None = None
    clarify: Literal["metric", "date", "unsupported"] | None = None


class Clarify(Exception):
    def __init__(self, field, options, message):
        self.detail = dict(field=field, options=list(options), message=message)
        super().__init__(message)


def month_start(d, n=0):
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    return date(y, m + 1, 1)


def month_end(d):
    return month_start(d, 1) - timedelta(days=1)


def parse_dates(q, first, last, parent, answers):
    if "全部时间" in q or "全时段" in q:
        return first, last
    iso = re.findall(r"\d{4}-\d{2}-\d{2}", q)
    if iso:
        return date.fromisoformat(iso[0]), date.fromisoformat(iso[-1])
    m = re.search(r"(?:最近|近)(\d+)个?月", q)
    if m:
        return month_start(last, 1 - int(m[1])), last
    if "上月" in q or "上个月" in q:
        return month_start(last, -1), month_start(last) - timedelta(days=1)
    if "本月" in q or "这个月" in q:
        return month_start(last), month_end(last)
    months = re.findall(r"(?:(\d{4})[年/-])?(\d{1,2})月", q)
    if months:

        def resolve(pair):
            y, n = pair
            mo = int(n)
            if not 1 <= mo <= 12:
                raise ValueError("月份无效")
            yr = y or answers.get("year") or months[0][0]
            if not yr and parent and parent["start"][:4] == parent["end"][:4]:
                yr = parent["start"][:4]
            if not yr:
                yrs = [
                    str(a)
                    for a in range(first.year, last.year + 1)
                    if first.strftime("%Y-%m")
                    <= f"{a}-{mo:02}"
                    <= last.strftime("%Y-%m")
                ]
                if len(yrs) != 1:
                    raise Clarify("year", yrs or [str(last.year)], "请确认年份")
                yr = yrs[0]
            return date(int(yr), mo, 1)

        a = resolve(months[0])
        return a, month_end(resolve(months[-1])) if len(months) > 1 and re.search(
            "至|到|~|—", q
        ) else month_end(a)
    year = re.search(r"(\d{4})年", q)
    if year:
        return date(int(year[1]), 1, 1), date(int(year[1]), 12, 31)
    return None, None


def local_delta(q, first, last, parent, answers):
    d = Delta()
    if re.search(
        "广告|投放|利润|成本|转化率|毛利|库存|访问量|退款原因|渠道|天气|点击率", q
    ):
        d.clarify = "unsupported"
        return d
    diag = bool(
        re.search("为什么|为何|原因|诊断|归因|复盘|下降|下跌|下滑|贡献|跌了|增长了", q)
    )
    d.operation = "diagnose" if diag else "retention" if "留存" in q else "query"
    keys = [
        ("net_sales", "净|扣掉取消|扣除取消"),
        ("gross_sales", "正向|毛销售|销售总额"),
        ("cancel_amount", "取消金额|取消额"),
        ("aov", "客单价"),
        ("orders", "订单数|多少单|订单量"),
        ("units", "件数|销量"),
        ("customers", "人数|客户数|买家数"),
    ]
    d.metrics = [k for k, p in keys if re.search(p, q)] or None
    if not d.metrics and (
        re.search("销售|卖得|最好|营收|金额|业绩", q)
        or (not parent and not diag and "留存" not in q)
    ):
        d.clarify = "metric"
    if diag and not d.metrics and not d.clarify:
        d.metrics = ["net_sales"]
    if "同比" in q:
        d.comparison = "yoy"
    elif re.search("环比|上期|对比|相比|比上|较上|月比", q):
        d.comparison = "mom"
    elif "不比较" in q or "取消对比" in q:
        d.comparison = "off"
    if "所有国家" in q or "全部国家" in q or "全店" in q:
        d.country = ""
    else:
        d.country = next(
            (en for zh, en in COUNTRIES.items() if zh in q or en.lower() in q.lower()),
            None,
        )
    for field, word in [
        ("sku", "商品编号|商品编码|SKU"),
        ("customer", "客户编号|客户号|客户ID"),
    ]:
        hit = re.search("(?:" + word + r")\s*[:：]?\s*([A-Za-z0-9_-]+)", q, re.I)
        if hit:
            setattr(d, field, hit[1])
    if re.search("整单|整笔订单", q):
        hit = re.search(
            r"(?:商品(?:编号|编码)?|SKU)\s*[:：]?\s*([A-Za-z0-9_-]+)", q, re.I
        )
        if not hit or not d.metrics:
            raise ValueError("请指定商品编码与正向整单销售额")
        d.sku = hit[1]
        d.whole_order = True
    n = re.search(r"(?:前|top)\s*(\d+|[一二三四五六七八九十])", q, re.I)
    if n:
        d.limit = int(n[1]) if n[1].isdigit() else "零一二三四五六七八九十".index(n[1])
    if re.search("全部客户|所有客户|恢复全店|清空名单", q):
        d.cohort = "clear"
    elif re.search("排除|剔除|去掉", q):
        d.cohort = "exclude"
    elif re.search("这批|这些|这五|那五|这几|这组|刚才|那批|同一批|还是这|只看他们", q):
        d.cohort = "same"
    for dim, pat in [
        ("week", "按周|每周|周趋势"),
        ("day", "按天|按日|每天|日趋势"),
        ("month", "按月|每月|月趋势|月度趋势"),
        ("invoice", "按订单|订单明细"),
        ("sku", "按商品|按产品|商品排行|商品排名|哪些商品|商品.*前|前.*商品|按SKU"),
        ("country", "按国家|各国|国家排名|哪些国家|各市场|国家.*前|前.*国家"),
        (
            "customer",
            "按客户|客户排名|客户排行|大客户|哪些客户|客户.*前|前.*客户|前.*家|全部客户",
        ),
        ("period", "总计|合计|汇总"),
    ]:
        if re.search(pat, q, re.I):
            d.dimension = dim
            break
    if (
        d.cohort == "exclude"
        and d.country
        and any(
            prefix + zh in q for prefix in ("去掉", "排除", "剔除") for zh in COUNTRIES
        )
    ):
        d.exclude_country, d.country = d.country, ""
        d.cohort = "same" if parent.get("saved_id") else None
    if d.cohort == "exclude" and n:
        d.dimension = "period"
    d.start, d.end = parse_dates(q, first, last, parent, answers)
    if re.search("趋势|走势", q) and not d.dimension:
        d.dimension = "month"
    if not parent and not d.start and (diag or d.comparison):
        d.start, d.end = month_start(last, -1), month_start(last) - timedelta(days=1)
    return d


def model_delta(cfg, q, last, parent, answers):
    from langchain_openai import ChatOpenAI

    key = api_key(cfg)
    if not key:
        raise ValueError("未配置 " + cfg.key_env)
    if re.search(r"客户号|客户编号|客户ID|@|\d{5,}|sk-", q, re.I):
        raise ValueError("问题含敏感标识，请改用本地模式")
    chat = ChatOpenAI(
        model=cfg.model,
        api_key=key,
        base_url=cfg.endpoint,
        timeout=cfg.tool_timeout,
        max_retries=0,
        temperature=0,
    )
    scope = {
        k: parent[k]
        for k in ("metrics", "start", "end", "dimension", "comparison")
        if k in parent
    }
    prompt = RETAIL_CONTEXT + (
        "你负责将当前经营问题转换为查询计划。只输出一个 JSON 对象，符合给定 schema。只填用户明确修改的字段。"
        "禁止生成 SQL。销售额未区分正向和净额时 clarify=metric。同比 yoy，环比 mom。"
        "日期含首尾，上月指数据截止日的上个自然月。只有交易表，广告成本等用 unsupported。"
        "固定上轮名单用 same，剔除用 exclude。下降归因用 diagnose。"
        + json.dumps(Delta.model_json_schema(), ensure_ascii=False)
    )
    messages = [
        ("system", prompt),
        (
            "user",
            json.dumps(
                dict(question=q, last=str(last), scope=scope, answers=answers),
                ensure_ascii=False,
            ),
        ),
    ]
    tokens = 0
    for attempt in range(2):
        msg = chat.invoke(messages, response_format={"type": "json_object"})
        tokens += (msg.usage_metadata or {}).get("input_tokens", 0)
        try:
            return Delta.model_validate_json(msg.content), dict(
                model=cfg.model, input_tokens=tokens, repairs=attempt, prompt="plan-v4"
            )
        except ValidationError:
            messages.append(
                ("user", "上一次输出未通过结构校验。仅返回符合 schema 的 JSON 对象。")
            )
    raise ValueError("模型未返回有效分析计划")


def plan(
    cfg, q, summary, parent=None, answers=None, allow_hosted=False, *, supplied=None
):
    parent = parent or {}
    if parent.get("operation") in ("sql", "insight"):
        parent = dict(parent, dimension="period", metrics=["net_sales"])
    answers = answers or {}
    first, last = map(date.fromisoformat, (summary["first"], summary["last"]))
    if supplied is not None:
        delta, usage = supplied, {}
    elif cfg.mode == "hosted":
        if not allow_hosted:
            raise ValueError("本轮尚未授权发送问题与脱敏条件")
        delta, usage = model_delta(cfg, q, last, parent, answers)
    else:
        delta = local_delta(q, first, last, parent, answers)
        usage = dict(model="demo", input_tokens=0)
    d = Delta.model_validate(delta.model_dump()).model_dump(exclude_none=True)
    if d.get("cohort") == "same" and not (
        parent.get("saved_id") or parent.get("cohort_id")
    ):
        raise ValueError("当前分支没有明确名单，请先选取客户")
    if d.get("clarify") == "unsupported":
        raise ValueError("交易记录不足以判断此问题，请补充所需的业务数据")
    if d.get("clarify") == "date" and not answers.get("range"):
        raise Clarify("range", ["上月", "全部时间"], "请确认时间范围")
    if answers.get("range"):
        d["start"], d["end"] = parse_dates(
            answers["range"], first, last, parent, answers
        )
    if answers.get("metric"):
        d["metrics"] = [answers["metric"]]
    elif d.get("clarify") == "metric":
        raise Clarify(
            "metric", ["net_sales", "gross_sales", "orders", "aov"], "请确认销售口径"
        )
    op = d.get("operation", "query")
    comparison = d.get("comparison", parent.get("comparison", "off"))
    if d.get("operation") == "retention":
        if any(
            d.get(k) for k in ["country", "sku", "customer", "start", "end", "cohort"]
        ):
            raise ValueError("留存暂只支持全店全部月份")
        return dict(
            operation="retention",
            dimension="month",
            start=str(first),
            end=str(last),
            metrics=["customers"],
            comparison="off",
            reset_members=True,
        ), usage
    if d.get("dimension") in ("day", "week", "month"):
        if d.get("comparison") in ("mom", "yoy"):
            raise ValueError("请先查询单期趋势，再单独按月比较汇总值")
        comparison = "off"
    if op == "diagnose" and comparison == "off":
        comparison = "mom"
    start = d.get("start") or date.fromisoformat(parent.get("start", str(first)))
    end = d.get("end") or date.fromisoformat(parent.get("end", str(last)))
    if start > end or end < first or start > last:
        raise ValueError("日期不在已发布版本范围内")
    if end > last or start < first:
        if "partial" not in answers:
            raise Clarify(
                "partial", ["同期可用天数", "上个完整月"], "期间覆盖不完整，请确认"
            )
        if answers["partial"] == "上个完整月":
            start, end = month_start(last, -1), month_start(last) - timedelta(days=1)
        else:
            start, end = max(start, first), min(end, last)
    p = dict(
        metrics=d.get("metrics") or parent.get("metrics") or ["net_sales"],
        operation=op,
        dimension=d.get("dimension", parent.get("dimension", "period")),
        country=d.get("country", parent.get("country")),
        exclude_country=d.get(
            "exclude_country", None if "country" in d else parent.get("exclude_country")
        ),
        sku=d.get("sku", parent.get("sku")),
        whole_order=d.get(
            "whole_order", False if "sku" in d else parent.get("whole_order", False)
        ),
        customer=d.get("customer", parent.get("customer")),
        start=str(start),
        end=str(end),
        comparison=comparison,
        cohort_id=parent.get("cohort_id"),
        exclude=parent.get("exclude", False),
    )
    if p["whole_order"] and (
        not p["sku"] or p["metrics"] != ["gross_sales"] or op != "query"
    ):
        raise ValueError("整单范围仅支持指定商品的销售总额")
    if comparison != "off":
        shift = -12 if comparison == "yoy" else -1

        def prev(x):
            m = month_start(x, shift)
            return m.replace(day=min(x.day, month_end(m).day))

        a, b = prev(start), prev(end)
        if end == month_end(end):
            b = month_end(b)
        if a < first or b >= start:
            raise ValueError("比较期覆盖不足或重叠，请指定单月进行比较")
        p.update(base_start=str(a), base_end=str(b))
    if d.get("cohort") == "clear":
        p["reset_members"] = True
        p.update(cohort_id=None, exclude=False, customer=None)
    if d.get("cohort") in ("same", "exclude"):
        cid = parent.get("saved_id") or parent.get("cohort_id")
        if not cid and not (d.get("limit") and d["cohort"] == "exclude"):
            raise ValueError("当前分支没有明确名单，请先选取客户")
        p.update(cohort_id=cid, exclude=d["cohort"] == "exclude")
        if not cid:
            p["freeze_n"] = d["limit"]
    if p["exclude_country"] and p["country"] == p["exclude_country"]:
        p["country"] = ""
    if p["dimension"] in ("customer", "country", "invoice", "sku"):
        if d.get("cohort") != "clear" or d.get("limit"):
            old_limit = (
                parent.get("limit", 10)
                if p["dimension"] == parent.get("dimension")
                else 10
            )
            p["limit"] = d.get("limit", old_limit)
    if op == "diagnose":
        if "net_sales" not in p["metrics"]:
            p["metrics"] = [*p["metrics"], "net_sales"]
        p["dimension"] = "period"
        p.pop("limit", None)
    return p, usage
