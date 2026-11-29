"""子任务审查边界：依赖、参数、隔离、修复和检查点恢复；全部使用模拟模型。"""
from copy import deepcopy
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch

from stayinsight.text2sql.query_service import QueryService
from stayinsight.workflow.demo import DemoClient, DemoKnowledge, DemoGenerator
from stayinsight.workflow.runtime import InvestigationRuntime
from stayinsight.workflow.context.context_builder import build_context
from stayinsight.workflow.validation import validate_findings

ROOT = Path(__file__).resolve().parents[1]


class Crash(BaseException):
    pass


class SubtaskTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.rt = InvestigationRuntime(ROOT, QueryService(ROOT, DemoKnowledge(), DemoGenerator()),
            DemoClient(), Path(temp.name), mode='offline_scripted')
        self.addCleanup(self.rt.close)
        captured = []
        finish = self.rt._finish_subtask

        def capture(run, budget):
            if not captured:
                captured.append(deepcopy(run))
            return finish(run, budget)

        with patch.object(self.rt, '_finish_subtask', side_effect=capture):
            self.completed = self.rt.start('比较', session='boundaries')
        self.run = captured[0]
        self.run['subtask_id'] += '_probe'
        for meta in self.run['evidence'].values():
            meta['method_subtask_id'] = self.run['subtask_id']
        self.rt.config.max_model_calls = 100
        self.rt.config.max_tool_calls = 100
        self.rt.config.max_elapsed_seconds = 10000
        self.query_id = next(e for e, m in self.run['evidence'].items() if m['tool'] == 'query_data')
        self.compare_id = next(e for e, m in self.run['evidence'].items() if m['tool'] == 'compare_periods')
        self.run['subtask_submission'] = [self.compare_id]

    def test_pending_hidden_but_current_executor_can_read(self):
        rt, run = self.rt, self.run
        with self.assertRaisesRegex(ValueError, '方法审查'):
            rt.evidence.read(run, self.query_id)
        self.assertTrue(rt.evidence.read(run, self.query_id, allow_pending=True)['payload']['rows'])
        context = build_context(run, rt.evidence, rt.catalog, 24000)
        self.assertEqual(context['evidence'], [])
        self.assertEqual(context['available_evidence_ids'], [])
        findings = [{'claim_type': 'observation', 'evidence_ids': [self.query_id]}]
        with self.assertRaises(ValueError):
            validate_findings(findings, run, rt.evidence)
        other = deepcopy(run)
        other['subtask_id'] += '_other'
        with self.assertRaises(ValueError):
            rt.evidence.read(other, self.query_id, allow_pending=True)

    def test_read_only_subtask_delivers_requested_page_to_analyst(self):
        run = deepcopy(self.completed)
        run['subtask'] = {'objective':'读取下一页', 'expected_output':{}}
        run['subtask_id'] = 'read_page'
        run['subtask_results'] = []
        run['subtask_read_ids'] = [self.query_id]
        run['subtask_submission'] = [self.query_id]
        page = self.rt.registry.execute('read_evidence', {
            'evidence_id':self.query_id, 'offset':2, 'limit':2}, run, 'read_page', self.rt.budget(run))
        run['last_tool_result'] = page
        with patch.object(self.rt.client, 'invoke', side_effect=AssertionError('读取不应重复审查')):
            result = self.rt._subtask_review({'run':run})
        self.assertEqual(result['route'], 'analyst')
        context = build_context(result['run'], self.rt.evidence, self.rt.catalog, 24000)
        self.assertEqual(context['last_tool_result'], page)
        self.assertEqual(context['last_tool_result']['offset'], 2)
        self.assertNotIn(self.query_id, context['omitted_evidence_ids'])

    def test_actual_arguments_and_ancestors_without_rows(self):
        reviews = [u for u in self.completed['usage']['usage'] if u['role'] == 'reviewer']
        self.assertEqual(len(reviews), 2)  # 查询+比较共一次方法审查，最终结论一次。
        self.assertEqual(self.completed['evidence'][self.query_id]['hash'], self.run['evidence'][self.query_id]['hash'])
        candidate = self.rt._subtask_method_candidate(self.run)
        steps = candidate['steps']
        self.assertEqual([s['evidence_id'] for s in steps], [self.query_id, self.compare_id])
        self.assertEqual(steps[-1]['tool_call']['arguments']['baseline'], 'baseline')
        self.assertEqual(steps[-1]['tool_call']['arguments']['current'], 'current')
        self.assertEqual(steps[-1]['tool_call']['arguments']['evidence_id'], self.query_id)
        self.assertIn('sql', steps[0]['result_metadata'])
        for step in steps:
            self.assertFalse({'rows', 'summary', 'audit'} & set(step['result_metadata']))
        record = self.rt.evidence.read(self.run, self.compare_id, allow_pending=True)
        action = self.rt.store.action(record['action_id'])
        action['request']['proposal']['request']['arguments']['baseline'] = 'current'
        self.rt.store.save_action(record['action_id'], action)
        changed = self.rt._subtask_method_candidate(self.run)
        self.assertEqual(changed['steps'][-1]['tool_call']['arguments']['baseline'], 'current')

    def test_reject_then_submit_repaired_branch(self):
        rt = self.rt
        with patch('stayinsight.workflow.runtime.semantic_review', return_value={
                'verdict':'revise', 'issues':['修正当前查询分支'], 'limitations':[]}):
            rejected = rt._subtask_review({'run': self.run})
        self.assertEqual(rejected['route'], 'executor')
        run = rejected['run']
        self.assertEqual(run['evidence'][self.query_id]['method_status'], 'rejected')
        old = rt.evidence.read(run, self.query_id, allow_pending=True)
        request = rt.store.action(old['action_id'])['request']['proposal']['request']
        run['step'] += 10
        run['pending'] = {'name':request['tool_name'], 'arguments':deepcopy(request['arguments'])}
        run['pending']['arguments']['question'] += ' 请按反馈重新生成。'
        run = rt._tool({'run':run})['run']
        new_query = run['subtask_results'][-1]['id']
        run['step'] += 1
        run['pending'] = {'name':'compare_periods', 'arguments':{
            'evidence_id':new_query, 'group':'channel_id', 'baseline':'baseline',
            'current':'current', 'metric_id':'net_gmv'}}
        run = rt._tool({'run':run})['run']
        new_compare = run['subtask_results'][-1]['id']
        run['subtask_submission'] = [new_compare]
        with patch('stayinsight.workflow.runtime.semantic_review', return_value={
                'verdict':'accept', 'issues':[], 'limitations':[]}) as reviewer:
            result = rt._subtask_review({'run':run})
        candidate = reviewer.call_args.args[3]
        self.assertEqual({s['evidence_id'] for s in candidate['steps']}, {new_query, new_compare})
        self.assertEqual(result['route'], 'analyst')
        self.assertEqual(set(rt.evidence.accepted(result['run'])), {new_query, new_compare})
        self.assertEqual(result['run']['evidence'][self.query_id]['method_status'], 'superseded')
        self.assertEqual(result['run']['evidence'][self.compare_id]['method_status'], 'superseded')

    def test_exhausted_or_rejected_evidence_not_in_report_session(self):
        run = deepcopy(self.run)
        with patch('stayinsight.workflow.runtime.semantic_review', return_value={
                'verdict':'revise', 'issues':['口径错误'], 'limitations':[]}):
            for _ in range(self.rt.config.max_action_repairs + 1):
                result = self.rt._subtask_review({'run':run})
                run = result['run']
        self.assertEqual(result['route'], 'report')
        reported = self.rt._report(result)['run']
        self.assertEqual(reported['evidence'], {})
        self.assertEqual(set(reported['withheld_evidence']), {self.query_id, self.compare_id})
        session = self.rt.store.session(run['session_id'], run['owner'])
        self.assertEqual(session['evidence'], {})
        text = Path(reported['report_path']).read_text(encoding='utf-8')
        self.assertNotIn(self.query_id, text)
        failed = self.rt._finish_error(deepcopy(self.run), '模型调用预算耗尽')
        self.assertEqual(failed['run']['status'], 'failed')
        self.assertEqual(self.rt._report(failed)['run']['evidence'], {})

    def test_chart_cannot_hide_unaccepted_query_ancestor(self):
        run = deepcopy(self.run)
        run['step'] += 10
        run['pending'] = {'name':'render_chart','arguments':{
            'evidence_id':self.compare_id,'chart_type':'bar','x':'group','y':'change','title':'变化'}}
        run = self.rt._tool({'run':run})['run']
        chart = run['subtask_results'][-1]['id']
        run['subtask_submission'] = [chart]
        with patch('stayinsight.workflow.runtime.semantic_review', return_value={
                'verdict':'accept','issues':[],'limitations':[]}) as reviewer:
            result = self.rt._subtask_review({'run':run})
        self.assertEqual(reviewer.call_count, 1)
        self.assertEqual(len(reviewer.call_args.args[3]['steps']), 3)
        self.assertEqual(len(self.rt.evidence.accepted(result['run'])), 3)

    def test_failed_submission_cannot_import_other_subtask(self):
        run = deepcopy(self.run)
        run['subtask_submission'] = [self.compare_id, self.compare_id]
        with self.assertRaises(ValueError):
            self.rt._submitted_records(run)
        run['subtask_submission'] = [self.compare_id]
        run['evidence'][self.query_id]['method_subtask_id'] = 'other'
        with self.assertRaises(ValueError):
            self.rt._submitted_records(run)

    def test_review_checkpoint_resumes_without_executor_decision(self):
        save = self.rt.store.save_action
        def crash(key, value):
            save(key, value)
            if value['stage'] == 'review_saved':
                raise Crash()
        with patch.object(self.rt.store, 'save_action', side_effect=crash):
            with self.assertRaises(Crash):
                self.rt.start('比较', session='review_restart')
        config = self.rt.config_for('review_restart', 'local')
        snapshot = self.rt.graph.get_state(config)
        self.assertEqual(snapshot.next, ('subtask_review',))
        fresh = InvestigationRuntime(ROOT, QueryService(ROOT, DemoKnowledge(), DemoGenerator()),
            DemoClient(), self.rt.store.root, mode='offline_scripted')
        self.addCleanup(fresh.close)
        before = fresh.budget(snapshot.values['run']).read()
        with patch.object(fresh.client, 'invoke', side_effect=AssertionError('恢复不应调用模型')):
            restored = fresh._subtask_review(snapshot.values)
        self.assertEqual(restored['route'], 'analyst')
        self.assertEqual(fresh.budget(restored['run']).read(), before)
        self.assertEqual(fresh._subtask_review(snapshot.values), restored)


if __name__ == '__main__':
    unittest.main()
