"""A version-scoped, read-only analytical SQLite snapshot for model queries."""

import difflib
import hashlib
import math
import os
import re
import sqlite3
import time
from contextlib import closing

from sqlalchemy import select
from sqlglot import exp, parse
from sqlglot.errors import SqlglotError

from ..store import lines, uid

CATALOG = {
    "sales": (
        "一行一张发票。正向销售、取消、净额、订单、客单价、客户、市场、趋势",
        "order_key buyer_key day country kind amount units",
    ),
    "items": (
        "一行一条商品明细。商品、销量、单价、件数、SKU、购物篮、产品组合",
        "order_key buyer_key day country kind sku price amount units",
    ),
    "products": ("每个 SKU 一行。商品名称、品名、描述、类别线索", "sku title"),
    "buyers": (
        "每个可识别客户一行。首购、复购、新客、留存、购买频次、活跃周期",
        "buyer_key first_day last_day orders",
    ),
}
LINKS = [
    (
        "items",
        "sales",
        "items.order_key = sales.order_key",
        "N:1，订单金额按销售表单独聚合",
    ),
    ("items", "products", "items.sku = products.sku", "N:1"),
    ("sales", "buyers", "sales.buyer_key = buyers.buyer_key", "N:1，匿名为空"),
    ("items", "buyers", "items.buyer_key = buyers.buyer_key", "N:1，匿名为空"),
]
FUNCTIONS = set(
    "sum avg count min max abs round coalesce nullif ifnull substr substring strftime date julianday cast lower upper length trim replace instr like total row_number rank dense_rank lag lead first_value last_value percent_rank ntile iif".split()
)


class Rejected(ValueError):
    """Policy failure, never resubmit to the model."""


class Repairable(ValueError):
    """Recoverable SQL defect with safe feedback."""


def link(terms):
    def tokens(s):
        words = set(re.findall(r"[a-zA-Z_]+", s.lower()))
        words.update(re.findall(r"(?=([\u4e00-\u9fff]{2}))", s))
        return words

    probe = tokens(terms)
    score = {k: len(probe & tokens(" ".join([k, *v]))) for k, v in CATALOG.items()}
    chosen = {k for k, s in score.items() if s}
    if not chosen:
        chosen = set(CATALOG)
    if "products" in chosen:
        chosen.add("items")
    if "buyers" in chosen and "items" not in chosen:
        chosen.add("sales")
    return dict(
        tables={
            k: dict(grain=CATALOG[k][0], columns=CATALOG[k][1].split())
            for k in sorted(chosen, key=lambda k: (-score[k], k))
        },
        joins=[
            (expr, card) for a, b, expr, card in LINKS if a in chosen and b in chosen
        ],
        meanings="day 是 YYYY-MM-DD。amount 与 price 为正的英镑金额，units 为绝对件数。kind 取 sale 或 cancel。净额按正向减取消。buyers 统计期为当前筛选范围。",
    )


def snapshot(db, v):
    """Use a different file per immutable published version. Never attach the app DB."""
    stats = db.dataset(v)
    folder = db.cfg.home / "analysis"
    folder.mkdir(exist_ok=True)
    path = folder / (v + "-v2.sqlite")
    if path.exists():
        return path
    tmp = folder / (uid() + ".tmp")
    c = lines.c
    stmt = select(
        c.invoice,
        c.customer,
        c.day,
        c.country,
        c.kind,
        c.sku,
        c.title,
        c.price,
        c.amount,
        c.qty,
    ).where(c.v == v)
    try:
        with closing(sqlite3.connect(tmp)) as sc, db.business.connect() as src:
            sc.execute("PRAGMA journal_mode=OFF")
            sc.execute("PRAGMA synchronous=OFF")
            sc.execute(
                "CREATE TABLE _items(order_key TEXT,buyer_key TEXT,day TEXT,country TEXT,kind TEXT,sku TEXT,title TEXT,price INTEGER,amount INTEGER,units INTEGER)"
            )
            buyers, orders = {}, {}

            def token(cache, value):
                if value is None:
                    return None
                if value not in cache:
                    cache[value] = hashlib.sha256(
                        (v + "|" + value).encode()
                    ).hexdigest()[:24]
                return cache[value]

            for part in (
                src.execution_options(stream_results=True)
                .execute(stmt)
                .partitions(10000)
            ):
                sc.executemany(
                    "INSERT INTO _items VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        (token(orders, r[0]), token(buyers, r[1]), *r[2:9], abs(r[9]))
                        for r in part
                    ),
                )
            sc.execute("CREATE INDEX d ON _items(day,country)")
            sc.execute("CREATE INDEX k ON _items(sku,day)")
            sc.execute("CREATE INDEX o ON _items(order_key)")
            sc.execute("CREATE INDEX b ON _items(buyer_key,day)")
            sc.execute("""CREATE TABLE _sales AS SELECT order_key,buyer_key,day,country,kind,
                       sum(amount) amount,sum(units) units FROM _items GROUP BY order_key,buyer_key,day,country,kind""")
            sc.execute("CREATE UNIQUE INDEX invoice ON _sales(order_key)")
            sc.execute("CREATE INDEX sale_day ON _sales(day,country)")
            sc.execute("CREATE INDEX sale_buyer ON _sales(buyer_key,day)")
            n = sc.execute("SELECT count(*) FROM _items").fetchone()[0]
            if n != stats["counts"]["sale"] + stats["counts"]["cancel"]:
                raise ValueError("分析快照与已发布版本行数不一致")
            sc.commit()
        if not path.exists():
            os.replace(tmp, path)
        return path
    finally:
        tmp.unlink(missing_ok=True)


