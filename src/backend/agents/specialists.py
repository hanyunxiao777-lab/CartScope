"""Capability sets used by both the table planner and execution guard."""
from .protocols import AgentSpec
from . import context
from .evidence import measurements

SPECIALISTS = {
    "data": AgentSpec(id="data",purpose="独立完成数据准备、关联及质量检查，交还可用版本和粒度。",
        tools=("ProfileDataset","PrepareDataset","TransformFrame","RunPython")),
    "analysis": AgentSpec(id="analysis",purpose="完成统计比较与解释。已有字段可直接计算，明确分母和样本范围。",
        tools=("Aggregate","StatisticalAnalysis","RunPython")),
    "experiment": AgentSpec(id="experiment",purpose="承担完整建模目标，包括特征、模型、评估和实验解释。训练集结果仅代表训练样本。",
        tools=("InferAnalysisTask","GenerateFeatures","TrainModels","OptimizeDecision","EvaluateModels",
               "EvaluateFeatures","ExplainModel","RunPython")),
    "report": AgentSpec(id="report",purpose="组织现有成果、制作图表并提交报告，缺证据时交还具体缺口。",
        tools=("BuildVisualization","GenerateReport")),
}

GUIDE = """
completion.contract 描述主成果和可产出它的工具。按 capabilities 选择能交付该成果的角色；依赖模型输出的计算等模型就绪后再做。
primary_candidates 是已核验的主引用，辅助计算和图表可另引。若当前角色无法产出缺失的主成果，完成独立子目标后及时交还。
先区分业务目标与实现选择。用户已明确目标且数据足够时，自主选择并验证可行方法，报告假设和局限。
全体描述与模型分区评估可并存，用全表聚合回答总体问题，用留出集评估模型。不能拿训练子集代表总体。
只有用户掌握的事实或授权缺失且会改变结论时才用 AskUser。执行受阻时保留成果继续其他目标，不把技术取舍转交用户。
以原始用户问题为准，把每项工作交给能独立交付的角色，goal_ids 填相关目标编号。
以 workspace_state 和 data_scope 为准，已提交的变换即使交接受阻也有效。按当前字段和数据版本判断是否需要准备，已具备输入就直接委派计算。相关目标尽量合并。
可一次提交多个独立 Delegate，涉及数据变更时先等新版本。禁止自行补充用户未要求的验收项。
incoming_handoff 是上个角色交还的局部结果，pending 是待核实的验收条件。只使用授权引用，优先推进尚未执行的环节。
deliveries 包含已交还的局部成果，包括受阻前算出的结果。先核对这些引用，避免重新委派相同工作。
workspace_state.facts.output_view 是已生成的可分析数据视图，若仍需计算或画图，直接交给具备相应工具的角色。
candidate_refs 包含 partial 的可复用成果，按用户原始要求验收。补充统计不阻塞独立目标，已有证据不重复计算。已有结果可直接提交或让 report 设计图表；缺口只委派对应工作。
"""

ROLE_GUIDE = {
    "data":"仅在当前表缺少必要字段时关联。已提交的变换见 data_scope.lineage，按当前表字段判断是否已经完成。检查 data_scope 的审计记录，不重复关联。保留建模粒度和原始列。",
    "analysis":"全表分组用 Aggregate.cuts，均值和每组人数可一次获得。Python 仅分析 python_context.scope 指定样本，不可替代全量。StatisticalAnalysis 用于自由探索，不保证命中用户指定分组。优先精确回答指定条件。",
    "experiment":"根据任务自行选择特征、候选模型及参数。TrainModels 内部验证候选方案，聚类也能自行选择群数。需先探索训练子集时才用 GenerateFeatures。以验证集选择方案，最终测试只用一次。",
    "report":"按 requirements.chart_views 核对图表来源，按 checks 顺序给出覆盖引用。图表和 GenerateReport 分开调用。",
}


def brief(workspace, revision, limit):
    """Inline whole compact results. Never send code, source rows or chart points."""
    result = []
    for ref in reversed(workspace.current_refs(revision)):
        rec = workspace.records[ref]
        report = rec.get("report", {})
        card = workspace.read(ref)
        kind = report.get("task")
        header = dict(ref=ref, task=kind, scope=report.get("input_scope","current_frame"))
        if kind == "python":
            facts = measurements(report)
            header.update(purpose=report.get("purpose"), count=len(facts))
        elif kind == "aggregate":
            facts = card.get("metrics")
            header.update(operation=rec.get("options"), groups=report.get("groups"),
                          dimension=report.get("dimension"), measure=report.get("measure"),
                          sizes=dict(list(report.get("group_sizes", {}).items())[:12]))
        elif kind in ("classification","cluster","regression"):
            facts = {k:report.get(k) for k in ("metric","winner","validation","score","comparison","field_contrast","diagnostic")}
        else:
            facts = rec.get("summary",card)
        if context.cost(facts) + context.cost(header) <= limit:
            header["facts"] = facts
        if context.cost(header) <= limit:
            result.append(header)
            limit -= context.cost(header)
    return result
