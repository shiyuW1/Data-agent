"""图表交付链路：统一Schema、真实渲染参数、产物反馈与程序化交付检查；全部离线。"""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from pydantic import ValidationError

from stayinsight.text2sql.query_service import QueryService
from stayinsight.workflow.contracts import ChartSpec, ExpectedOutput
from stayinsight.workflow.demo import DemoClient, DemoKnowledge, DemoGenerator
from stayinsight.workflow.runtime import InvestigationRuntime
from stayinsight.workflow.tools.charts import render_chart
from stayinsight.workflow.tools.registry import ChartArgs

ROOT = Path(__file__).resolve().parents[1]


class FakeStore:
    def __init__(self, root): self.root = Path(root)
    def artifact(self, relative): return self.root / relative


class ChartCapabilityTests(unittest.TestCase):
    """Schema是能力唯一来源：每个声明的参数都必须真实渲染出来。"""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = FakeStore(temp.name)
        self.source = {
            'columns': ['channel_id', 'net_gmv'],
            'rows': [{'channel_id': 'CH01', 'net_gmv': 1234.5},
                     {'channel_id': 'CH02', 'net_gmv': 98765.43},
                     {'channel_id': 'CH03', 'net_gmv': 500.0}],
            'units': {'net_gmv': 'CNY'}, 'summary': {},
        }

    def render(self, **extra):
        args = ChartArgs(evidence_id='E1', chart_type='bar', x='channel_id', y='net_gmv',
                         title='各渠道净GMV', **extra)
        payload = render_chart(self.source, args, self.store, 'run_delivery', 'act_delivery')
        html = (self.store.root / payload['chart']).read_text(encoding='utf-8')
        return payload, html

    def test_tool_schema_shares_spec_fields(self):
        self.assertTrue(set(ChartSpec.model_fields) <= set(ChartArgs.model_fields))
        for name in ChartSpec.model_fields:
            self.assertEqual(ChartSpec.model_fields[name].description,
                             ChartArgs.model_fields[name].description)
        requirement = ExpectedOutput.model_validate({'chart': {
            'chart_type': 'bar', 'x': 'channel_id', 'y': 'net_gmv', 'show_values': True}})
        self.assertIsInstance(requirement.chart, ChartSpec)
        self.assertIsNone(ExpectedOutput.model_validate({}).chart)

    def test_label_mapping_and_axis_labels_rendered(self):
        _, html = self.render(label_mapping={'CH01': '渠道A', 'CH02': '渠道B'},
                              x_label='渠道', y_label='净GMV（元）')
        self.assertIn('渠道A', html)
        self.assertIn('渠道B', html)
        self.assertIn('CH03', html)  # 未覆盖的值保留原文
        self.assertIn('渠道', html)
        self.assertIn('净GMV（元）', html)

    def test_show_values_with_format_rendered(self):
        _, html = self.render(show_values=True, value_format=',.2f')
        self.assertIn('98,765.43', html)
        self.assertIn('1,234.50', html)

    def test_sort_by_descending_reorders_rows(self):
        payload, _ = self.render(sort_by='net_gmv', sort_descending=True)
        self.assertEqual([r['channel_id'] for r in payload['rows']], ['CH02', 'CH01', 'CH03'])
        self.assertEqual(payload['chart_spec']['sort_by'], 'net_gmv')
        ascending, _ = self.render(sort_by='net_gmv', sort_descending=False)
        self.assertEqual([r['channel_id'] for r in ascending['rows']], ['CH03', 'CH01', 'CH02'])

    def test_line_chart_show_values(self):
        args = ChartArgs(evidence_id='E1', chart_type='line', x='channel_id', y='net_gmv',
                         title='趋势', show_values=True)
        payload = render_chart(self.source, args, self.store, 'run_delivery', 'act_line')
        html = (self.store.root / payload['chart']).read_text(encoding='utf-8')
        self.assertIn('lines+markers+text', html)
        self.assertIn('1234.5', html)

    def test_invalid_format_and_sort_column_rejected(self):
        with self.assertRaises(ValidationError):
            ChartSpec(chart_type='bar', x='a', y='b', value_format='not-a-format')
        with self.assertRaisesRegex(ValueError, '排序字段不存在'):
            self.render(sort_by='missing_column')

    def test_defaults_keep_existing_behavior(self):
        payload, html = self.render()
        self.assertEqual(payload['rows'], self.source['rows'])
        self.assertIn('CH01', html)
        self.assertFalse(payload['chart_spec']['show_values'])


