"""One native tool-call decision at a time; runtime remains the only executor."""
import json


class ExecutorAgent:
    def __init__(self,client,registry): self.client=client;self.registry=registry

    def next_action(self,run,budget):
        functions=[{'type':'function','function':{'name':name,'description':'执行'+name,
                   'parameters':schema}} for name,schema in self.registry.descriptions().items()]
        functions.append({'type':'function','function':{'name':'finish_subtask',
            'description':'使用本子任务生成或已读取的证据结束当前子任务','parameters':{'type':'object',
            'properties':{'evidence_ids':{'type':'array','items':{'type':'string'}}},
            'required':['evidence_ids'],'additionalProperties':False}}})
        payload= {'task': run['task'], 'subtask': run['subtask'], 'evidence': [
                    meta for meta in run['evidence'].values() if self.registry.evidence.usable(run, meta)],
                  'subtask_results': run.get('subtask_results', []), 'feedback': run.get('feedback', ''),
                  "input_evidence_ids": run.get(
                      "subtask_input_evidence_ids",
                      [],
                  )}
        payload['last_tool_result'] = run.get('last_tool_result')
        payload['subtask_read_ids'] = run.get('subtask_read_ids', [])
        # 本子任务读取缓存与调用历史：多份证据内容同时可见，避免单槽位视野引起来回重读。
        reads = run.get('subtask_reads', {})
        payload['subtask_reads'] = [entry['payload'] for entry in reads.values()
                                    if entry['payload'] != payload['last_tool_result']]
        payload['subtask_action_history'] = run.get('subtask_action_history', [])
        run['subtask_reads_omitted'] = []
        payload['entity_mappings'] = self.registry.entities
        payload['tool_output_contracts'] = self.registry.output_contracts
        # Explicit cap; large data lives in artifact store, not this context.
        # 超限时先丢弃较早的读取页并记录省略ID，runtime据此放行对应证据的重读。
        while payload['subtask_reads'] and len(json.dumps(payload,ensure_ascii=False))>24000:
            dropped = payload['subtask_reads'].pop(0)
            run['subtask_reads_omitted'].append(dropped['evidence_id'])
        if len(json.dumps(payload,ensure_ascii=False))>24000: raise ValueError('执行上下文过大')
        value=self.client.invoke('executor',payload,{},budget,tools=functions)
        if set(value)!={'name','arguments'}: raise ValueError('非法工具调用协议')
        if value['name']=='finish_subtask':
            ids=value['arguments'].get('evidence_ids',[])
            produced={x['id'] for x in run.get('subtask_results',[]) if 'id' in x}
            produced.update(run.get('subtask_read_ids', []))
            # 分析者声明的输入证据已被接受，可直接随产物一并交付，不必先read_evidence。
            allowed=produced | set(run.get('subtask_input_evidence_ids', []))
            if not isinstance(ids,list) or not ids or any(not isinstance(eid,str) for eid in ids):
                raise ValueError('finish_subtask的evidence_ids必须是非空字符串数组')
            if len(ids)!=len(set(ids)):
                raise ValueError('提交证据ID重复，请去重后重新提交')
            invalid=set(ids)-allowed
            if invalid:
                raise ValueError('证据'+','.join(sorted(invalid))+'不属于本子任务产生、读取或分析者指定的输入；当前可提交：'
                                 +(','.join(sorted(allowed)) or '无')+'。请只引用这些证据，不要重复绘图或取数')
        elif value['name'] not in self.registry.schemas: raise ValueError('未知工具')
        return value
