"""Local evidence pointers. Never use model text as the source of a measurement."""

import re


class EvidenceError(ValueError):
    pass


def ledger(record, ref):
    r = record["report"]
    frame = record.get("preparation", {}).get("frame", 0)
    entries = []

    def add(path, text):
        entries.append(
            {
                "id": f"E{ref}.{len(entries) + 1}",
                "ref": ref,
                "frame": frame,
                "source": f"records[{ref - 1}].report.{path}",
                "text": text,
            }
        )

    task = r["task"]
    if task == "stats":
        for i, p in enumerate((r.get("stats") or {}).get("links", [])[:5]):
            if p.get("stable"):
                add(
                    f"stats.links[{i}]",
                    f"{p['a']} × {p['b']} · 发现集 ρ {p['discovery']:.3f}，复验集 ρ {p['validation']:.3f}（n={p['n']}）",
                )
        if not entries:
            for i, line in enumerate((r.get("stats") or {}).get("trace", [])[:3]):
                add(f"stats.trace[{i}]", str(line))
    if task in ("aggregate", "python"):
        if task == "python":
            add("used", f"Python 输入 {r['used']} 行，输出 {len(r['items'])} 个指标")
            entries[-1]["count_source"] = f"records[{ref - 1}].report.items"
        prefix = ""
        if task == "aggregate":
            opts = record.get("options", {})
            fields = r.get("input_fields", {})
            prefix = " · ".join(
                str(v)
                for v in (fields.get("group"), fields.get("metric"), opts.get("op"))
                if v
            )
            prefix = prefix + " · " if prefix else ""
        for i, p in enumerate(r.get("items", [])[:8]):
            if type(p.get("value")) in (int, float):
                add(f"items[{i}]", f"{prefix}{p['key']} · {p['value']:.5g}")
    if task == "profile":
        for key, label in (("rows", "总行数"), ("duplicates", "重复行数")):
            if r.get(key) is not None:
                add(key, f"{label} · {r[key]}")
    if not entries:
        add("winner" if r.get("winner") else "task", str(r.get("winner") or task))
    return entries


def check_text(text):
    if re.search(r"\d|[%％‰]", text):
        raise EvidenceError(
            "自由文本含数字或百分号。删除手写数值和编号，使用 evidence_ids 绑定本地事实。"
        )


def resolve(record, section):
    entries = ledger(record, section.ref)
    allowed = {p["id"]: p for p in entries}
    ids = section.evidence_ids
    if len(ids) != len(set(ids)) or any(key not in allowed for key in ids):
        raise EvidenceError(
            f"证据不可跨章节借用或重复，ref={section.ref} 可用 {list(allowed)}"
        )
    check_text(section.title)
    check_text(section.interpretation)
    if section.plan:
        check_text(section.plan.title)
        check_text(section.plan.rationale)
    if not ids:
        return entries
    selected = [allowed[key] for key in ids]
    if record["report"]["task"] == "python" and entries[0] not in selected:
        selected.insert(0, entries[0])
    return selected
