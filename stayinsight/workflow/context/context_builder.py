"""Bounded, role-specific views; never silently truncate the task contract."""
import json
from stayinsight.workflow.persistence.evidence import EvidenceStore


def build_context(run, evidence_store, catalog, limit, role='analyst'):
    """
    内部上下文构造器，根据剩余字符配额，挑选、压缩、排序证据与目录，做检索 / 摘要 / 截断
    """
    visible = EvidenceStore.accepted(run)
    context={'task':run['task'],'catalog':catalog,'hypotheses':run.get('hypotheses',[]),
             'plan':run.get('plan',[]),'strategy':run.get('strategy','dual'),
             'feedback':run.get('feedback',''),'failures':run.get('failures',[])[-3:],
             'experiences':run.get('experiences',[]),'evidence':[],
             'note':'证据预览不是完整结果；不得把预览行数当总体。计算使用证据ID。',
             'last_tool_result':None,
             'available_evidence_ids':list(visible),
             'omitted_evidence_ids':list(visible),
             'omitted_read_result_id':None}

    def size():
        return len(json.dumps(context,ensure_ascii=False))

    # 先为完整目录预留预算；目录仅列可访问证据，不表示已展示内容。
    if size()>limit:
        context['experiences']=[]
    if size()>limit:
        raise ValueError('任务与证据目录超过上下文预算，请缩小任务')

    last_result=run.get('last_tool_result')
    last_id=last_result.get('evidence_id') if last_result else None
    if last_id in visible:
        # 保留实际读取页（可能offset>0），不能用前8行预览冒充读取结果。
        evidence_store.read(run,last_id)
        context['last_tool_result']=last_result
        context['omitted_evidence_ids'].remove(last_id)
        if size()>limit:
            context['experiences']=[]
        if size()>limit:
            context['last_tool_result']=None
            context['omitted_evidence_ids']=list(visible)
            context['omitted_read_result_id']=last_id
            if size()>limit:
                raise ValueError('任务与证据目录超过上下文预算，请缩小任务')

    priority=([last_id] if last_id in visible else [])+list(reversed(run.get('subtask_read_ids',[])))
    ordered=list(dict.fromkeys(priority+list(reversed(list(visible)))))
    for eid in ordered:
        if eid not in visible:continue
        record=evidence_store.read(run,eid); payload=record['payload']
        item={'id':eid,'tool':payload['tool'],'columns':payload.get('columns',[]),
              'row_count':len(payload.get('rows',[])),'preview':payload.get('rows',[])[:8],
              'summary':payload.get('summary',{}),'units':payload.get('units',{}),
              'checks':record['validation'],'source_task':record['task']}
        if payload.get('chart'):
            # 图表产物与实际配置来自真实工具结果，供分析者核对交付。
            item['artifact']={'type':'html','path':payload['chart']}
            item['applied_spec']=payload.get('chart_spec',{})
        context['evidence'].append(item)
        omitted_before=context['omitted_evidence_ids']
        context['omitted_evidence_ids']=[value for value in omitted_before if value!=eid]
        if size()>limit:
            context['evidence'].pop()
            context['omitted_evidence_ids']=omitted_before
            continue
    return context

def build_final_review_context(run, evidence_store, catalog, limit):
    """
    为最终审查组织候选结论及其引用证据。

    limit限制的是本函数返回内容的JSON字符数，
    不是整个模型请求的token数。
    """
    findings = run.get("candidate", [])

    # 按首次出现的顺序去重，避免重复加载相同证据。
    evidence_ids = list(
        dict.fromkeys(
            evidence_id
            for finding in findings
            for evidence_id in finding.get("evidence_ids", [])
        )
    )

    records = [
        evidence_store.read(run, evidence_id)
        for evidence_id in evidence_ids
    ]

    # 同时考虑当前任务和证据来源任务的指标。
    metric_ids = set(run["task"].get("metric_ids", []))

    for record in records:
        metric_ids.update(
            record.get("task", {}).get("metric_ids", [])
        )

    metric_definitions = []

    for view_name, view in catalog["analysis_views"].items():
        for metric_id, definition in view["metrics"].items():
            if metric_id in metric_ids:
                metric_definitions.append({
                    "view": view_name,
                    "metric_id": metric_id,
                    "definition": definition,
                    "grain": view.get("grain"),
                    "default_time_column": view.get(
                        "default_time_column"
                    ),
                })

    context = {
        "findings": findings,
        "metric_definitions": metric_definitions,
        "evidence": [],
        "instructions": (
            "仅依据结论引用的证据进行审查。"
            "result_complete表示工具结果是否完整；"
            "is_preview表示当前展示是否省略了结果行。"
            "不能把未展示的行判断为数据库缺失。"
            "无法从已展示内容和summary验证的结论，应要求补充证据。"
            "字段没有明确单位时，不得自行假定单位或换算。"
        ),
    }

    full_rows = []

    for evidence_id, record in zip(evidence_ids, records):
        payload = record["payload"]
        rows = payload.get("rows", [])

        item = {
            "evidence_id": evidence_id,
            "tool": payload.get("tool"),
            "source_task": record.get("task", {}),
            "columns": payload.get("columns", []),
            "units": payload.get("units", {}),
            "summary": payload.get("summary", {}),
            "validation": record.get("validation", {}),
            "result_complete": bool(payload.get("complete")),
            "total_rows": len(rows),
            "shown_rows": 0,
            "omitted_rows": len(rows),
            "is_preview": bool(rows),
            "rows": [],
        }

        context["evidence"].append(item)
        full_rows.append(rows)

    def context_size():
        return len(
            json.dumps(context, ensure_ascii=False)
        )

    # 结论、证据目录及必要元数据都不能静默丢弃。
    if context_size() > limit:
        raise ValueError(
            "最终审查的结论和证据元数据超过上下文预算；"
            "请减少重复结论或生成更精简的汇总证据"
        )

    # 轮流给各份证据增加一行，避免第一份大表占满预算。
    positions = [0] * len(full_rows)
    blocked = set()

    while True:
        added = False

        for index, rows in enumerate(full_rows):
            if index in blocked:
                continue

            position = positions[index]

            if position >= len(rows):
                continue

            item = context["evidence"][index]
            item["rows"].append(rows[position])

            shown = position + 1
            item["shown_rows"] = shown
            item["omitted_rows"] = len(rows) - shown
            item["is_preview"] = shown < len(rows)

            if context_size() <= limit:
                positions[index] = shown
                added = True
            else:
                # 本行放不下：恢复原状态，并保留明确的预览标记。
                item["rows"].pop()
                item["shown_rows"] = position
                item["omitted_rows"] = len(rows) - position
                item["is_preview"] = position < len(rows)
                blocked.add(index)

        if not added:
            break

    return context
