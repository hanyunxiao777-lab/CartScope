"""Bind report assertions to typed evidence. Generated prose is never a data source."""

import re
from decimal import ROUND_HALF_UP
from decimal import Decimal as D

from ..analysis.analytics import MONEY, metrics
from ..agents.planning import METRICS
from ..store import digest

FORMULAS = {
    "net_sales": "销售总额 − 取消金额",
    "gross_sales": "正向明细金额之和",
    "cancel_amount": "取消明细金额绝对值之和",
    "orders": "去重正向发票数",
    "customers": "去重已识别正向购买人数",
    "units": "正向件数之和",
    "aov": "正向金额 ÷ 正向订单数",
}
EFFECTS = {
    "gross_change": "销售总额变化",
    "cancel_effect": "取消订单的影响",
    "net_change": "净额变化",
    "order_effect": "订单量贡献",
    "aov_effect": "客单价贡献",
    "rest_delta": "排除后变化",
    "top_delta": "固定名单变化",
}
CAUSAL = re.compile(
    "因为|导致|造成|证明|一定|归因于|源于|流失|由于|引起|必然|因此|缘于|主因"
)


def recalculate(data, raw):
    """Independent computation from integer evidence, including undefined denominators."""

    def measures(span, entity):
        r = raw[span].get(entity, {})
        gross = D(r.get("gross", 0)) / 1000000
        cancel = D(r.get("cancels", 0)) / 1000000
        orders = D(r.get("orders", 0))
        return dict(
            net_sales=gross - cancel,
            gross_sales=gross,
            cancel_amount=cancel,
            aov=gross / orders if orders else None,
            orders=orders,
            customers=D(r.get("customers", 0)),
            units=D(r.get("units", 0)),
        )

    def compare(row, col, expected):
        got = row.get(col)
        if expected is None:
            if got is None:
                return
        elif got is not None and D(str(got)) == expected.quantize(
            D("0.01"), rounding=ROUND_HALF_UP
        ):
            return
        raise ValueError("核验未通过，独立复算冲突 " + col)

    p = data["plan"]
    if p["dimension"] in ("sku", "country", "customer", "invoice"):
        main = p["metrics"][0]

        def key(entity):
            val = measures("current", entity)[main]
            return val is None, -val if val is not None else 0, entity

        expected = sorted(set(raw["base"]) | set(raw["current"]), key=key)[
            : p.get("limit", 5000)
        ]
        if expected != [row["entity"] for row in data["rows"]]:
            raise ValueError("核验未通过，实体排名不一致")
    for r in data["rows"]:
        a, b = [measures(span, r["entity"]) for span in ("current", "base")]
        for k in p["metrics"]:
            compare(r, k, a[k])
            if "base_" + k not in r:
                continue
            compare(r, "base_" + k, b[k])
            delta = a[k] - b[k] if a[k] is not None and b[k] is not None else None
            compare(r, "delta_" + k, delta)
            compare(
                r,
                "pct_" + k,
                100 * delta / b[k] if delta is not None and b[k] > 0 else None,
            )


