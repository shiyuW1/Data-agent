"""把用户自然语言对话，解析成版本化结构化任务；如果意图模糊，显式中断、发起澄清，而不是自行猜测"""
import json
from typing import Literal
from pydantic import Field
from stayinsight.workflow.contracts import Contract, TaskSpec, Text


class Resolution(Contract):
    relation: Literal['new','modify','explain','clarify']
    objective: Text
    metric_ids: list[Text] = Field(default_factory=list)
    periods: list[dict] = Field(default_factory=list)
    filters: dict = Field(default_factory=dict)
    dimensions: list[Text] = Field(default_factory=list)
    output_fields: list[Text] = Field(default_factory=list, description='仅用户明确指定的输出列名；没有指定列名时为[]，不能从指标或分组维度猜测列名')
    output_units: dict[str, Text] = Field(default_factory=dict, description='键为output_fields中的实际输出列名，不是指标ID；未指定输出列名时为{}，单位要求保留在objective')
    required_tools: list[Text] = Field(default_factory=list, description='仅用户明确点名必须调用的工具；普通比较动词不等于compare_periods，比率分解只记decompose_ratio')
    unsupported_metrics: list[Text] = Field(default_factory=list)
    needs_clarification: bool = False
    clarification: str = ''


def resolve(client, message, previous, catalog, budget, entities=None):
    entities = entities or {}
    if previous:
        previous={k:v for k,v in previous.items() if k in {'task','findings','clarification','result_previews','history'}}
        # Long history is expendable; structured task and result selections are not.
        while len(json.dumps(previous,ensure_ascii=False))>12000 and previous.get('history'):
            previous['history']=previous['history'][1:]
        if len(json.dumps(previous,ensure_ascii=False))>16000:raise ValueError('历史任务过大，请明确本轮范围')
    value=client.invoke('conversation',{'message':message,'previous':previous,'catalog':catalog,
                        'entity_mappings':entities},
                        Resolution.model_json_schema(),budget)
    parsed=Resolution.model_validate_json(json.dumps(value))
    if parsed.needs_clarification and not parsed.clarification.strip(): raise ValueError('缺少澄清问题')
    if parsed.relation!='new' and not previous: raise ValueError('没有可继承的历史任务')
    metrics={k for info in catalog['analysis_views'].values() for k in info['metrics']}
    if not set(parsed.metric_ids)<=metrics: raise ValueError('未知指标')
    unsupported=catalog.get('unsupported_metrics',[])
    if not set(parsed.unsupported_metrics)<=set(unsupported): raise ValueError('不支持指标声明必须来自目录unsupported_metrics')
    if parsed.unsupported_metrics and parsed.metric_ids: raise ValueError('任务同时包含支持与不支持的指标，请澄清范围')
    # 确定性兜底：新任务未解析出任何支持指标、但消息明确提及目录不支持指标时，直接拒答而非澄清或猜测。
    if parsed.relation=='new' and not parsed.metric_ids and not parsed.unsupported_metrics:
        mentioned=[m for m in unsupported if m in message]
        if mentioned:parsed.unsupported_metrics=mentioned
    # 非新任务默认继承上一轮交付契约，避免模型遗漏时丢失用户明确的字段/工具要求。
    if previous and parsed.relation!='new':
        old_task=previous.get('task') or {}
        for field in ('output_fields','output_units','required_tools'):
            if field not in parsed.model_fields_set and old_task.get(field):
                setattr(parsed,field,old_task[field])
    return parsed


def task_from_resolution(resolution, question, task_id, version):
    """
    把解析好的 Resolution 转换成下游执行层需要的 TaskSpec
    """
    return TaskSpec.model_validate_json(json.dumps({'task_id':task_id,'version':version,
        'question':question,'objective':resolution.objective,'metric_ids':resolution.metric_ids,
        'periods':resolution.periods,'filters':resolution.filters,'dimensions':resolution.dimensions,
        'output_fields':resolution.output_fields,'output_units':resolution.output_units,
        'required_tools':resolution.required_tools,
        'unsupported_metrics':resolution.unsupported_metrics,
        'unresolved':[resolution.clarification] if resolution.needs_clarification else []})).model_dump(mode='json')
