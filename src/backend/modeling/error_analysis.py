"""Development-only error contrasts and bounded, row-local feature expressions."""
from typing import Literal

import re
import numpy as np
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, NonNegativeInt


def time_scale(name):
    for scale,pattern in (("day",r"(?:^|_)days?$|天数"),("hour",r"(?:^|_)hours?$|小时"),
                          ("minute",r"(?:^|_)minutes?$|分钟"),("second",r"(?:^|_)seconds?$|秒数")):
        if re.search(pattern,name,re.I):
            return scale
    return None


def unit(name):
    if time_scale(name):
        return "duration"
    """Hints only. Unknown fields require a model-proposed interpretation."""
    for pattern, kind in (
        (r"duration|时长|耗时|秒数", "duration"),
        (r"rate[s]?$|率$|占比", "rate"),
        (r"金额|销售额|amount|revenue|实付", "money"),
        (r"单价|unit.?price", "price"),
        (r"数量|次数|件数|count|qty|quantity|views|pages", "count"),
    ):
        if re.search(pattern, name, re.I):
            return kind
    return "unknown"


class Meaning(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(min_length=2, max_length=60)
    hypothesis: str = Field(min_length=6, max_length=200)
    left_unit: Literal["count","rate","duration","money","price","other"]
    right_unit: Literal["count","rate","duration","money","price","other"]
    expected: Literal["fewer_fp","fewer_fn","both"]


class Expression(BaseModel):
    meaning: Meaning | None = None
    model_config = ConfigDict(extra="forbid", strict=True)
    left: NonNegativeInt
    op: Literal["ratio", "product", "difference"]
    right: NonNegativeInt


class Contrast(BaseModel):
    field: NonNegativeInt
    effect: FiniteFloat
    error_median: FiniteFloat
    correct_median: FiniteFloat
    support: NonNegativeInt


class ErrorGroup(BaseModel):
    errors: NonNegativeInt
    correct: NonNegativeInt
    signals: list[Contrast]


def diagnose(frame, truth, predicted):
    """Signed rank-biserial effect. Compare FP/TN and FN/TP separately."""
    groups = {}
    for key, mask in (("fp", ~truth), ("fn", truth)):
        wrong = mask & (truth != predicted)
        correct = mask & ~wrong
        signals = []
        for i, field in enumerate(frame):
            s = frame[field].replace([np.inf, -np.inf], np.nan)
            a, b = s[wrong].dropna(), s[correct].dropna()
            if min(len(a), len(b)) < 5:
                continue
            u = s[mask].rank()[wrong[mask]].sum() - len(a)*(len(a)+1)/2
            effect = 2*u/(len(a)*len(b))-1
            if effect:
                signals.append(Contrast(field=i, effect=round(effect, 4),
                                        error_median=float(a.median()),
                                        correct_median=float(b.median()), support=len(a)))
        groups[key] = ErrorGroup(errors=int(wrong.sum()), correct=int(correct.sum()),
                                 signals=sorted(signals, key=lambda v: -abs(v.effect))[:6]).model_dump()
    return groups


def apply(frame, kinds, recipes):
    for item in recipes:
        a, b = frame[item["left"]].astype(float), frame[item["right"]].astype(float)
        if item["op"] == "ratio":
            series = a / b.where(b != 0)
        elif item["op"] == "product":
            series = a * b
        else:
            series = a - b
        frame[item["name"]] = series.where(np.isfinite(series) & (series.abs() <= 1e36))
        kinds[item["name"]] = "num"


def resolve(actions, fields, source, columns):
    evidence = {s["field"] for g in source.values() for s in g["signals"]}
    recipes = []
    seen = set()
    for expr in actions:
        a, b = expr.left, expr.right
        if max(a,b)<len(fields):
            from ..analysis.discovery import AFTER
            if any(AFTER.search(fields[i]) for i in (a,b)):
                raise ValueError("预测时点之后的字段不能用于交互")
            scales=[time_scale(fields[i]) for i in (a,b)]
            if expr.op in ("difference","ratio") and all(scales) and scales[0]!=scales[1]:
                raise ValueError("请先统一时间单位再计算差值或比例")
            if expr.meaning and expr.op=="product" and re.search(r"均值|平均|比率|占比",expr.meaning.name):
                raise ValueError("乘积公式不支持平均值或占比命名")
        if max(a,b) < len(fields):
            u, v = unit(fields[a]), unit(fields[b])
            if expr.meaning:
                if (u not in ("unknown", expr.meaning.left_unit)
                        or v not in ("unknown", expr.meaning.right_unit)):
                    raise ValueError("字段量纲与列名不符，请检查单位")
                u, v = expr.meaning.left_unit, expr.meaning.right_unit
            if expr.op == "difference" and (u != v or u in ("unknown", "other")):
                raise ValueError("差值需要可确认的相同量纲")
            if expr.op == "product" and {u,v} == {"duration","count"}:
                raise ValueError("总时长乘次数无法解释为平均时长，请检查计算方式")
        if expr.op == "product":
            a, b = sorted((a, b))
        if max(a,b) >= len(fields) or a == b or not evidence.intersection((a,b)):
            raise ValueError("交互需要两个不同的有效编号，至少一个来自引用实验的错误特征")
        name = f"交互·{expr.op}_{a}_{b}"
        if name in columns or name in seen:
            raise ValueError("交互特征重名")
        seen.add(name)
        recipes.append(dict(left=fields[a], right=fields[b], op=expr.op, name=name,
                            meaning=expr.meaning.model_dump() if expr.meaning else None))
    return recipes