def cell_facts(data, index=0):
    if not 0 <= index < len(data["rows"]):
        return []
    row = data["rows"][index]
    p = data["plan"]
    raw = data["evidence"][data["source"]]["raw"]
    scope = digest([data["version_id"], p, data.get("member_hash")])
    output = []

    def add(key, value, unit, label, formula, operands, kind="value"):
        output.append(
            dict(
                id=f"{data['source']}.{index}.{key}",
                row=index,
                column=key,
                source=data["source"],
                scope=scope,
                version=data["version_id"],
                kind=kind,
                value=value,
                unit=unit,
                label=label,
                formula=formula,
                operands=operands,
            )
        )

    if p["operation"] == "insight":
        from ..analysis.insights import NOTES

        for k, v in row.items():
            if k != "entity":
                add(k, v, "", k, NOTES[p["method"]], [])
        return output
    if p["operation"] == "sql":
        for k, v in row.items():
            add(k, v, "待确认", k, "只读 SQL 重放", [], "replay")
        return output
    if p["operation"] == "retention":
        for k, unit in (("size", "人"), ("count", "人"), ("rate", "%")):
            add(
                k,
                row[k],
                unit,
                k,
                "回购人数 ÷ 首购人数 × 100" if k == "rate" else "客户集合计数",
                [row["count"], row["size"]] if k == "rate" else [],
            )
        return output
    for k in p["metrics"]:
        unit = (
            data.get("currency") or "原币"
            if k in MONEY
            else {"customers": "人", "orders": "单", "units": "件"}[k]
        )
        current, base = [
            metrics(raw[t].get(row["entity"], {})) for t in ("current", "base")
        ]
        for prefix, measure in [("", current), ("base_", base)]:
            if prefix + k not in row:
                continue
            operands = {
                "aov": ["gross_sales", "orders"],
                "net_sales": ["gross_sales", "cancel_amount"],
            }.get(k, [k])
            add(
                prefix + k,
                row[prefix + k],
                unit,
                ("基期" if prefix else "") + METRICS[k],
                FORMULAS[k],
                [str(measure[a]) for a in operands],
            )
        for prefix, formula in [
            ("delta_", "本期 − 基期"),
            ("pct_", "(本期 − 基期) ÷ 正基期 × 100"),
        ]:
            if prefix + k in row:
                add(
                    prefix + k,
                    row[prefix + k],
                    "%" if prefix == "pct_" else unit,
                    METRICS[k] + ("变化率" if prefix == "pct_" else "变化"),
                    formula,
                    [str(current[k]), str(base[k])],
                    "comparison",
                )
        if "running_" + k in row:
            add(
                "running_" + k,
                row["running_" + k],
                unit,
                "累计" + METRICS[k],
                "从首行至所选行累计",
                [0, index],
            )
    if index == 0:
        for k, label in EFFECTS.items():
            if k in data["diagnosis"]:
                add(
                    k,
                    data["diagnosis"][k],
                    data.get("currency") or "原币",
                    label,
                    {
                        "cancel_effect": "基期取消金额 − 本期取消金额",
                        "order_effect": "订单差 × 基期客单价",
                        "aov_effect": "本期订单数 × 客单价差",
                    }.get(k, "本期 − 基期"),
                    ["base", "current"],
                    "effect",
                )
    return output


def sentences(text):
    return list(
        dict.fromkeys(
            s.strip() for s in re.split(r"[。！？；\n]|，(?!\d{3})", text) if s.strip()
        )
    )


def audit(draft, required):
    """Only allow evidence-bound atomic sentences. Unknown assertions fail closed."""

    def normalize(s):
        return re.sub(r"[\s,，:：]", "", s).replace("为", "").replace("−", "-")

    index = {normalize(text): key for key, text in required.items()}
    accepted = set()
    issues = []
    for sentence in sentences(draft):
        key = index.get(normalize(sentence))
        if key is None:
            code = (
                "UNSUPPORTED_CAUSE" if CAUSAL.search(sentence) else "UNBOUND_ASSERTION"
            )
            issues.append(dict(code=code, text=sentence[:160]))
        else:
            accepted.add(key)
    for key in required.keys() - accepted:
        issues.append(dict(code="MISSING_FACT", id=key, expected=required[key]))
    return dict(accepted=sorted(accepted), issues=issues, valid=not issues)


def repair(draft, required):
    first = audit(draft, required)
    canonical = "。".join(required.values())
    final = audit(canonical, required) if not first["valid"] else first
    if not final["valid"]:
        raise ValueError("报告修正后仍无充分证据，暂停发布")
    return dict(
        repairs=int(not first["valid"]),
        conflicts=first["issues"],
        accepted=final["accepted"],
    )


def bind(data, draft=None):
    facts = cell_facts(data)
    required = {
        f["id"]: f"{f['label']} {f['value']} {f['unit']}"
        for f in facts
        if f["kind"] != "replay"
        and f["value"] is not None
        and not f["column"].startswith("running_")
    }
    text = "。".join(required.values())
    audit_result = repair(draft if draft is not None else text, required)
    return dict(
        facts=facts,
        **audit_result,
        scope_hash=digest([data["version_id"], data["plan"]]),
        evidence_hash=digest(data["evidence"]),
        support_hash=digest(data.get("supporting", [])),
        claim_hash=digest(data["claim"]),
        evidence_gap="交易记录只支持金额和数量拆解。验证因果需要业务记录和对照数据。"
        if data["diagnosis"] or audit_result["conflicts"]
        else "",
    )


def validate(data):
    a = data["audit"]
    if (
        a["scope_hash"] != digest([data["version_id"], data["plan"]])
        or a["facts"] != cell_facts(data)
        or a["evidence_hash"] != digest(data["evidence"])
        or (
            "support_hash" in a
            and a["support_hash"] != digest(data.get("supporting", []))
        )
        or a["claim_hash"] != digest(data["claim"])
    ):
        raise ValueError("核验未通过，事实或证据发生变化")
