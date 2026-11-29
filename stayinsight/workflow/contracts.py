"""JSON 通信协议。模型提出建议；运行时拥有 ID 和验证。"""
from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints, TypeAdapter, field_validator, model_validator

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Contract(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)

# 时间规范
class Period(Contract):
    column: Text
    start: date
    end: date

    @model_validator(mode='after')
    def ordered(self):
        if self.start > self.end:
            raise ValueError('Period start must not exceed end')
        return self

# 任务规范
class TaskSpec(Contract):
    task_id: Text
    version: int = Field(default=1, ge=1)
    question: Text
    objective: Text
    metric_ids: list[Text] = Field(default_factory=list)
    periods: list[Period] = Field(default_factory=list)
    filters: dict[str, JsonValue] = Field(default_factory=dict)
    dimensions: list[Text] = Field(default_factory=list)
    unresolved: list[Text] = Field(default_factory=list)
    # 用户明确的交付契约：输出字段名、单位与必须使用的工具；程序在收尾时校验。
    output_fields: list[Text] = Field(default_factory=list)
    output_units: dict[str, Text] = Field(default_factory=dict)
    required_tools: list[Text] = Field(default_factory=list)
    # 用户请求但目录明确不支持的指标；非空时任务以unsupported终态拒答，不用替代指标。
    unsupported_metrics: list[Text] = Field(default_factory=list)

# 绘图展示约定：分析者的expected_output.chart与执行者的render_chart参数共用此类型，
# 该Schema是绘图能力的唯一来源；每个字段都在tools/charts.py中真实实现。
class ChartSpec(Contract):
    chart_type: Literal['bar', 'line', 'scatter'] = Field(description='图表类型：bar柱状图、line折线图、scatter散点图')
    x: Text = Field(description='横轴字段名，必须是输入证据的列')
    y: Text = Field(description='纵轴数值字段名，必须是输入证据的列')
    title: Text | None = Field(default=None, description='图表标题')
    x_label: Text | None = Field(default=None, description='横轴显示名称；缺省用x字段名')
    y_label: Text | None = Field(default=None, description='纵轴显示名称；缺省用y字段名加单位')
    label_mapping: dict[str, Text] = Field(default_factory=dict, description='横轴值到显示标签的映射，如{"CH01":"渠道A"}；未覆盖的值保留原文')
    show_values: bool = Field(default=False, description='是否在数据点旁标注数值')
    value_format: Text | None = Field(default=None, description='数值标注的Python格式，如",.2f"；仅影响显示，不改变数据')
    sort_by: Text | None = Field(default=None, description='排序列名，必须是输入证据的列；缺省保持证据行序')
    sort_descending: bool = Field(default=True, description='排序方向；默认降序')

    @field_validator('value_format')
    @classmethod
    def usable_format(cls, value):
        if value is not None:
            try:
                format(1.0, value)
            except (ValueError, TypeError):
                raise ValueError('value_format不是有效的数值格式，例如",.2f"')
        return value

# 执行输出：	希望得到哪些字段、什么粒度、是否要求完整结果
class ExpectedOutput(Contract):
    required_fields: list[Text] = Field(default_factory=list)
    grain: list[Text] = Field(default_factory=list)
    units: dict[str, Text] = Field(default_factory=dict)
    require_complete: bool = True
    # 可选图表交付约定；声明后子任务必须交付符合配置的render_chart证据，程序在收尾时对照。
    chart: ChartSpec | None = None

# 工具请求
class ToolRequest(Contract):
    kind: Literal['tool']
    tool_name: Text
    arguments: dict[str, JsonValue] = Field(default_factory=dict)

# 子任务请求
class SubtaskRequest(Contract):
    kind: Literal['subtask']
    objective: Text
    expected_output: ExpectedOutput


Request = Annotated[ToolRequest | SubtaskRequest, Field(discriminator='kind')]

# 动作申请：分析 Agent提出的行动及其目的
class ActionProposal(Contract):
    purpose: Text
    input_evidence_ids: list[Text] = Field(default_factory=list)
    request: Request

# 动作批准：程序给行动分配编号后形成的正式请求
class ActionRequest(Contract):
    """Runtime envelope, never accepted directly as an analyst decision."""
    action_id: Text
    task_id: Text
    task_version: int = Field(ge=1)
    proposal: ActionProposal

# 结论规范：分析结论及其证据引用
class Finding(Contract):
    claim: Text
    claim_type: Literal['observation', 'numerical_contribution', 'hypothesis']
    evidence_ids: list[Text] = Field(default_factory=list)
    limitations: list[Text] = Field(default_factory=list)

    @model_validator(mode='after')
    def grounded(self):
        if self.claim_type != 'hypothesis' and not self.evidence_ids:
            raise ValueError('Facts and contributions require evidence')
        return self

