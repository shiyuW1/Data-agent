"""unsupported独立终态边界：解析校验、确定性兜底、拒答不取数不挂起；全部使用模拟模型。"""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from evaluations.evaluate_business import assess
from stayinsight.text2sql.query_service import QueryService
from stayinsight.workflow.context.conversation import Resolution, resolve, task_from_resolution
from stayinsight.workflow.demo import DemoClient, DemoKnowledge, DemoGenerator
from stayinsight.workflow.runtime import InvestigationRuntime

ROOT = Path(__file__).resolve().parents[1]
CATALOG = {'analysis_views': {'v_order_detail': {'metrics': {'net_gmv': {}}}},
           'unsupported_metrics': ['利润', '入住率']}
U01 = '查询2026年9月各渠道的净利润，必须扣除全部运营成本。如果数据库没有利润或成本数据，请明确说明不能计算，不要用净GMV代替净利润。'


class FakeBudget:
    def reserve(self): pass
    def record_usage(self, *args): pass


class FakeClient:
    def __init__(self, value): self.value = value
    def invoke(self, *args, **kwargs): return dict(self.value)


class ResolutionUnsupportedTests(unittest.TestCase):
    def test_declared_unsupported_passes_to_task(self):
        client = FakeClient({'relation': 'new', 'objective': '查询净利润', 'unsupported_metrics': ['利润']})
        parsed = resolve(client, U01, None, CATALOG, FakeBudget())
        task = task_from_resolution(parsed, U01, 'T_test', 1)
        self.assertEqual(task['unsupported_metrics'], ['利润'])
        self.assertEqual(task['metric_ids'], [])

    def test_unsupported_name_must_come_from_catalog(self):
        client = FakeClient({'relation': 'new', 'objective': '查询', 'unsupported_metrics': ['净利润']})
        with self.assertRaisesRegex(ValueError, 'unsupported_metrics'):
            resolve(client, U01, None, CATALOG, FakeBudget())

    def test_mixed_supported_and_unsupported_requires_clarification(self):
        client = FakeClient({'relation': 'new', 'objective': '查询', 'metric_ids': ['net_gmv'],
                             'unsupported_metrics': ['利润']})
        with self.assertRaisesRegex(ValueError, '澄清范围'):
            resolve(client, '查GMV和利润', None, CATALOG, FakeBudget())

    def test_deterministic_backstop_overrides_clarification(self):
        # 模型漏报且想澄清换指标时，程序仍按目录真值拒答。
        client = FakeClient({'relation': 'new', 'objective': '查询', 'needs_clarification': True,
                             'clarification': '是否改查净GMV？'})
        parsed = resolve(client, U01, None, CATALOG, FakeBudget())
        self.assertEqual(parsed.unsupported_metrics, ['利润'])

    def test_backstop_skipped_when_supported_metric_parsed(self):
        client = FakeClient({'relation': 'new', 'objective': '查询GMV，不是利润', 'metric_ids': ['net_gmv']})
        parsed = resolve(client, '查询GMV，不要利润', None, CATALOG, FakeBudget())
        self.assertEqual(parsed.unsupported_metrics, [])

    def test_backstop_only_for_new_tasks(self):
        client = FakeClient({'relation': 'explain', 'objective': '解释上一轮结果'})
        previous = {'task': {'metric_ids': ['net_gmv'], 'objective': '查询GMV'}}
        parsed = resolve(client, '利润是什么意思？', previous, CATALOG, FakeBudget())
        self.assertEqual(parsed.unsupported_metrics, [])


class RuntimeUnsupportedTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.rt = InvestigationRuntime(ROOT, QueryService(ROOT, DemoKnowledge(), DemoGenerator()),
            DemoClient(), Path(temp.name), mode='offline_scripted')
        self.addCleanup(self.rt.close)

    def start_unsupported(self, resolution):
        with patch('stayinsight.workflow.runtime.resolve', return_value=resolution), \
             patch.object(self.rt.analyst, 'decide', side_effect=AssertionError('拒答不得进入分析节点')):
            return self.rt.start(U01, session='unsupported')

    def test_unsupported_terminal_without_data_or_interrupt(self):
        run = self.start_unsupported(Resolution(relation='new', objective='查询净利润',
            unsupported_metrics=['利润'], needs_clarification=True, clarification='是否改查净GMV？'))
        self.assertEqual(run['status'], 'unsupported')
        self.assertNotIn('clarification', run)
        self.assertEqual(run['evidence'], {})
        self.assertEqual(run['findings'], [])
        self.assertEqual(run['usage']['tool_calls'], 0)
        self.assertTrue(any('利润' in item for item in run['unresolved']))

    def test_report_states_refusal_explicitly(self):
        run = self.start_unsupported(Resolution(relation='new', objective='查询净利润',
            unsupported_metrics=['利润']))
        text = Path(run['report_path']).read_text(encoding='utf-8')
        self.assertIn('状态：unsupported', text)
        self.assertIn('无法计算', text)
        self.assertIn('未使用替代指标', text)
        self.assertNotIn('尚无通过最终审查的结论', text)

    def test_business_assessment_auto_judges_terminal(self):
        run = self.start_unsupported(Resolution(relation='new', objective='查询净利润',
            unsupported_metrics=['利润']))
        result = assess({'kind': 'unsupported'}, run, {}, None)
        self.assertIs(result['auto_pass'], True)
        # 旧缺陷形态：挂起澄清或异常失败都不算正确拒答。
        for status in ('awaiting_user', 'failed', 'partial'):
            degraded = {**run, 'status': status}
            self.assertIs(assess({'kind': 'unsupported'}, degraded, {}, None)['auto_pass'], False)


if __name__ == '__main__':
    unittest.main()