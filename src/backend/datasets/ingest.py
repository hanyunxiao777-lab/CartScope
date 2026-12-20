"""Versioned Online Retail II ingestion, preserving row multiplicity."""

import hashlib
import re
import time
import zipfile
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation

from openpyxl import load_workbook
from sqlalchemy import delete, func, insert, select, update

from ..store import datasets, digest, lines

SCALE = 1000000
ALIASES = {
    "invoice": ("invoice", "invoiceno"),
    "sku": ("stockcode", "sku"),
    "title": ("description", "title"),
    "price": ("price", "unitprice"),
    "qty": ("quantity", "qty"),
    "stamp": ("invoicedate", "date"),
    "customer": ("customerid", "customer"),
    "country": ("country",),
}


for field, labels in {
    "invoice": ("订单编号", "订单号", "原订单号"),
    "sku": ("商品编号", "商品编码"),
    "title": ("商品名称", "品名"),
    "price": ("单价", "成交单价"),
    "qty": ("数量", "购买数量"),
    "stamp": ("下单时间", "订单日期", "交易时间", "日期"),
    "customer": ("客户编号", "客户id", "用户id", "客户号"),
    "country": ("国家", "市场", "地区"),
}.items():
    ALIASES[field] += labels


def read_csv(path):
    import csv
    import pathlib
    import tempfile

    from openpyxl import Workbook

    with tempfile.TemporaryDirectory() as folder:
        target = pathlib.Path(folder) / "converted.xlsx"
        wb = Workbook(write_only=True)
        ws = wb.create_sheet("CSV")
        with path.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.reader(f):
                if len(row) > 128 or any(c.startswith("=") for c in row):
                    raise ValueError("CSV 不支持公式或超过 128 列")
                ws.append(row)
        wb.save(target)
        yield target


def string(x):
    if isinstance(x, float) and x.is_integer():
        return str(int(x))
    return "" if x is None else str(x).strip()


OPTIONAL = ("customer", "country", "title")


def preview_headers(path):
    import csv

    if path.suffix == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as f:
            header = next(csv.reader(f), ())
    else:
        inspect_file(path)
        book = load_workbook(path, read_only=True, keep_links=False)
        try:
            header = next(book.worksheets[0].iter_rows(values_only=True), ())
        finally:
            book.close()
    names = [string(x) for x in header if string(x)]
    if not names or len(names) > 128 or any(len(x) > 256 for x in names):
        raise ValueError("请检查首行表头，支持 1 至 128 列，每列最多 256 字")
    unique = [x for x in names if names.count(x) == 1]
    suggested = {}
    ambiguous = []
    for key, labels in ALIASES.items():
        hits = [x for x in names if re.sub(r"[\s_]+", "", x.lower()) in labels]
        if len(hits) > 1:
            ambiguous.append(key)
        suggested[key] = hits[0] if len(hits) == 1 else ""
    return dict(
        ambiguous=ambiguous,
        headers=unique,
        repeated=sorted(set(names) - set(unique)),
        suggested=suggested,
        required=[k for k in ALIASES if k not in OPTIONAL],
    )


def columns(row, overrides):
    names = [re.sub(r"[\s_]+", "", string(v).lower()) for v in row]
    result = {}
    for key, labels in ALIASES.items():
        hits = [i for i, name in enumerate(names) if name in labels]
        if key in OPTIONAL and overrides.get(key) == "":
            continue
        if key in overrides:
            hits = [i for i, name in enumerate(row) if string(name) == overrides[key]]
        if not hits and key in OPTIONAL and key not in overrides:
            continue
        if len(hits) != 1:
            raise ValueError("缺失或重名列 " + key + "，请检查映射")
        result[key] = hits[0]
    if len(set(result.values())) != len(result):
        raise ValueError("列映射重复")
    return result


