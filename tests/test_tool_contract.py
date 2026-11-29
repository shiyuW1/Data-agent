"""工具输入契约与错误后修复边界：宽表要求、可执行错误反馈、重复请求差异化提示；全部离线。"""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from stayinsight.text2sql.query_service import QueryService
from stayinsight.workflow.demo import DemoClient, DemoKnowledge, DemoGenerator
from stayinsight.workflow.runtime import InvestigationRuntime
from stayinsight.workflow.tools.registry import RatioArgs, CompareArgs, Registry
from stayinsight.workflow.tools.statistics import compare_periods, decompose_ratio

ROOT = Path(__file__).resolve().parents[1]
LONG_ROWS = [{'agent_id': 'A1', 'period': 'p0', 'lose_count': 3, 'sample_count': 30},
             {'agent_id': 'A1', 'period': 'p1', 'lose_count': 4, 'sample_count': 40}]
WIDE_ROWS = [{'agent_id': 'A1', 'n0': 3, 'd0': 30, 'n1': 5, 'd1': 40},
             {'agent_id': 'A2', 'n0': 2, 'd0': 20, 'n1': 1, 'd1': 25}]


class StatisticsContractTests(unittest.TestCase):
    def test_long_table_duplicate_group_error_is_actionable(self):
        duplicated = [{'agent_id': 'A1', 'n0': 3, 'd0': 30, 'n1': 4, 'd1': 40},
                      {'agent_id': 'A1', 'n0': 5, 'd0': 50, 'n1': 6, 'd1': 60}]
        with self.assertRaisesRegex(ValueError, '宽表.*CASE WHEN'):
            decompose_ratio(duplicated, 'agent_id', 'n0', 'd0', 'n1', 'd1')
        with self.assertRaisesRegex(ValueError, '宽表'):
            compare_periods([{'g': 'A', 'a': 1, 'b': 2}] * 2, 'g', 'a', 'b')

    def test_a02_same_column_mapping_rejected(self):
        # A02实际错误：两期分子分母都指向同一列；应先于分组检查给出映射指引。
        with self.assertRaisesRegex(ValueError, '两期分子分母映射到相同列'):
            decompose_ratio(LONG_ROWS, 'agent_id', 'lose_count', 'sample_count', 'lose_count', 'sample_count')

    def test_missing_columns_list_available(self):
        with self.assertRaisesRegex(ValueError, '输入缺少列：n1,d1.*实际可用列'):
            decompose_ratio([{'g': 'A', 'n0': 1, 'd0': 10}], 'g', 'n0', 'd0', 'n1', 'd1')
        with self.assertRaisesRegex(ValueError, '输入缺少列：current'):
            compare_periods([{'g': 'A', 'a': 1}], 'g', 'a', 'current')

    def test_wide_table_still_decomposes(self):
        result = decompose_ratio(WIDE_ROWS, 'agent_id', 'n0', 'd0', 'n1', 'd1')
        self.assertAlmostEqual(result['summary']['change'],
                               sum(r['contribution'] for r in result['rows']))

    def test_schema_describes_wide_table(self):
        self.assertIn('宽表', RatioArgs.model_json_schema()['properties']['group']['description'])
        self.assertIn('宽表', CompareArgs.model_json_schema()['properties']['group']['description'])

    def test_output_contracts_match_actual_tools(self):
        outputs={
            'compare_periods':compare_periods([{'g':'A','a':1,'b':2}],'g','a','b'),
            'decompose_ratio':decompose_ratio(WIDE_ROWS,'agent_id','n0','d0','n1','d1')}
        for tool,result in outputs.items():
            self.assertEqual(Registry.output_contracts[tool]['columns'],result['columns'])
            self.assertEqual(set(Registry.output_contracts[tool]['summary']),set(result['summary']))


class DuplicateRequestTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.rt = InvestigationRuntime(ROOT, QueryService(ROOT, DemoKnowledge(), DemoGenerator()),
            DemoClient(), Path(temp.name), mode='offline_scripted')
        self.addCleanup(self.rt.close)
        self.completed = self.rt.start('比较', session='dup')
        self.query_id = next(e for e, m in self.completed['evidence'].items() if m['tool'] == 'query_data')

    def failed_then_duplicate_run(self):
        run = deepcopy(self.completed)
        run['subtask'] = {'kind': 'subtask', 'objective': '比率分解', 'expected_output': {}}
        run['pending'] = {'name': 'decompose_ratio', 'arguments': {
            'evidence_id': self.query_id, 'group': 'channel_id',
            'numerator0': 'baseline', 'denominator0': 'current',
            'numerator1': 'baseline', 'denominator1': 'current', 'metric_id': 'net_gmv'}}
        with patch.object(self.rt.registry, 'execute', side_effect=ValueError('两期分子分母映射到相同列，请透视')):
            first = self.rt._tool({'run': run})
        self.assertEqual(first['route'], 'executor')
        again = deepcopy(first['run'])
        again['step'] += 1
        return self.rt._tool({'run': again})

    def test_failed_duplicate_gets_previous_error_and_change_instruction(self):
        result = self.failed_then_duplicate_run()
        self.assertEqual(result['route'], 'executor')
        self.assertIn('原样重发无效', result['run']['feedback'])
        self.assertIn('两期分子分母映射到相同列', result['run']['feedback'])

    def test_successful_duplicate_asks_reuse(self):
        run = deepcopy(self.completed)
        action_id = run['seen'][next(iter(run['seen']))]
        request = self.rt.store.action(action_id)['request']['proposal']['request']
        run['pending'] = {'name': request['tool_name'], 'arguments': deepcopy(request['arguments'])}
        run['step'] += 1
        with patch.object(self.rt.registry, 'execute', side_effect=AssertionError('成功请求不应再次执行')):
            result = self.rt._tool({'run': run})
        self.assertEqual(result['route'], 'analyst')
        self.assertIn('已成功执行', result['run']['feedback'])


if __name__ == '__main__':
    unittest.main()