class ChartDeliveryRuntimeTests(unittest.TestCase):
    """子任务收尾对照交付约定；产物反馈与重复绘图拦截指引复用证据。"""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.rt = InvestigationRuntime(ROOT, QueryService(ROOT, DemoKnowledge(), DemoGenerator()),
            DemoClient(), Path(temp.name), mode='offline_scripted')
        self.addCleanup(self.rt.close)
        self.completed = self.rt.start('比较', session='chart_delivery')
        self.compare_id = next(e for e, m in self.completed['evidence'].items()
                               if m['tool'] == 'compare_periods')
        self.query_id = next(e for e, m in self.completed['evidence'].items()
                             if m['tool'] == 'query_data')
        self.requirement = {'chart_type': 'bar', 'x': 'group', 'y': 'change', 'show_values': True}

    def chart_subtask(self, requirement=None, input_ids=None):
        run = deepcopy(self.completed)
        run['subtask'] = {'kind': 'subtask', 'objective': '交付变化柱状图',
                          'expected_output': {'required_fields': ['group', 'change'],
                                              'chart': requirement or deepcopy(self.requirement)}}
        run['subtask_id'] = 'ST_chart_delivery'
        run['subtask_results'] = []
        run['subtask_read_ids'] = []
        run['subtask_input_evidence_ids'] = input_ids if input_ids is not None else [self.compare_id]
        run.pop('subtask_submission', None)
        run['step'] += 10
        return run

    def render(self, run, **extra):
        run['pending'] = {'name': 'render_chart', 'arguments': {
            'evidence_id': self.compare_id, 'chart_type': 'bar', 'x': 'group',
            'y': 'change', 'title': '渠道净GMV变化', **extra}}
        run = self.rt._tool({'run': run})['run']
        self.assertEqual(run['subtask_results'][-1]['tool'], 'render_chart')
        return run, run['subtask_results'][-1]

    def test_satisfied_chart_finishes_without_model_review(self):
        run, meta = self.render(self.chart_subtask(), show_values=True)
        self.assertEqual(meta['execution_status'], 'succeeded')
        self.assertEqual(meta['method_status'], 'pending')
        self.assertTrue(meta['artifact']['exists'])
        self.assertEqual(meta['artifact']['type'], 'html')
        self.assertTrue(meta['applied_spec']['show_values'])
        run['subtask_submission'] = [meta['id']]
        with patch.object(self.rt.client, 'invoke', side_effect=AssertionError('纯绘图不应调用模型审查')):
            result = self.rt._subtask_review({'run': run})
        self.assertEqual(result['route'], 'analyst')
        self.assertEqual(result['run']['evidence'][meta['id']]['method_status'], 'accepted')
        self.assertEqual(result['run']['evidence'][meta['id']]['method_review_kind'], 'program_only')

    def test_data_table_cannot_replace_chart(self):
        run = self.chart_subtask()
        run['subtask_read_ids'] = [self.compare_id]
        run['subtask_submission'] = [self.compare_id]
        result = self.rt._subtask_review({'run': run})
        self.assertEqual(result['route'], 'executor')
        self.assertIn('数据表不能代替图表', result['run']['feedback'])

    def test_config_gap_returns_actionable_diff(self):
        run, meta = self.render(self.chart_subtask())  # 缺show_values
        run['subtask_submission'] = [meta['id']]
        result = self.rt._subtask_review({'run': run})
        self.assertEqual(result['route'], 'executor')
        self.assertIn('show_values', result['run']['feedback'])
        self.assertIn('无需重新查询', result['run']['feedback'])
        self.assertIn(meta['id'], result['run']['feedback'])

    def test_missing_chart_file_rejected(self):
        run, meta = self.render(self.chart_subtask(), show_values=True)
        self.rt.store.artifact(meta['artifact']['path']).unlink()
        run['subtask_submission'] = [meta['id']]
        result = self.rt._subtask_review({'run': run})
        self.assertEqual(result['route'], 'executor')
        self.assertIn('图表文件缺失或为空', result['run']['feedback'])

    def test_chart_must_use_declared_input_evidence(self):
        # 分析者指定compare证据，执行者却直接用上游query绘图；依赖链不含指定输入，应拒绝。
        run = self.chart_subtask(requirement={
            'chart_type': 'bar', 'x': 'channel_id', 'y': 'baseline', 'show_values': True})
        run['subtask']['expected_output']['required_fields'] = ['channel_id', 'baseline']
        run['pending'] = {'name': 'render_chart', 'arguments': {
            'evidence_id': self.query_id, 'chart_type': 'bar', 'x': 'channel_id',
            'y': 'baseline', 'title': '基期', 'show_values': True}}
        run = self.rt._tool({'run': run})['run']
        meta = run['subtask_results'][-1]
        run['subtask_submission'] = [meta['id']]
        result = self.rt._subtask_review({'run': run})
        self.assertEqual(result['route'], 'executor')
        self.assertIn('未使用分析者指定的输入证据', result['run']['feedback'])

    def test_undeclared_options_not_enforced(self):
        # 用户没要求的功能不成为必须条件；执行者额外开启show_values也应放行。
        run, meta = self.render(self.chart_subtask(requirement={
            'chart_type': 'bar', 'x': 'group', 'y': 'change'}), show_values=True)
        run['subtask_submission'] = [meta['id']]
        with patch.object(self.rt.client, 'invoke', side_effect=AssertionError('纯绘图不应调用模型审查')):
            result = self.rt._subtask_review({'run': run})
        self.assertEqual(result['route'], 'analyst')

    def test_duplicate_chart_feedback_names_existing_evidence(self):
        run, meta = self.render(self.chart_subtask(), show_values=True)
        run['step'] += 1
        run['pending'] = {'name': 'render_chart', 'arguments': deepcopy(run['pending']['arguments'])}
        with patch.object(self.rt.registry, 'execute', side_effect=AssertionError('相同绘图不应再次执行')):
            result = self.rt._tool({'run': run})
        self.assertEqual(result['route'], 'executor')
        self.assertIn('相同配置已生成图表', result['run']['feedback'])
        self.assertIn(meta['id'], result['run']['feedback'])
        self.assertIn('finish_subtask', result['run']['feedback'])

    def test_finish_accepts_declared_input_without_read(self):
        # 复现958660f1运行：未先read_evidence直接绘图，图表+指定输入证据一并提交应放行。
        run, meta = self.render(self.chart_subtask(), show_values=True)
        call = {'name': 'finish_subtask', 'arguments': {
            'evidence_ids': [meta['id'], self.compare_id]}}
        with patch.object(self.rt.client, 'invoke', return_value=call):
            self.assertEqual(self.rt.executor.next_action(run, self.rt.budget(run)), call)
        run['subtask_submission'] = call['arguments']['evidence_ids']
        with patch.object(self.rt.client, 'invoke', side_effect=AssertionError('纯绘图不应调用模型审查')):
            result = self.rt._subtask_review({'run': run})
        self.assertEqual(result['route'], 'analyst')
        self.assertEqual(result['run']['evidence'][meta['id']]['method_status'], 'accepted')

    def test_finish_rejection_lists_submittable_ids(self):
        # 提交非指定输入的上游证据仍拒绝，但反馈必须指出非法ID与可提交清单。
        run, meta = self.render(self.chart_subtask(), show_values=True)
        call = {'name': 'finish_subtask', 'arguments': {
            'evidence_ids': [meta['id'], self.query_id]}}
        with patch.object(self.rt.client, 'invoke', return_value=call):
            with self.assertRaises(ValueError) as ctx:
                self.rt.executor.next_action(run, self.rt.budget(run))
        message = str(ctx.exception)
        self.assertIn(self.query_id, message)
        self.assertIn('当前可提交', message)
        self.assertIn(meta['id'], message)
        self.assertIn(self.compare_id, message)

    def test_submitted_records_rejection_and_duplicates(self):
        run, meta = self.render(self.chart_subtask(), show_values=True)
        run['subtask_submission'] = [self.query_id]
        with self.assertRaisesRegex(ValueError, '当前可提交'):
            self.rt._submitted_records(run)
        run['subtask_submission'] = [meta['id'], meta['id']]
        with self.assertRaisesRegex(ValueError, '重复'):
            self.rt._submitted_records(run)


if __name__ == '__main__':
    unittest.main()