def parse(d, *, retail_prefix=True):
    if not d["invoice"] or not d["sku"]:
        raise ValueError("缺编号")
    if any(len(d[k]) > 96 for k in ["invoice", "sku", "country", "customer"]):
        raise ValueError("字段过长")
    try:
        t = datetime.fromisoformat(d["stamp"])
        if t.tzinfo:
            raise ValueError
    except ValueError:
        raise ValueError("非法交易时间")
    try:
        q = Decimal(d["qty"])
        price = Decimal(d["price"]) * SCALE
        if not (
            q.is_finite()
            and price.is_finite()
            and abs(q) < 10**10
            and 0 < price < 10**16
            and abs(q * price) < 10**18
            and q == int(q)
            and price == int(price)
        ):
            raise InvalidOperation
    except (InvalidOperation, OverflowError):
        raise ValueError("数量或单价无效")
    cancel = d["invoice"].upper().startswith("C") if retail_prefix else q < 0
    if not q or cancel != (q < 0):
        raise ValueError("交易方向冲突")
    return dict(
        d,
        qty=int(q),
        price=int(price),
        day=t.date().isoformat(),
        stamp=t.isoformat(),
        country=d["country"] or "未知",
        customer=d["customer"] or None,
        kind="cancel" if cancel else "sale",
        amount=int(abs(q * price)),
    )


def inspect_file(path):
    if path.stat().st_size > 100 * 1024**2 or not zipfile.is_zipfile(path):
        raise ValueError("仅支持不超过 100 MiB 的 XLSX 工作簿")
    with zipfile.ZipFile(path) as z:
        if (
            len(z.infolist()) > 2000
            or sum(i.file_size for i in z.infolist()) > 2 * 1024**3
        ):
            raise ValueError("工作簿解压超限")
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


CURRENCY_NAMES = {
    "人民币": "CNY", "RMB": "CNY", "元": "CNY", "美元": "USD", "美金": "USD",
    "欧元": "EUR", "€": "EUR", "英镑": "GBP", "£": "GBP", "日元": "JPY",
    "港币": "HKD", "港元": "HKD", "澳元": "AUD", "加元": "CAD", "韩元": "KRW",
    "新台币": "TWD", "新加坡元": "SGD", "瑞士法郎": "CHF", "印度卢比": "INR",
}


def currency_code(value):
    code = string(value).strip().upper()
    code = CURRENCY_NAMES.get(code, code)
    if not re.fullmatch("[A-Z]{3}", code):
        raise ValueError("请填写三字母币种代码，如 CNY、USD、EUR。请勿使用含义不明确的 $ 或 ¥")
    return code


def ingest(db, path, name, notify=lambda *_: None, mapping=None):
    mapping = dict(mapping or {})
    if mapping.get("currency"):
        mapping["currency"] = currency_code(mapping["currency"])
    if path.suffix.lower() == ".csv":
        from contextlib import contextmanager

        if path.stat().st_size > 100 * 1024**2:
            raise ValueError("CSV 文件过大")
        with contextmanager(read_csv)(path) as target:
            return ingest(
                db,
                target,
                name,
                notify,
                mapping | {"_csv_hash": hashlib.sha256(path.read_bytes()).hexdigest()},
            )
    source = inspect_file(path)
    if mapping.get("_csv_hash") and path.name == "converted.xlsx":
        source = mapping["_csv_hash"]
    v = digest([source, "orders-v05", mapping])
    with db.business.begin() as cx:
        found = (
            cx.execute(select(datasets).where(datasets.c.id == v)).mappings().first()
        )
        if found and found["state"] in ("review", "published", "blocked"):
            return v
        if found:
            raise ValueError("同一文件正在导入")
        cx.execute(
            insert(datasets).values(
                id=v, name=name[:240], state="loading", created=time.time()
            )
        )
    try:
        stats = read_book(db, path, v, notify, mapping)
        stats.update(source_hash=source, version_id=v)
        with db.business.begin() as cx:
            cx.execute(
                update(datasets)
                .where(datasets.c.id == v)
                .values(
                    state="blocked" if stats["conflicts"] else "review", summary=stats
                )
            )
        return v
    except BaseException:
        with db.business.begin() as cx:
            cx.execute(delete(lines).where(lines.c.v == v))
            cx.execute(delete(datasets).where(datasets.c.id == v))
        raise


