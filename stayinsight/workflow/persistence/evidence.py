"""Evidence is registered by code, scoped to a run and linked to immutable artifacts."""
import json
from stayinsight.workflow.persistence.storage import digest, write_json, file_hash
from stayinsight.workflow.contracts import Evidence, ExecutionResult, ValidationResult, Check

# 证据登记与验读层
class EvidenceStore:
    def __init__(self, store): self.store = store

    @staticmethod
    def accepted(run):
        """对分析、报告及会话复用可见的证据；旧记录无状态时不默认放行。"""
        return {eid: meta for eid, meta in run.get('evidence', {}).items()
                if meta.get('method_status') == 'accepted'}

    @staticmethod
    def usable(run, meta):
        return (meta.get('method_status') == 'accepted' or
                bool(run.get('subtask') and run.get('subtask_id') and
                     meta.get('method_subtask_id') == run['subtask_id'] and
                     meta.get('method_status') in ('pending', 'rejected')))

    def register(self, run, action_id, payload, validation, parents=()):
        """
        登记已通过 validate_payload 的完整结果，返回证据元数据。
        """
        eid = 'E_' + digest([run['run_id'], action_id])[:16]
        relative = f"runs/{run['run_id']}/evidence/{eid}.json"
        contract = Evidence(
            evidence_id=eid,task_id=run['task']['task_id'],task_version=run['task']['version'],
            result=ExecutionResult(action_id=action_id,status='succeeded',artifact_refs=[relative],complete=True,
                provenance={'tool':payload['tool'],'parents':list(parents)}),
            validation=ValidationResult(action_id=action_id,status='accepted',
                checks=[Check(name=c['name'],status='passed' if c['passed'] else 'failed',detail='程序检查')
                        for c in validation['checks']],limitations=validation.get('limitations',[])),
            dataset_version=run['dataset_version'],metric_version=run['metric_version'],
            grain=payload.get('grain',[]),units=payload.get('units',{}))
        record = {'id': eid, 'run_id': run['run_id'], 'session_id': run['session_id'],
                  'owner': run['owner'], 'action_id': action_id, 'parents': list(parents),
                  'dataset_version': run['dataset_version'], 'metric_version': run['metric_version'],
                  'task': run['task'], 'payload': payload, 'validation': validation,
                  'contract':contract.model_dump(mode='json')}
        path = self.store.artifact(relative)
        if path.exists():
            if json.loads(path.read_text(encoding='utf-8')) != record:
                raise ValueError('同一行动的已有证据内容不一致，拒绝覆盖')
        else:
            write_json(path, record)
        meta = {'id': eid, 'path': relative, 'hash': file_hash(self.store.artifact(relative)),
                'tool': payload['tool'], 'columns': payload.get('columns', []),
                'row_count': len(payload.get('rows', [])), 'units': payload.get('units', {}),
                'complete': True, 'parents': list(parents),
                # execution_status由程序记录：工具已执行成功；method_status=pending只表示待审查，不是执行失败。
                'execution_status': 'succeeded',
                'method_status': 'pending' if run.get('subtask') else 'accepted',
                'method_subtask_id': run.get('subtask_id') if run.get('subtask') else None}
        if payload.get('chart'):
            # 产物摘要来自真实工具结果，供执行者核对，不由模型自行填写成功标志。
            meta['artifact'] = {'type': 'html', 'path': payload['chart'],
                                'exists': self.store.artifact(payload['chart']).exists()}
            meta['applied_spec'] = payload.get('chart_spec', {})
        return meta

    def read(self, run, eid, *, allow_pending=False):
        """
        读取并校验证据（安全取出）
        """
        meta = run['evidence'].get(eid)
        if not meta: raise ValueError('不存在或未授权的证据ID')
        if meta.get('method_status') != 'accepted' and not (allow_pending and self.usable(run, meta)):
            raise ValueError('证据尚未通过方法审查或不属于当前子任务：'+eid)
        path = self.store.artifact(meta['path'])
        if file_hash(path) != meta['hash']: raise ValueError('证据文件已被修改')
        record = json.loads(path.read_text(encoding='utf-8'))
        if record['owner'] != run['owner'] or record['session_id'] != run['session_id']:
            raise PermissionError('证据不属于当前会话')
        if (record['dataset_version'], record['metric_version']) != (run['dataset_version'], run['metric_version']):
            raise ValueError('数据或指标版本变化，必须重新查询')
        return record
