"""Preserve tool IDs and dependencies within a model response."""

from ..agents.tool_protocol import ProtocolError, read_call

WRITE = {"TransformFrame", "PrepareDataset"}
TERMINAL = {"AskUser", "GenerateReport", "Unsupported", "Delegate", "ReturnControl"}


def batch(msg, tools, capacity):
    calls = msg.tool_calls
    if len(calls) <= 1 or msg.invalid_tool_calls:
        return [(read_call(msg, tools, True), None)]
    ids = [c.get("id") for c in calls]
    if not all(ids) or len(set(ids)) != len(ids):
        raise ProtocolError("bad_ids", "每个调用需要唯一id")
    if len(calls) > min(capacity, 8):
        raise ProtocolError("batch_size", "请拆分批次，最多8项且不超过剩余工具额度")
    allowed = {t.__name__ for t in tools}
    result = []
    for c in calls:
        issue = None
        if c["name"] not in allowed:
            issue = "本轮未提供这个工具"
        elif c["name"] in TERMINAL:
            issue = "控制操作请在查看结果后单独提交"
        result.append((c, issue))
    return result