def read_book(db, path, v, notify, mapping):
    currency = mapping.get("currency")
    with path.open("rb") as stream:
        book = load_workbook(stream, read_only=True, data_only=False, keep_links=False)
        try:
            return read_sheets(db, book, v, notify, mapping, currency)
        finally:
            book.close()


def read_sheets(db, book, v, notify, mapping, currency):
    counts = Counter(
        raw=0, removed=0, isolated=0, sale=0, cancel=0, anonymous=0, within_sheet=0
    )
    amounts = Counter()
    bad = Counter()
    previous = Counter()
    samples, preview, sheets, batch = [], [], [], []
    expected = defaultdict(lambda: [0, 0])

    def flush():
        if batch:
            with db.business.begin() as cx:
                cx.execute(insert(lines), batch)
            batch.clear()
            notify("importing", dict(rows=counts["raw"]))

    rows = None
    try:
        orders = {}
        refunded = Counter()
        refund_ids = set()
        for n, ws in enumerate(book):
            rows = ws.iter_rows(values_only=True)
            header = next(rows, ())
            refund = "退款金额" in header
            if refund and "退款" not in ws.title:
                raise ValueError("请将独立退款表命名为退款并放在订单表后")
            if refund:
                keys = {
                    "invoice": "原订单号",
                    "refund": "退款单号",
                    "stamp": "退款时间",
                    "price": "退款金额",
                    "sku": "商品编号",
                }
                if any(header.count(k) != 1 for k in keys.values()):
                    raise ValueError(
                        "退款表需要原订单号、商品编号、退款单号、退款时间、退款金额"
                    )
                cols = {k: header.index(label) for k, label in keys.items()}
            else:
                cols = columns(header, mapping)
            currencies = [
                i
                for i, hdr in enumerate(header)
                if re.sub(r"[\s_]+", "", str(hdr).lower()) in ("currency", "currencycode", "币种", "货币", "货币代码", "币种代码", "结算币种")
            ]
            sheets.append(
                dict(
                    name=ws.title,
                    mapping={k: string(header[i]) for k, i in cols.items()},
                )
            )
            seen = Counter()
            for pos, row in enumerate(rows, 2):
                if all(x is None for x in row):
                    continue
                counts["raw"] += 1
                d = {k: string(row[i]) if i < len(row) else "" for k, i in cols.items()}
                for i in currencies:
                    try:
                        code = currency_code(row[i] if i < len(row) else "")
                    except ValueError as exc:
                        raise ValueError(f"{ws.title} 第 {pos} 行币种无效。{exc}") from exc
                    if currency and code != currency:
                        raise ValueError(
                            f"{ws.title} 第 {pos} 行币种 {code} 与 {currency} 不一致。"
                            "请核对填写的币种，或按币种拆分文件后分别导入。"
                        )
                    currency = code
                for key in ("customer", "country", "title"):
                    d.setdefault(key, "")
                if pos <= 21:
                    preview.append(dict(sheet=n, pos=pos, **d))
                h = hashlib.blake2b(
                    repr(tuple(d.values())).encode(), digest_size=16
                ).digest()
                seen[h] += 1
                if seen[h] > 1:
                    counts["within_sheet"] += 1
                if seen[h] <= previous[h]:
                    counts["removed"] += 1
                    continue
                try:
                    if refund:
                        key = (d["invoice"], d["sku"])
                        if key not in orders:
                            raise ValueError("退款未匹配前序订单与商品")
                        if not d["refund"] or d["refund"] in refund_ids:
                            raise ValueError("退款单号缺失或重复")
                        meta = orders[key]
                        item = dict(d)
                        rid = item.pop("refund")
                        item.update(
                            invoice="C-REF-" + rid,
                            customer=meta[0] or "",
                            country=meta[1],
                            qty="-1",
                        )
                        rec = parse(item)
                        if (
                            rec["day"] < meta[2]
                            or refunded[key] + rec["amount"] > meta[3]
                        ):
                            raise ValueError("退款时间或金额异常")
                        refunded[key] += rec["amount"]
                        refund_ids.add(rid)
                    else:
                        rec = parse(
                            d,
                            retail_prefix=string(header[cols["invoice"]])
                            not in ("订单编号", "订单号", "原订单号"),
                        )
                        if (
                            rec["kind"] == "sale"
                            and len(book.sheetnames) > 1
                            and any("退款" in t for t in book.sheetnames)
                        ):
                            key = (rec["invoice"], rec["sku"])
                            meta = orders.setdefault(
                                key, [rec["customer"], rec["country"], rec["day"], 0]
                            )
                            meta[3] += rec["amount"]
                except ValueError as e:
                    counts["isolated"] += 1
                    bad[str(e)] += 1
                    if len(samples) < 20:
                        samples.append(dict(sheet=n, pos=pos, reason=str(e)))
                    continue
                kind = rec["kind"]
                counts[kind] += 1
                amounts[kind] += rec["amount"]
                if not rec["customer"]:
                    counts["anonymous"] += 1
                    amounts["anonymous"] += rec["amount"]
                totals = expected[n, rec["day"][:7], kind]
                totals[0] += 1
                totals[1] += rec["amount"]
                batch.append(dict(v=v, sheet=n, pos=pos, **rec))
                if len(batch) >= 5000:
                    flush()
            previous |= seen
        flush()
    finally:
        if rows is not None:
            rows.close()
    if not expected:
        raise ValueError("未识别到有效交易行")
    c = lines.c
    month = func.substr(c.day, 1, 7)
    with db.business.connect() as cx:
        actual = cx.execute(
            select(c.sheet, month, c.kind, func.count(), func.sum(c.amount))
            .where(c.v == v)
            .group_by(c.sheet, month, c.kind)
        )
        if expected != {(i, m, k): [num, int(a)] for i, m, k, num, a in actual} or (
            counts["raw"]
            != sum(counts[k] for k in ["removed", "isolated", "sale", "cancel"])
        ):
            raise ValueError("数量或金额对账失败")
        first, last = cx.execute(
            select(func.min(c.day), func.max(c.day)).where(c.v == v)
        ).one()
        bad_keys = [c.country, c.day, c.kind, func.coalesce(c.customer, "")]
        from sqlalchemy import or_

        conflicts = (
            cx.execute(
                select(c.invoice)
                .where(c.v == v)
                .group_by(c.invoice)
                .having(or_(*(func.min(k) != func.max(k) for k in bad_keys)))
                .limit(20)
            )
            .scalars()
            .all()
        )
    total = amounts["sale"] + amounts["cancel"]
    return dict(
        counts=dict(counts),
        amounts={k: str(Decimal(a) / SCALE) for k, a in amounts.items()},
        anonymous_share=amounts["anonymous"] / total,
        issues=dict(bad),
        samples=samples,
        sheets=sheets,
        preview=preview,
        first=first,
        last=last,
        conflicts=conflicts,
        checks=len(expected),
        reconciled=True,
        currency=currency or "原币",
        refund_events=len(refund_ids),
        monthly=[
            dict(sheet=i, month=m, kind=k, rows=x[0], amount=str(Decimal(x[1]) / SCALE))
            for (i, m, k), x in sorted(expected.items())
        ],
    )


def publish(db, v, source_hash):
    row = db.get(datasets, v)
    if (
        row["state"] not in ("review", "published")
        or row["summary"]["source_hash"] != source_hash
    ):
        raise ValueError("摘要变化或存在订单冲突，无法发布")
    with db.business.begin() as cx:
        cx.execute(update(datasets).where(datasets.c.id == v).values(state="published"))
    return v
