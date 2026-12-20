"""Allowlisted single calls and ordered table batches. Diagnostics never include raw replies."""
from pydantic import ValidationError


class ProtocolError(ValueError):
    def __init__(self, code, hint):
        self.code = code
        super().__init__(hint)


def read_call(msg, tools, require_id=False):
    if msg.invalid_tool_calls:
        raise ProtocolError("invalid_json", "参数必须为完整 JSON 对象，检查引号、括号与类型")
    if not msg.tool_calls:
        raise ProtocolError("missing_call", "缺少函数调用，请直接调用工具，不要用文字描述")
    if len(msg.tool_calls) != 1:
        raise ProtocolError("multiple_calls", "不能并行提交，只选择一个工具")
    call = msg.tool_calls[0]
    if call.get("name") not in {t.__name__ for t in tools}:
        raise ProtocolError("unavailable", "只能使用本轮提供的工具")
    if require_id and not call.get("id"):
        raise ProtocolError("missing_id", "请重新发起带调用编号的完整函数调用")
    return call


def feedback(exc, tools):
    fields = []
    if isinstance(exc, ValidationError):
        for e in exc.errors(include_input=False, include_url=False)[:5]:
            fields.append(dict(path=list(e["loc"]), code=e["type"], expected=e["msg"][:160]))
        hint = "按字段提示改正，并重新提交完整参数"
    else:
        hint = str(exc)[:160]
    return dict(code=getattr(exc, "code", "invalid_arguments" if fields else "invalid_choice"),
                allowed=[t.__name__ for t in tools], fields=fields, hint=hint)


def bind(model, tools, local):
    if local and hasattr(model, "http_client"):
        return model.bind_tools(tools, tool_choice="required", parallel_tool_calls=False)
    return model.bind_tools(tools)

