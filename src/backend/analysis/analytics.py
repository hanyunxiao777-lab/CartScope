"""Read-only analytics. SQL fragments come exclusively from the catalog below."""

from datetime import date
from decimal import ROUND_HALF_UP
from decimal import Decimal as D

from sqlalchemy import text
from sqlglot import exp, parse

from ..datasets.ingest import SCALE

MONEY = {"gross_sales", "cancel_amount", "net_sales", "aov"}
COLUMNS = ("gross", "cancels", "orders", "customers", "units", "n")


def fmt(x):
    return (
        format(D(x).quantize(D("0.01"), rounding=ROUND_HALF_UP), "f")
        if x is not None
        else None
    )


def pct(delta, base):
    return fmt(D(100) * delta / base) if base > 0 else None


def metrics(raw):
    g, c, n, b, u, _ = [D(raw.get(k, 0)) for k in COLUMNS]
    return dict(
        gross_sales=g / SCALE,
        cancel_amount=c / SCALE,
        net_sales=(g - c) / SCALE,
        aov=g / SCALE / n if n else None,
        orders=n,
        customers=b,
        units=u,
    )


def serialize(k, v):
    return fmt(v) if k in MONEY else int(v) if v is not None else None


def guard(sql, dialect="postgres"):
    nodes = parse(sql, read=dialect)
    if len(nodes) != 1 or not isinstance(nodes[0], exp.Select):
        raise ValueError("仅接受受控查询")
    if any(
        t.name not in ("da_line", "da_member") for t in nodes[0].find_all(exp.Table)
    ):
        raise ValueError("未登记数据表")
    if "l.v = :v" not in sql or any(
        nodes[0].find(t) for t in (exp.DDL, exp.DML, exp.Into)
    ):
        raise ValueError("禁止写入或跨版本访问")


class Query:
    def __init__(self, db, v, p, notify):
        self.db, self.v, self.p, self.notify = db, v, p, notify
        self.evidence = []
        self.cache = {}

    def run(self, dim, scope=None, exclude=False, include_anonymous=False):
        p = self.p
        key = (dim, tuple(scope or []), exclude, include_anonymous)
        if key in self.cache:
            return self.cache[key]
        if len(self.evidence) >= 8:
            raise ValueError("已达单轮调查上限")
        self.notify("run_query", dict(dimension=dim, index=len(self.evidence) + 1))
        args = {"v": self.v, "start": p["start"], "end": p["end"]}
        where = ["l.v = :v"]
        for k in ["country", "sku", "customer"]:
            if k == "sku" and p.get("whole_order"):
                args[k] = p[k]
                where.append(
                    "l.kind='sale' AND l.invoice IN (SELECT f.invoice FROM da_line f WHERE f.v=:v AND f.kind='sale' AND f.sku=:sku)"
                )
                continue
            if p.get(k):
                where.append(f"l.{k} = :{k}")
                args[k] = p[k]
        if p.get("exclude_country"):
            where.append("l.country <> :exclude_country")
            args["exclude_country"] = p["exclude_country"]
        span = "l.day BETWEEN :start AND :end"
        period = "'current'"
        if p.get("base_start"):
            args.update(base_start=p["base_start"], base_end=p["base_end"])
            where.append("(" + span + " OR l.day BETWEEN :base_start AND :base_end)")
            period = f"CASE WHEN {span} THEN 'current' ELSE 'base' END"
        else:
            where.append(span)
        if p.get("cohort_id"):
            args["cid"] = p["cohort_id"]
            where.append(
                ("NOT " if p["exclude"] else "")
                + "EXISTS (SELECT 1 FROM da_member m WHERE m.cid=:cid AND m.customer=l.customer)"
            )
        if scope is not None:
            if not scope:
                raise ValueError("空名单不能替换为全量")
            params = {f"id{i}": s for i, s in enumerate(scope)}
            args.update(params)
            clause = "l.customer IN (" + ",".join(":" + k for k in params) + ")"
            where.append(
                "(l.customer IS NULL OR NOT " + clause + ")" if exclude else clause
            )
        if dim == "customer" and not include_anonymous:
            where.append("l.customer IS NOT NULL")
        field = {
            "period": "'合计'",
            "day": "l.day",
            "month": "substr(l.day,1,7)",
            "week": "l.day",
            "customer": "coalesce(l.customer,'(匿名)')",
            "country": "l.country",
            "sku": "l.sku",
            "invoice": "l.invoice",
            "buyer_type": """CASE WHEN l.customer IS NULL THEN '匿名'
              WHEN EXISTS (SELECT 1 FROM da_line h WHERE h.v=l.v AND h.customer=l.customer
                AND h.kind='sale' AND h.day < l.day) THEN '老客' ELSE '首次可见购买' END""",
        }[dim]
        if dim == "week":
            field = {
                "sqlite": "date(l.day,'-6 days','weekday 1')",
                "postgresql": "to_char(date_trunc('week',cast(l.day as date)),'YYYY-MM-DD')",
                "mysql": "cast(date_sub(l.day,interval weekday(l.day) day) as char)",
            }[self.db.business.dialect.name]
        sql = f"""SELECT {period} AS span_key, {field} AS entity,
          SUM(CASE WHEN l.kind='sale' THEN l.amount ELSE 0 END) AS gross,
          SUM(CASE WHEN l.kind='cancel' THEN l.amount ELSE 0 END) AS cancels,
          COUNT(DISTINCT CASE WHEN l.kind='sale' THEN l.invoice END) AS orders,
          COUNT(DISTINCT CASE WHEN l.kind='sale' THEN l.customer END) AS customers,
          SUM(CASE WHEN l.kind='sale' THEN l.qty ELSE 0 END) AS units,
          COUNT(*) AS n FROM da_line l WHERE {" AND ".join(where)} GROUP BY 1,2"""
        if self.db.business.dialect.name == "mysql" and dim == "week":
            sql = sql.replace(
                field,
                "date_format(date_sub(l.day,interval weekday(l.day) day),'%Y-%m-%d')",
            )
        guard(
            sql, {"mysql": "mysql", "sqlite": "sqlite"}.get(self.db.business.dialect.name, "postgres")
        )
        records = self.db.readonly(
            text(sql),
            args,
            limit=100000 if dim in ("customer", "sku", "invoice") else 5000,
        )
        grouped = {"current": {}, "base": {}}
        for r in records:
            grouped[r["span_key"]][r["entity"]] = {k: int(r[k]) for k in COLUMNS}
        self.cache[key] = grouped
        self.evidence.append(
            dict(sql=sql, params=args, dimension=dim, rows=len(records), raw=grouped)
        )
        return grouped


