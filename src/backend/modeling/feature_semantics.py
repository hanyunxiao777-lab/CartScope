"""Arithmetic eligibility is distinct from eligibility as a predictor."""

import re

from ..modeling.error_analysis import unit

CODE = re.compile(
    r"(?:^|[ _-])(?:id|code|type|category|region|browser|channel|source|os|operating systems?|device|country|province|city|platform|status|zip)(?:$|[ _-])|编码|编号|地区|渠道|来源|类型|类别|操作系统|浏览器|省份|城市|状态",
    re.I,
)


def arithmetic_fields(agent, frame, columns, ledger):
    suggested = set(getattr(agent, "nominal_fields", ()))
    accepted = []
    audit = ledger["field_audit"] = []
    for name in columns:
        series = frame[name].dropna()
        label = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name)
        numeric_unit = unit(name)
        integral = bool(len(series) and (series % 1 == 0).all())
        reason = None
        if name in suggested:
            reason = "agent_nominal"
        elif numeric_unit == "unknown" and integral and CODE.search(label):
            reason = "category_code"
        elif numeric_unit == "unknown" and integral and series.nunique() <= 2:
            reason = "binary_indicator"
        if reason is None:
            accepted.append(name)
        audit.append(
            dict(
                field=name, unit=numeric_unit, arithmetic=reason is None, reason=reason
            )
        )
    return accepted