# 分析agent能做的四种决策：执行动作（需要动作申请）；需要用户补充信息；行动结束；证据不足
class DecisionContext(Contract):
    plan: list[Text] = Field(default_factory=list)
    hypotheses: list[Text] = Field(default_factory=list)


class RequestAction(DecisionContext):
    kind: Literal['request_action']
    action: ActionProposal


class RequestUser(DecisionContext):
    kind: Literal['request_user']
    question: Text
    missing_fields: list[Text] = Field(min_length=1)


class ProposeFinish(DecisionContext):
    kind: Literal['propose_finish']
    findings: list[Finding] = Field(min_length=1)
    unresolved: list[Text] = Field(default_factory=list)


class InsufficientEvidence(DecisionContext):
    kind: Literal['insufficient_evidence']
    gaps: list[Text] = Field(min_length=1)
    findings: list[Finding] = Field(default_factory=list)

# 四选一
AnalystDecision = Annotated[
    RequestAction | RequestUser | ProposeFinish | InsufficientEvidence,
    Field(discriminator='kind'),
]
# 单agent对照模式
decision_adapter = TypeAdapter(AnalystDecision)

# 双Agent模式：分析者只能委派子任务，不能指定工具调用。
class DelegationProposal(Contract):
    purpose: Text
    input_evidence_ids: list[Text] = Field(default_factory=list)
    request: SubtaskRequest


class DelegateAction(DecisionContext):
    kind: Literal["request_action"]
    action: DelegationProposal


DelegatingAnalystDecision = Annotated[
    DelegateAction | RequestUser | ProposeFinish | InsufficientEvidence,
    Field(discriminator="kind"),
]

delegating_decision_adapter = TypeAdapter(DelegatingAnalystDecision)

class ExecutionError(Contract):
    code: Text
    message: Text
    retryable: bool = False


class Usage(Contract):
    model_calls: int = Field(default=0, ge=0)
    tool_calls: int = Field(default=0, ge=0)
    elapsed_seconds: float = Field(default=0.0, ge=0)

# 执行结果：执行成功、失败或需要补充信息
class ExecutionResult(Contract):
    action_id: Text
    status: Literal['succeeded', 'failed', 'needs_input']
    artifact_refs: list[Text] = Field(default_factory=list)
    provenance: dict[str, JsonValue] = Field(default_factory=dict)
    complete: bool = False
    error: ExecutionError | None = None
    missing_fields: list[Text] = Field(default_factory=list)
    usage: Usage = Field(default_factory=Usage)

    @model_validator(mode='after')
    def consistent(self):
        if self.status == 'succeeded':
            if not self.artifact_refs or self.error or self.missing_fields:
                raise ValueError('Success requires artifacts and no error/missing fields')
        elif self.status == 'failed':
            if self.error is None or self.complete:
                raise ValueError('Failure requires error and cannot be complete')
        elif not self.missing_fields or self.error or self.complete:
            raise ValueError('needs_input requires missing_fields, no error and incomplete result')
        return self


class Check(Contract):
    name: Text
    status: Literal['passed', 'failed', 'not_checked']
    detail: Text

# 校验结果：结果通过了哪些检查，存在哪些限制
class ValidationResult(Contract):
    action_id: Text
    status: Literal['accepted', 'rejected', 'limited']
    checks: list[Check] = Field(min_length=1)
    limitations: list[Text] = Field(default_factory=list)

    @model_validator(mode='after')
    def consistent(self):
        failed = any(c.status == 'failed' for c in self.checks)
        if self.status == 'accepted' and (failed or not any(c.status == 'passed' for c in self.checks)):
            raise ValueError('Acceptance needs a passed check and no failed checks')
        if self.status == 'rejected' and not failed:
            raise ValueError('Rejection needs a failed check')
        if self.status == 'limited' and not self.limitations:
            raise ValueError('Limited evidence needs explicit limitations')
        return self

# 证据规范：将执行结果、校验结果和数据版本关联起来
class Evidence(Contract):
    evidence_id: Text
    task_id: Text
    task_version: int = Field(ge=1)
    result: ExecutionResult
    validation: ValidationResult
    dataset_version: Text
    metric_version: Text
    grain: list[Text] = Field(default_factory=list)
    units: dict[str, Text] = Field(default_factory=dict)

    @model_validator(mode='after')
    def matched(self):
        if self.result.action_id != self.validation.action_id:
            raise ValueError('Validation must refer to the same action')
        if self.result.status != 'succeeded':
            raise ValueError('Failed execution is a record, not evidence')
        return self
