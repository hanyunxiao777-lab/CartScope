"""Capability declarations shared by planning and execution."""
from dataclasses import dataclass
from functools import lru_cache

from pydantic import create_model


# Capabilities, never a task sequence. The domain adapter still controls availability.
ROLES = {
    "understanding": (
        "理解粒度、字段及任务，核实数据质量",
        "ProfileDataset InspectDataQuality InferAnalysisTask SchemaLink Recall profile",
    ),
    "preparation": (
        "准备分析输入，负责关联、清洗与变换；结果表就绪后交还计算",
        "PrepareDataset TransformFrame RunSQL",
    ),
    "insight": (
        "执行数值计算、聚合、Python 分析与假设检验，区分相关与因果",
        "Aggregate StatisticalAnalysis RunPython Measure CohortMeasure Breakdown Contributors Research gap rank forecast group trend change difference correlation outliers association discover",
    ),
    "features": (
        "提出可解释、预测时可得的特征，检查消融证据",
        "GenerateFeatures EvaluateFeatures",
    ),
    "modeling": (
        "按用户约束选择实验，不用测试集调参",
        "TrainModels OptimizeDecision CompareModels events",
    ),
    "visualization": ("依据已存在的结果选择图表和度量", "BuildVisualization"),
    "verification": (
        "复核口径、误差与证据，不能补造结果",
        "EvaluateModels ExplainModel Review compare confirm",
    ),
    "supervisor": (
        "调度与最终提交",
        "AskUser Unsupported GenerateReport Finish prune finish",
    ),
}
OWNER = {name: role for role, (_, names) in ROLES.items() for name in names.split()}


SUPERVISOR_TOOLS = frozenset(ROLES["supervisor"][1].split()) | {"ProfileDataset", "profile", "SchemaLink", "Recall"}


def agent_specs():
    from ..agents.protocols import AgentSpec

    return {role: AgentSpec(id=role, purpose=purpose,
                tools=tuple(sorted(SUPERVISOR_TOOLS)) if role == "supervisor" else tuple(names.split()))
            for role, (purpose, names) in ROLES.items()}

# Illustrations use toy inputs. Schemas and validators remain authoritative.
EXAMPLES = {
    "ProfileDataset": {},
    "InspectDataQuality": {},
    "InferAnalysisTask": {"task": "cluster"},
    "SchemaLink": {"terms": "订单日期与地区"},
    "Recall": {"history_ref": 1},
    "PrepareDataset": {"exclude": [0]},
    "TransformFrame": {"steps": [{"op":"join", "x":"cid", "y":"cid", "source":1, "out":"aux_"}],
                       "purpose": "追加客户行为字段"},
    "RunSQL": {"sql": "SELECT COUNT(*) AS row_count FROM sales"},
    "Aggregate": {"op": "sum", "metric": 1, "group": 0},
    "StatisticalAnalysis": {},
    "RunPython": {"columns": [1], "code": "result = {'mean': float(df.iloc[:, 0].mean())}", "purpose": "计算均值"},
    "GenerateFeatures": {"task": "classification", "target": 2},
    "EvaluateFeatures": {"ref": 1},
    "TrainModels": {"task": "cluster"},
    "OptimizeDecision": {"task": "classification", "target": 2, "objective": "profit", "cost": 3, "reward": 10},
    "BuildVisualization": {"ref": 1, "view": "auto"},
    "EvaluateModels": {"ref": 1},
    "ExplainModel": {"ref": 1},
    "CohortMeasure": {"ref": 1},
    "Breakdown": {"ref": 1},
    "Contributors": {"ref": 1, "dimension": "country", "metric": "orders"},
    "Review": {"topic": "趋势异常", "state": "支持", "refs": [1]},
    "Measure": {"metrics": ["net_sales"]},
    "Research": {"method": "trend", "start": "2011-01-01", "end": "2011-03-31"},
    "CompareModels": {"compare": "L1", "model": "X1"},
    "AskUser": {"question": "按订单数还是按客户数？", "options": ["订单数", "客户数"]},
    "Unsupported": {"missing": "缺少随机对照组"},
    "GenerateReport": {"ref": 1},
    "Finish": {"ref": 1},
}


def tool_example(schema):
    sample = EXAMPLES.get(schema.__name__)
    if schema.__name__ == "AskUser" and "missing_fact" in schema.model_fields:
        return dict(sample, decision="business", missing_fact="业务统计单位",
                    impact="分母不同会改变业务指标含义")
    return sample


@dataclass(frozen=True)
class ToolSpec:
    name: str
    owner: str
    purpose: str
    input_model: type
    output_model: type
    example: dict
    side_effects: str

    @classmethod
    def for_schema(cls, schema):
        from ..agents.protocols import ToolResult
        from ..agents.tool_outputs import SCHEMAS

        name = schema.__name__
        return cls(name, OWNER[name], (schema.__doc__ or "").strip(),
                   schema, SCHEMAS.get(name, ToolResult), tool_example(schema),
                   "new_frame" if name in {"PrepareDataset", "TransformFrame"} else "read_workspace")


@lru_cache(maxsize=256)
def describe_schema(schema):
    """Add a tested example only when the current schema accepts it."""
    import json

    example = tool_example(schema)
    if example is None:
        return schema
    try:
        schema.model_validate(example)
    except ValueError:
        return schema
    description = (schema.__doc__ or "").strip()
    return create_model(schema.__name__, __base__=schema,
                        __doc__=description + "\n参数示例 " + json.dumps(example, ensure_ascii=False))


class ToolRegistry:
    """Use the same capability checks for planning and execution."""
    def __init__(self, entries):
        self.entries = entries
        self.schemas = {schema.__name__: schema for schema in entries}
        self.specs = {name: ToolSpec.for_schema(schema) for name, schema in self.schemas.items()}
        if len(self.schemas) != len(entries) or not self.schemas.keys() <= OWNER.keys():
            raise ValueError("工具名称重复或未声明所属角色")

    def available(self, work):
        return [schema for schema, (_, enabled) in self.entries.items() if enabled(work)]

    def validate(self, work, name, args):
        schema = self.schemas.get(name)
        if schema is None or not self.entries[schema][1](work):
            raise ValueError("前序操作已改变工具可用性，请根据最新状态重新选择")
        return schema.model_validate(args)

    def dispatch(self, work, action):
        handler, enabled = self.entries.get(type(action), (None, None))
        if not handler or not enabled(work):
            raise ValueError("当前阶段不可用，请检查已有结果")
        return getattr(work, handler)(action)



EXPLORATION_GUIDES = {
    "discover": "开启带留出的探索与复验",
    "gap": "比较类别中两组的指标差异",
    "rank": "对连续指标计算秩相关",
    "profile": "查看数据概况",
    "forecast": "评估时间序列趋势与预测",
    "group": "按类别汇总指标",
    "trend": "检查时序趋势",
    "change": "比较匹配的时间区间",
    "difference": "检验组间差异",
    "correlation": "计算数值相关",
    "outliers": "查找数值异常",
    "association": "评估类别关联",
    "events": "比较事件预测实验",
    "compare": "对照同目标验证结果",
    "prune": "停止探索指定分支",
    "finish": "提交已有证据",
}


def exploration_guides(operations):
    return "选择本轮允许的实验操作。" + "。".join(
        f"{op} {EXPLORATION_GUIDES[op]}" for op in operations)
