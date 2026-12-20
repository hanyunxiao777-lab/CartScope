import csv
from html import escape

from openpyxl import Workbook

from .. import BRAND, PRODUCT
from ..agents.agent import conclusion, verify


def safe(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def public_rows(data):
    hide = data["plan"]["dimension"] == "customer"
    return [
        dict(row, entity="客户 " + str(i)) if hide else row
        for i, row in enumerate(data["rows"], 1)
    ]


def generate(db, run):
    p = run["payload"]
    source = db.result(p["result_id"], run["sid"])
    kind = p["format"]
    path = db.cfg.home / "exports"
    path.mkdir(exist_ok=True)
    target = path / (run["id"] + "." + kind)
    if kind == "xlsx":
        if not p.get("confirmed"):
            raise ValueError("请先确认导出客户名单")
        if "plan" in source:
            verify(source)
            ref = source["plan"].get("saved_id")
            if not ref:
                raise ValueError("本轮没有保存名单")
            ids = db.result(ref, run["sid"])["new_members"]
            rows = [dict(customer=x, source=ref) for x in ids]
        else:
            from ..modeling.repurchase import budget

            b = budget(source, p["budget"], p.get("model"), p.get("window"))
            rows = [
                dict(
                    r,
                    model=source.get("model") or p.get("model"),
                    cutoff=source.get("cutoff") or p.get("window"),
                    version=p["result_id"],
                    budget=p["budget"],
                )
                for r in b["selected"]
            ]
        if not rows:
            raise ValueError("名单为空")
        book = Workbook(write_only=True)
        book.properties.creator = BRAND
        book.properties.title = PRODUCT + " 客户清单"
        ws = book.create_sheet("客户清单")
        ws.append(list(rows[0]))
        for r in rows:
            ws.append([safe(v) for v in r.values()])
        book.save(target)
    else:
        if not source.get("verified") or source["claim"] != conclusion(source):
            raise ValueError("仅允许导出已核验报告")
        verify(source)
        rows = public_rows(source)
        if not rows:
            raise ValueError("没有可导出的结果")
        header = list(rows[0])
        if kind == "csv":
            with target.open("w", encoding="utf-8-sig", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(header)
                for r in rows:
                    writer.writerow(
                        [
                            safe(r[k])
                            if k == "entity" or source["plan"]["operation"] == "sql"
                            else r[k]
                            for k in header
                        ]
                    )
        else:

            def tr(row):
                return (
                    "<tr>"
                    + "".join(
                        "<td>" + escape(str(x) if x is not None else "—") + "</td>"
                        for x in row
                    )
                    + "</tr>"
                )

            plan = source["plan"]
            title = (
                "全店留存"
                if plan["operation"] == "retention"
                else plan["start"] + " — " + plan["end"]
            )
            html = (
                f'<!doctype html><meta charset="UTF-8"><title>{PRODUCT} · 分析报告</title>'
                "<style>body{font:16px system-ui;margin:5%;color:#16364b}td{padding:10px;border-bottom:1px solid #ddd}tr:first-child{background:#def3ef}</style>"
                f"<h1>{PRODUCT}</h1><p>"
                + escape(title)
                + (" · " + escape(source.get("currency") or "原币") + " · ")
                + source["version_id"][:12]
                + "</p>"
                "<h2>"
                + escape(source["claim"])
                + "</h2><table>"
                + tr(header)
                + "".join(tr(r.values()) for r in rows)
                + "</table>"
            )
            diag = source.get("diagnosis", {})
            for k, label in [
                ("gross_change", "销售总额变化"),
                ("cancel_effect", "取消订单的影响"),
                ("order_effect", "订单贡献"),
                ("aov_effect", "客单价贡献"),
                ("top_delta", "固定客户变化"),
                ("rest_delta", "其余客户变化"),
            ]:
                if k in diag:
                    html += "<p>" + label + " " + escape(diag[k]) + " " + escape(source.get("currency") or "原币") + "</p>"
            target.write_text(
                html + "<small>结果编号 " + p["result_id"] + "</small>", encoding="utf8"
            )
    return dict(file_id=run["id"], format=kind, count=len(rows))
