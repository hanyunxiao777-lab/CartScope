"""Typed, versioned observations. Presentation strings never select an action."""

from typing import Literal

from ..modeling.error_analysis import ErrorGroup, Expression

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    NonNegativeInt,
    PositiveInt,
    model_validator,
)

Task = Literal["classification", "regression", "cluster", "stats"]
View = Literal["fields","comparison", "importance", "diagnostic","error_distribution","items","stats0","stats1","stats2","stats3","stats4"]


class Output(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class Route(Output):
    task: Task
    target: int = Field(ge=-1)


class Features(Output):
    ref: PositiveInt
    task: Task
    sizes: list[NonNegativeInt] = Field(min_length=3, max_length=3)
    derived: list[str]
    skipped: NonNegativeInt


class Training(Output):
    field_contrast: dict | None = None
    ref: PositiveInt
    task: Task
    metric: str | None
    winner: str | None
    validation: FiniteFloat | None
    findings: NonNegativeInt
    charts: list[View]

    @model_validator(mode="after")
    def evidence(self):
        if self.task != "stats" and (
            not self.metric or not self.winner or self.validation is None
        ):
            raise ValueError("missing validation evidence")
        return self


class Point(Output):
    label: str
    value: FiniteFloat


class Comparison(Output):
    metric: str
    maximize: bool
    comparison: list[Point] = Field(min_length=1)


class Importance(Output):
    importance: list[Point] = Field(min_length=1)


class Group(Output):
    index: NonNegativeInt
    count: NonNegativeInt
    used: bool | None


class Ablation(Output):
    groups: list[Group]


class PlotReview(Output):
    complete: PositiveInt
    omitted: NonNegativeInt
    sampled: bool
    overlapping_points: NonNegativeInt | None = None
    empty_bins: NonNegativeInt | None = None


class Chart(Output):
    review: PlotReview | None = None
    view: View
    count: PositiveInt


class Preparation(Output):
    rows: NonNegativeInt
    excluded: list[NonNegativeInt]


class Distribution(Output):
    column: NonNegativeInt
    valid: NonNegativeInt
    distinct: NonNegativeInt
    quartile_skew: FiniteFloat | None = None
    outside_fences: NonNegativeInt | None = None


class Quality(Output):
    distribution: list[Distribution] = Field(default_factory=list)
    ref: PositiveInt
    rows: NonNegativeInt
    duplicates: NonNegativeInt
    constants: list[NonNegativeInt]
    missing: list[list[NonNegativeInt]]


class Aggregate(Output):
    ref: PositiveInt
    used: NonNegativeInt
    groups: NonNegativeInt
    input_scope: str = "current_frame"
    scope_rows: NonNegativeInt | None = None
    group_sizes: dict[str, NonNegativeInt] | None = None


class Computation(Output):
    input_scope: str = 'current_frame'
    ref: PositiveInt
    used: PositiveInt
    missing: NonNegativeInt
    count: PositiveInt
    charts: list[View]


class FrameColumn(Output):
    i: NonNegativeInt
    name: str
    role: str

class FrameField(Output):
    name: str
    distinct: NonNegativeInt
    missing: NonNegativeInt

class FrameSource(Output):
    source: NonNegativeInt
    rows: PositiveInt
    fields: list[FrameField]

class FrameUpdate(Output):
    version: NonNegativeInt
    available: list[NonNegativeInt]
    reused: bool
    fields: list[FrameColumn]
    sources: list[FrameSource]
    changes: list[dict[str, int | str | list[str]]]

SCHEMAS = {
    "TransformFrame": FrameUpdate,
    "RunPython": Computation,
    "ProfileDataset": Quality,
    "InspectDataQuality": Quality,
    "Aggregate": Aggregate,
    "PrepareDataset": Preparation,
    "InferAnalysisTask": Route,
    "GenerateFeatures": Features,
    "TrainModels": Training,
    "OptimizeDecision": Training,
    "StatisticalAnalysis": Training,
    "EvaluateFeatures": Ablation,
    "EvaluateModels": Comparison,
    "ExplainModel": Importance,
    "BuildVisualization": Chart,
}


def observation(name, data):
    typed = SCHEMAS[name].model_validate(data)
    return {
        "schema_version": 1,
        "tool": name,
        "status": "ok",
        **typed.model_dump(mode="json"),
    }


class ValidationAudit(Output):
    accuracy: FiniteFloat
    precision: FiniteFloat | None
    recall: FiniteFloat
    macro_f1: FiniteFloat
    selected: NonNegativeInt
    hits: NonNegativeInt
    threshold: FiniteFloat | None
    beats_majority_accuracy: bool
    zero_recall: bool


class ConstraintCheck(Output):
    floor: FiniteFloat
    recall: FiniteFloat
    precision: FiniteFloat | None
    met: bool
    fp: NonNegativeInt
    missed: NonNegativeInt
    threshold: FiniteFloat | None


class Trial(Output):
    constraint: ConstraintCheck | None = None
    balanced: bool | None = None
    errors: dict[Literal["fp", "fn"], ErrorGroup] | None = None
    interactions: list[Expression] | None = None
    quality: dict[Literal["accuracy", "macro_f1"], ValidationAudit] | None = None
    id: PositiveInt
    based_on: NonNegativeInt
    family: Literal["linear", "extra_trees", "XGBoost", "LightGBM", "CatBoost"]
    features: Literal["base", "screen"]
    extension: Literal["off", "rank", "stack", "both"]
    tune: bool
    status: Literal["ok", "failed", "budget_exhausted"]
    seconds: FiniteFloat = Field(ge=0)
    validation: FiniteFloat | None = None
    model: str | None = None
    columns: PositiveInt | None = None
    gain: FiniteFloat | None = None
    gain_vs_reference: FiniteFloat | None = None
    cv: FiniteFloat | None = None
    fold_scores: list[FiniteFloat] | None = Field(None, min_length=3, max_length=3)
    groups_kept: NonNegativeInt | None = None
    error_code: Literal["no_candidate", "fit_limit", "time_limit"] | None = None

    @model_validator(mode="after")
    def check_result(self):
        if self.based_on >= self.id:
            raise ValueError("invalid reference")
        if self.status == "ok":
            if self.validation is None or not self.model or self.error_code:
                raise ValueError("invalid trial evidence")
        elif self.validation is not None or not self.error_code:
            raise ValueError("invalid failure")
        return self


class InvalidField(Output):
    field: tuple[str | int, ...]
    type: str


class PythonDiagnostic(BaseModel):
    model_config = ConfigDict(extra="forbid")
    phase: str
    kind: str
    line: int | None = None
    column: int | None = None
    symbol: str | None = None
    function: str | None = None
    argument_lengths: list[int | None] | None = None
    eligible_columns: list[int]
    expected_arguments: int | None = None
    provided_arguments: int | None = None
    selected_columns: list[int | str]
    input_rows: int
    missing_by_position: list[int | None]
    attempts_left: NonNegativeInt


class Failure(Output):
    diagnostic: PythonDiagnostic | None = None
    schema_version: Literal[1] = 1
    status: Literal["error"] = "error"
    tool: str
    error_code: Literal["invalid_arguments", "insufficient_data", "execution_error"]
    invalid: list[InvalidField] | None = None
    insufficient: str | None = None
    suggestion: str | None = None
    error: str | None = None


class LockedSearch(Output):
    schema_version: Literal[1]
    stop_code: Literal[
        "experiment_limit",
        "time_limit",
        "fit_limit",
        "agent_finalized",
        "planner_timeout",
        "invalid_actions",
    ]
    count: PositiveInt
    fits: NonNegativeInt
    locked: Literal[True]
    candidates: list[str] = Field(min_length=1)


def trial_feedback(row):
    return Trial.model_validate(
        {k: v for k, v in row.items() if k not in ("plan", "fingerprint", "error")}
    ).model_dump(mode="json", exclude_none=True)