def display(p, groups):
    now, base = groups["current"], groups["base"]
    dim = p["dimension"]
    compare = bool(p.get("base_start"))
    entities = sorted(set(now) | set(base))
    if compare and dim == "period" and (not now or not base):
        if not now:
            return []
        compare = False
    main = p["metrics"][0]
    if dim in ("sku", "country", "customer", "invoice"):

        def rank(key):
            val = metrics(now.get(key, {}))[main]
            return (val is None, -val if val is not None else 0, key)

        entities.sort(key=rank)
    rows = []
    total = D(0)
    for i, key in enumerate(entities[: p.get("limit", 5000)]):
        r = {"entity": key}
        cur, old = metrics(now.get(key, {})), metrics(base.get(key, {}))
        for k in p["metrics"]:
            r[k] = serialize(k, cur[k])
            if compare:
                r["base_" + k] = serialize(k, old[k])
                if cur[k] is not None and old[k] is not None:
                    diff = cur[k] - old[k]
                    r["delta_" + k] = serialize(k, diff)
                    r["pct_" + k] = pct(diff, old[k])
                else:
                    r["delta_" + k] = r["pct_" + k] = None
        if dim in ("day", "week", "month") and main in (
            "net_sales",
            "gross_sales",
            "cancel_amount",
            "orders",
            "units",
        ):
            total += cur[main]
            r["running_" + main] = serialize(main, total)
        rows.append(r)
    return rows


def attribution(groups, metric="net_sales"):
    now, base = groups["current"], groups["base"]
    changes = []
    for key in set(now) | set(base):
        a, b = metrics(base.get(key, {}))[metric], metrics(now.get(key, {}))[metric]
        changes.append((key, b - a))
    changes.sort(key=lambda x: (-abs(x[1]), x[0]))
    top = changes[:3]
    if len(changes) > 3:
        top.append(("其他", sum(x[1] for x in changes[3:])))
    return [dict(name=k, change=fmt(v)) for k, v in top]