def validate(sql, *, grain=True):
    if not sql.strip() or len(sql) > 6000:
        raise Rejected("查询为空或过长")
    try:
        nodes = parse(sql, read="sqlite")
    except SqlglotError:
        raise Repairable("SQL 语法无法解析，请按 SQLite 方言重写")
    if len(nodes) != 1 or not isinstance(nodes[0], exp.Select):
        raise Rejected("仅允许单条 SELECT")
    root = nodes[0]
    if any(
        root.find(cls)
        for cls in (
            exp.DDL,
            exp.DML,
            exp.Into,
            exp.Command,
            exp.Placeholder,
            exp.Parameter,
        )
    ):
        raise Rejected("包含禁止操作或未绑定参数")
    if any(n.args.get("recursive") for n in root.find_all(exp.With)):
        raise Rejected("禁止递归查询")
    aliases = {cte.alias.lower() for cte in root.find_all(exp.CTE)}
    names = set()
    for t in root.find_all(exp.Table):
        name = t.name.lower()
        if (
            t.db
            or t.catalog
            or not isinstance(t.this, exp.Identifier)
            or name not in set(CATALOG) | aliases
        ):
            raise Rejected("只允许分析视图")
        names.add(name)
    if not names & CATALOG.keys():
        raise Rejected("缺少业务数据源")
    if any(
        isinstance(e, exp.Star) or (isinstance(e, exp.Column) and e.is_star)
        for e in root.expressions
    ):
        raise Repairable("请显式指定汇总列和别名")
    if not any(
        isinstance(n, exp.AggFunc)
        and (
            not n.find_ancestor(exp.Window)
            or (
                n.find_ancestor(exp.AggFunc)
                and n.find_ancestor(exp.Select).args.get("group")
            )
        )
        for n in root.walk()
    ):
        raise Repairable("需聚合查询，请以 SUM、COUNT 等汇总数据")
    for stmt in root.find_all(exp.Select):
        if not stmt.args.get("group") and any(
            fn.find_ancestor(exp.Select) is stmt and not fn.find_ancestor(exp.Window)
            for fn in stmt.find_all(exp.AggFunc)
        ):
            for expression in stmt.expressions:
                for col in expression.find_all(exp.Column):
                    if col.find_ancestor(exp.Select) is stmt and not col.find_ancestor(
                        exp.AggFunc
                    ):
                        raise Repairable(
                            "聚合结果包含非聚合字段，请明确 GROUP BY 或删除该字段"
                        )
        for join in stmt.args.get("joins", []):
            if not (join.args.get("on") or join.args.get("using")):
                raise Repairable("请指定关联键，禁止笛卡尔积")
    if grain:
        from ..analysis.grain import validate_grain

        validate_grain(root, Repairable)
    return names


def summary_fields(sql):
    """Expose numeric aggregates only for direct measures with no identifier dependencies."""
    root = parse(sql, read="sqlite")[0]
    if root.args.get("with_") or root.find(exp.Subquery):
        return []
    return [
        e.alias
        for e in root.expressions
        if e.alias
        and e.find(exp.AggFunc)
        and not e.find(exp.Window)
        and all(
            c.name.lower() in {"amount", "units", "price", "kind", "orders"}
            for c in e.find_all(exp.Column)
        )
    ]


