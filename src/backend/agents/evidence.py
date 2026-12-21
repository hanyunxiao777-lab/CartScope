"""Revision-scoped access to published aggregate measurements, never raw rows."""
from pydantic import BaseModel, ConfigDict, Field
from ..store import digest


class ReadEvidence(BaseModel):
    """按当前版本 ref 读取指标页。offset 从 0 开始，返回 next 为空表示读完。"""
    model_config = ConfigDict(extra="forbid", strict=True)
    ref: int = Field(ge=1)
    offset: int = Field(default=0, ge=0)


def measurements(report):
    if report.get("task") != "python":
        return []
    return [[x["key"], x["value"]] for x in report.get("items", [])]


def page(workspace, revision, request):
    if request.ref not in workspace.current_refs(revision):
        raise ValueError("证据不属于当前版本")
    report = workspace.records[request.ref]["report"]
    rows = measurements(report)
    if request.offset >= len(rows):
        raise ValueError("无此指标页")
    end = min(len(rows), request.offset + 32)
    return dict(ref=request.ref, scope=report.get("input_scope", "current_frame"),
                offset=request.offset, total=len(rows), metrics=rows[request.offset:end],
                next=end if end < len(rows) else None)


def index(workspace, revision):
    entries = []
    for ref in workspace.current_refs(revision):
        report = workspace.records[ref].get("report", {})
        rows = measurements(report)
        if rows:
            entries.append([ref, report.get("purpose", "")[:64], len(rows)])
    return entries


def novelty(seen, preparation, report, ref=None):
    """Named evidence is authoritative. Value overlap is only a scheduling signal."""
    from collections import Counter
    import unicodedata

    scope = digest([preparation, report.get("input_scope", "current_frame"),
                    sorted(report.get("columns", []), key=str), report.get("used"),
                    report.get("missing"), report.get("scope_rows")])
    rows = measurements(report)
    values = {digest([scope, unicodedata.normalize("NFC", key).strip(), value])
              for key, value in rows}
    known, history = seen.setdefault(scope, (set(), []))
    new = values - known
    known.update(new)
    numbers = Counter(format(value, ".12g") for _, value in rows)
    overlap, previous = max(((sum((numbers & prior).values()), old)
                             for old, prior in history), default=(0, None), key=lambda x:x[0])
    history.append((ref, numbers))
    return dict(total=len(values), new=len(new), fingerprint=digest(sorted(values)),
                overlap=overlap, previous=previous if overlap else None,
                similar=len(numbers) > 1 and overlap * 2 > len(rows))