def decompose(groups):
    if not groups["base"] or not groups["current"]:
        return dict(note="有一期没有记录，无法确认变化。")
    old, new = (metrics(groups[k]["合计"]) for k in ("base", "current"))
    delta = new["net_sales"] - old["net_sales"]
    gross = new["gross_sales"] - old["gross_sales"]
    cancel = new["cancel_amount"] - old["cancel_amount"]
    data = dict(
        net_change=fmt(delta),
        gross_change=fmt(gross),
        cancel_effect=fmt(-cancel),
        note="净额未下降，已核对提问前提。"
        if delta >= 0
        else "以下是金额分解，原因还需业务记录验证。",
    )
    if old["orders"] and new["orders"]:
        data.update(
            order_effect=fmt((new["orders"] - old["orders"]) * old["aov"]),
            aov_effect=fmt(new["orders"] * (new["aov"] - old["aov"])),
        )
    else:
        data["order_note"] = "单期无正向订单，仅比较销售额"
    return data


def diagnose(query, groups):
    """Offline demo only. Hosted sessions let the model decide which tools to call."""
    p = query.p
    data = decompose(groups)
    if "net_change" not in data or D(data["net_change"]) >= 0:
        return data
    old, new = (metrics(groups[k]["合计"]) for k in ("base", "current"))
    cancel = new["cancel_amount"] - old["cancel_amount"]
    if new["orders"] < old["orders"]:
        data["buyers"] = attribution((yield ("buyer_type",)), "orders")
    if new["aov"] and old["aov"] and new["aov"] < old["aov"]:
        data["basket"] = [
            dict(
                items_per_order=fmt(x["units"] / x["orders"]),
                unit_price=fmt(x["gross_sales"] / x["units"]),
            )
            for x in (old, new)
        ]
        data["products"] = attribution((yield ("sku",)), "gross_sales")
    if cancel > 0:
        data["cancellations"] = attribution(
            (yield ("country" if not p.get("country") else "sku",)), "cancel_amount"
        )
        invoices = yield ("invoice",)
        data["cancel_invoices"] = sorted(
            [
                dict(invoice=k, amount=fmt(D(v["cancels"]) / SCALE))
                for k, v in invoices["current"].items()
                if v["cancels"]
            ],
            key=lambda x: (-D(x["amount"]), x["invoice"]),
        )[:3]
    if not p.get("cohort_id") and not p.get("freeze_n") and len(query.evidence) <= 6:
        customers = yield ("customer",)
        selected = sorted(
            (k for k, v in customers["base"].items() if v["gross"]),
            key=lambda k: (-customers["base"][k]["gross"], k),
        )[:5]
        if selected:
            rest = yield ("period", selected, True)
            data["selected"] = selected
            for span in ["base", "current"]:
                group = customers[span]
                part = sum(
                    (metrics(group.get(k, {}))["net_sales"] for k in selected), D(0)
                )
                other = metrics(rest[span].get("合计", {}))["net_sales"]
                data[span] = dict(top=fmt(part), rest=fmt(other))
            data["rest_delta"] = fmt(
                D(data["current"]["rest"]) - D(data["base"]["rest"])
            )
            data["top_delta"] = fmt(D(data["current"]["top"]) - D(data["base"]["top"]))
    return data


def retention(db, v, summary):
    sql = """SELECT l.customer AS buyer, substr(l.day,1,7) AS mo FROM da_line l
       WHERE l.v = :v AND l.kind='sale' AND l.customer IS NOT NULL GROUP BY 1,2 ORDER BY 1,2"""
    guard(sql)
    rows = db.readonly(text(sql), {"v": v}, limit=500000)
    first, cohorts = {}, {}
    for r in rows:
        m = r["mo"]
        c = r["buyer"]
        origin = first.setdefault(c, m)
        cohorts.setdefault(origin, {}).setdefault(m, []).append(c)
    last = date.fromisoformat(summary["last"])
    out = []
    for origin, months in cohorts.items():
        from ..agents.planning import month_end, month_start

        start = date.fromisoformat(origin + "-01")
        n = len(months[origin])
        for i in range((last.year - start.year) * 12 + last.month - start.month + 1):
            t = month_start(start, i)
            ids = months.get(str(t)[:7], [])
            mature = month_end(t) <= last
            out.append(
                dict(
                    entity=origin,
                    offset=i,
                    count=len(ids) if mature else None,
                    size=n,
                    rate=pct(D(len(ids)), D(n)) if mature else None,
                )
            )
    return sorted(out, key=lambda r: (r["entity"], r["offset"])), dict(
        sql=sql, params={"v": v}, raw=cohorts
    )
