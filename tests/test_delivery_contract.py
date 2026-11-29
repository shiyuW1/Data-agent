"""交付契约边界：解析继承、收尾字段/工具校验；全部使用模拟模型，不代表真实模型准确率。"""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from stayinsight.text2sql.query_service import QueryService
from stayinsight.workflow.context.conversation import Resolution, resolve, task_from_resolution
from stayinsight.workflow.demo import DemoClient, DemoKnowledge, DemoGenerator
from stayinsight.workflow.runtime import InvestigationRuntime

ROOT = Path(__file__).resolve().parents[1]
CATALOG = {'analysis_views': {'v_order_detail': {'metrics': {'net_gmv': {}}}}}


class FakeBudget:
    def reserve(self): pass
    def record_usage(self, *args): pass


class FakeClient:
    def __init__(self, value): self.value = value
    def invoke(self, *args, **kwargs): return deepcopy(self.value)


class ResolutionContractTests(unittest.TestCase):
    def previous(self):
        return {'task': {'output_fields': ['channel_id', 'value'],
                         'output_units': {'value': 'CNY'},
                         'required_tools': ['compare_periods']}}

    def test_modify_inherits_missing_contract(self):
        client = FakeClient({'relation': 'modify', 'objective': '只看渠道A', 'metric_ids': ['net_gmv']})
        parsed = resolve(client, '只看渠道A', self.previous(), CATALOG, FakeBudget())
        self.assertEqual(parsed.output_fields, ['channel_id', 'value'])
        self.assertEqual(parsed.output_units, {'value': 'CNY'})
        self.assertEqual(parsed.required_tools, ['compare_periods'])

    def test_explicit_contract_overrides_inheritance(self):
        client = FakeClient({'relation': 'modify', 'objective': '改返回city', 'metric_ids': ['net_gmv'],
                             'output_fields': ['city', 'value']})
        parsed = resolve(client, '改返回city', self.previous(), CATALOG, FakeBudget())
        self.assertEqual(parsed.output_fields, ['city', 'value'])
        # 未显式改变的其余契约仍继承。
        self.assertEqual(parsed.required_tools, ['compare_periods'])

    def test_new_does_not_inherit(self):
        client = FakeClient({'relation': 'new', 'objective': '新问题', 'metric_ids': ['net_gmv']})
        parsed = resolve(client, '新问题', self.previous(), CATALOG, FakeBudget())
        self.assertEqual(parsed.output_fields, [])
        self.assertEqual(parsed.required_tools, [])

    def test_explicit_empty_clears_old_contract(self):
        client=FakeClient({'relation':'modify','objective':'取消旧交付要求','metric_ids':['net_gmv'],
                           'output_fields':[],'output_units':{},'required_tools':[]})
        parsed=resolve(client,'取消旧要求',self.previous(),CATALOG,FakeBudget())
        self.assertEqual(parsed.output_fields,[])
        self.assertEqual(parsed.output_units,{})
        self.assertEqual(parsed.required_tools,[])

    def test_task_from_resolution_passes_contract(self):
        resolution = Resolution(relation='new', objective='查询', metric_ids=['net_gmv'],
                                output_fields=['channel_id', 'value'], output_units={'value': 'CNY'},
                                required_tools=['compare_periods'])
        task = task_from_resolution(resolution, '查询', 'T_test', 1)
        self.assertEqual(task['output_fields'], ['channel_id', 'value'])
        self.assertEqual(task['output_units'], {'value': 'CNY'})
        self.assertEqual(task['required_tools'], ['compare_periods'])


class RuntimeContractTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.rt = InvestigationRuntime(ROOT, QueryService(ROOT, DemoKnowledge(), DemoGenerator()),
            DemoClient(), Path(temp.name), mode='offline_scripted')
        self.addCleanup(self.rt.close)
        self.completed = self.rt.start('比较', session='contract')
        self.compare_id = next(e for e, m in self.completed['evidence'].items()
                               if m['tool'] == 'compare_periods')
        self.findings = [{'claim': '各渠道净GMV均下降。', 'claim_type': 'observation',
                          'evidence_ids': [self.compare_id], 'limitations': []}]

    def propose(self, task_extra):
        run = deepcopy(self.completed)
        run['task'].update(task_extra)
        decision = {'kind': 'propose_finish', 'findings': deepcopy(self.findings), 'unresolved': []}
        with patch.object(self.rt.analyst, 'decide', return_value=decision):
            return self.rt._analyst({'run': run})

    def test_unknown_required_tool_rejected_at_resolution(self):
        resolution = Resolution(relation='new', objective='查询', metric_ids=['net_gmv'],
                                required_tools=['no_such_tool'])
        run = deepcopy(self.completed)
        run['message'] = '查询'
        with patch('stayinsight.workflow.runtime.resolve', return_value=resolution):
            result = self.rt._conversation({'run': run})
        self.assertEqual(result['route'], 'ask')
        self.assertIn('未知工具要求', result['run']['clarification'])

    def test_missing_output_field_blocks_finish(self):
        result = self.propose({'output_fields': ['value']})
        self.assertEqual(result['route'], 'analyst')
        self.assertIn('交付缺少用户要求的字段：value', result['run']['feedback'])
        # 被拒的候选结论不得进入审查；残留的旧candidate不被更新。
        self.assertNotEqual(result['run'].get('candidate'), self.findings)

    def test_missing_required_tool_blocks_finish(self):
        result = self.propose({'required_tools': ['decompose_ratio']})
        self.assertEqual(result['route'], 'analyst')
        self.assertIn('decompose_ratio', result['run']['feedback'])

    def test_satisfied_contract_proceeds_to_review(self):
        result = self.propose({'output_fields': ['group', 'change'],
                               'required_tools': ['compare_periods']})
        self.assertEqual(result['route'], 'review')
        self.assertEqual(result['run']['candidate'], self.findings)

    def test_empty_contract_keeps_existing_behavior(self):
        result = self.propose({})
        self.assertEqual(result['route'], 'review')

    def test_units_checked_even_without_field_requirement(self):
        for unit in ['percentage_point','missing']:
            result=self.propose({'output_units':{'change':unit}})
            self.assertEqual(result['route'],'analyst')
            self.assertIn('交付单位不符合要求',result['run']['feedback'])
        self.assertEqual(self.propose({'output_units':{'change':'CNY'}})['route'],'review')

    def test_tool_ancestors_count_but_not_ancestor_fields(self):
        records={
            'chart':{'payload':{'tool':'render_chart','columns':['group','change'],'units':{'change':'CNY'}},'parents':['compare']},
            'compare':{'payload':{'tool':'compare_periods','columns':['group','change','baseline']},'parents':[]}}
        run={'task':{'required_tools':['compare_periods'],'output_fields':['change'],'output_units':{'change':'CNY'}}}
        findings=[{'evidence_ids':['chart']}]
        with patch.object(self.rt.evidence,'read',side_effect=lambda run,eid:records[eid]):
            self.rt._check_delivery_contract(run,findings)
            run['task']['output_fields']=['baseline']
            with self.assertRaisesRegex(ValueError,'交付缺少'):
                self.rt._check_delivery_contract(run,findings)
            run['task']['output_fields']=[]
            records['compare']['parents']=['chart']
            with self.assertRaisesRegex(ValueError,'依赖循环'):
                self.rt._check_delivery_contract(run,findings)

    def test_subtask_delivery_missing_required_fields_rejected(self):
        run = deepcopy(self.completed)
        run['subtask'] = {'kind': 'subtask', 'objective': '交付value',
                          'expected_output': {'required_fields': ['value'], 'grain': [],
                                              'units': {}, 'require_complete': True}}
        run['subtask_id'] = 'ST_contract_probe'
        run['subtask_submission'] = [self.compare_id]
        run['subtask_results'] = [self.completed['evidence'][self.compare_id]]
        run['subtask_read_ids'] = []
        result = self.rt._subtask_review({'run': run})
        self.assertEqual(result['route'], 'executor')
        self.assertIn('子任务交付缺少约定字段：value', result['run']['feedback'])

    def test_subtask_delivery_matching_fields_accepted(self):
        run = deepcopy(self.completed)
        run['subtask'] = {'kind': 'subtask', 'objective': '交付比较结果',
                          'expected_output': {'required_fields': ['group', 'baseline', 'current', 'change'],
                                              'grain': ['group'], 'units': {}, 'require_complete': True}}
        run['subtask_id'] = 'ST_contract_ok'
        run['subtask_submission'] = [self.compare_id]
        run['subtask_results'] = [self.completed['evidence'][self.compare_id]]
        run['subtask_read_ids'] = []
        with patch.object(self.rt.client, 'invoke', side_effect=AssertionError('已接受证据不应重复审查')):
            result = self.rt._subtask_review({'run': run})
        self.assertEqual(result['route'], 'analyst')


if __name__ == '__main__':
    unittest.main()