def authorize(op, table, column, db, source):
    if op == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if op == sqlite3.SQLITE_READ:
        if table in CATALOG or (
            table in ("_sales", "_items", "_chosen") and source in CATALOG
        ):
            return sqlite3.SQLITE_OK
    if op == sqlite3.SQLITE_FUNCTION and (column or "").lower() in FUNCTIONS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _scope(sc, p, v, ids):
    # The server owns all view predicates. SQLite does not support bound values in CREATE VIEW.
    def quote(value):
        return sc.execute("SELECT quote(?)", (value,)).fetchone()[0]

    filters = [f"day BETWEEN {quote(p['start'])} AND {quote(p['end'])}"]
    if p.get("exclude_country"):
        filters.append("country<>" + quote(p["exclude_country"]))
    if p.get("whole_order"):
        filters.append(
            "kind='sale' AND order_key IN (SELECT order_key FROM _items WHERE kind='sale' AND sku="
            + quote(p["sku"])
            + ")"
        )
    for k in ("country", "sku"):
        if k == "sku" and p.get("whole_order"):
            continue
        if p.get(k):
            filters.append(k + "=" + quote(p[k]))

    def token(x):
        return hashlib.sha256((v + "|" + x).encode()).hexdigest()[:24]

    if p.get("customer"):
        filters.append("buyer_key=" + quote(token(p["customer"])))
    if p.get("cohort_id"):
        if not ids:
            raise Rejected("名单失效")
        sc.execute("CREATE TEMP TABLE _chosen(k TEXT PRIMARY KEY)")
        sc.executemany("INSERT INTO _chosen VALUES (?)", [(token(x),) for x in ids])
        filters.append(
            ("NOT " if p.get("exclude") else "")
            + "EXISTS (SELECT 1 FROM _chosen WHERE k=buyer_key)"
        )
    where = " AND ".join(filters)
    sc.execute(f"""CREATE TEMP VIEW items AS SELECT order_key,buyer_key,day,country,kind,sku,
                price/1000000.0 price,amount/1000000.0 amount,units FROM _items WHERE {where}""")
    if p.get("sku"):
        sc.execute("""CREATE TEMP VIEW sales AS SELECT order_key,buyer_key,day,country,kind,
                    sum(amount) amount,sum(units) units FROM items GROUP BY order_key,buyer_key,day,country,kind""")
    else:
        sc.execute(f"""CREATE TEMP VIEW sales AS SELECT order_key,buyer_key,day,country,kind,
                    amount/1000000.0 amount,units FROM _sales WHERE {where}""")
    sc.execute(
        f"""CREATE TEMP VIEW products AS SELECT sku,max(title) title FROM _items WHERE {where} GROUP BY sku"""
    )
    sc.execute("""CREATE TEMP VIEW buyers AS SELECT buyer_key,min(day) first_day,max(day) last_day,
                count(*) orders FROM sales WHERE buyer_key IS NOT NULL AND kind='sale' GROUP BY buyer_key""")


def execute(path, sql, p, v, ids, seconds=10, *, grain=True):
    validate(sql, grain=grain)
    deadline = time.monotonic() + seconds
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as sc:
        if hasattr(sqlite3, "SQLITE_DBCONFIG_DQS_DML"):
            sc.setconfig(sqlite3.SQLITE_DBCONFIG_DQS_DML, False)
        _scope(sc, p, v, ids)
        sc.execute("PRAGMA query_only=ON")
        sc.execute("PRAGMA trusted_schema=OFF")
        sc.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 250000)
        sc.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 48)
        sc.setlimit(sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 60)
        sc.set_progress_handler(lambda: int(time.monotonic() > deadline), 2000)
        sc.set_authorizer(authorize)
        try:
            cur = sc.execute(sql)
            keys = [q[0] for q in cur.description]
            if (
                len(keys) > 16
                or len(set(keys)) != len(keys)
                or any(
                    not re.fullmatch(
                        r"[A-Za-z_\u4e00-\u9fff][\w\u4e00-\u9fff]{0,47}", k
                    )
                    for k in keys
                )
            ):
                raise Repairable("每个结果列用不同的短名称 AS 显式命名")
            records = cur.fetchmany(5001)
        except sqlite3.DatabaseError as e:
            msg = str(e)
            if "authorized" in msg or "prohibited" in msg:
                raise Rejected("查询尝试访问未授权数据或函数") from None
            if "interrupted" in msg:
                raise Repairable("查询超时，请缩小范围或简化连接") from None
            field = re.search(r"(no such column|ambiguous column name): ([\w.]+)", msg)
            if field:
                candidates = sorted(
                    {k for _, cols in CATALOG.values() for k in cols.split()}
                )
                near = difflib.get_close_matches(
                    field[2].split(".")[-1], candidates, 3, cutoff=0.35
                )
                raise Repairable(
                    f"{field[1]}: {field[2][:80]}，可能的字段 {near}"
                ) from None
            raise Repairable("SQLite 执行失败，请核对列别名、函数和分组粒度") from None
    if len(records) > 5000:
        raise Repairable("结果超过 5000 行，请聚合或明确指定排序与 LIMIT")
    if any(
        isinstance(x, bytes)
        or isinstance(x, float)
        and not math.isfinite(x)
        or isinstance(x, str)
        and len(x) > 300
        for r in records
        for x in r
    ):
        raise Rejected("结果值过长或类型无效")
    return [dict(zip(keys, r)) for r in records]
