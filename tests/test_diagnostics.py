"""离线验证诊断日志的关联、隔离、脱敏和工作流集成。"""
import json
import logging
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from stayinsight.diagnostics import DiagnosticLog, diagnostic_scope, emit
from stayinsight.text2sql.query_service import QueryService
from stayinsight.workflow.demo import DemoClient, DemoKnowledge, DemoGenerator
from stayinsight.workflow.runtime import InvestigationRuntime
from stayinsight.workflow.agents.model_client import ModelClient
from stayinsight.text2sql.query_runner import QueryRunner
from stayinsight.commands.query import OfflineKnowledge, OfflineGenerator

ROOT = Path(__file__).resolve().parents[1]


class DiagnosticsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def rows(self):
        return [json.loads(line) for line in (self.folder/'diagnostics.jsonl').read_text(encoding='utf-8').splitlines()]

    def runtime(self):
        runtime = InvestigationRuntime(ROOT, QueryService(ROOT, DemoKnowledge(), DemoGenerator()),
                                       DemoClient(), self.folder, mode='offline_scripted')
        self.addCleanup(runtime.close)
        return runtime

    def test_context_reset_no_duplicate_handlers_and_no_exception_text(self):
        for number in range(2):
            log = DiagnosticLog(self.folder/'diagnostics.jsonl')
            try:
                with log.bind(run_id=str(number), session_id='session'):
                    with diagnostic_scope(node='tool'):
                        try:
                            raise ValueError('SECRET_SENTINEL')
                        except ValueError as exc:
                            emit(logging.WARNING, 'failed', exc=exc, prompt='SECRET_SENTINEL')
                    emit(logging.INFO, 'finished')
                emit(logging.INFO, 'outside_context')
            finally:
                log.close()
        rows = self.rows()
        self.assertEqual(len(rows), 4)
        self.assertEqual([r['run_id'] for r in rows], ['0', '0', '1', '1'])
        self.assertEqual(rows[0]['node'], 'tool')
        self.assertNotIn('node', rows[1])
        self.assertEqual(rows[0]['error_type'], 'ValueError')
        self.assertTrue(rows[0]['stack'])
        self.assertNotIn('SECRET_SENTINEL', json.dumps(rows))

    def test_success_has_linked_query_review_and_node_events(self):
        run = self.runtime().start('比较 SECRET_SENTINEL', session='logging')
        self.assertEqual(run['status'], 'completed')
        rows = self.rows()
        self.assertTrue(all(r['run_id'] == run['run_id'] and r['session_id'] == 'logging' for r in rows))
        events = {r['event'] for r in rows}
        self.assertTrue({'query_finished', 'node_finished', 'subtask_review_result', 'final_review_result'} <= events)
        self.assertEqual(rows[-1]['status'], 'completed')
        self.assertNotIn('SECRET_SENTINEL', json.dumps(rows))

    def test_retry_and_failure_are_visible_without_error_body(self):
        runtime = self.runtime()
        with patch.object(runtime.analyst, 'decide', side_effect=ValueError('SECRET_SENTINEL')):
            run = runtime.start('比较', session='failure')
        self.assertNotEqual(run['status'], 'completed')
        rows = self.rows()
        self.assertTrue(any(r['event'] == 'action_retry' and r['level'] == 'WARNING' for r in rows))
        self.assertTrue(any(r['event'] == 'run_stopped' and r['level'] == 'ERROR' for r in rows))
        self.assertNotIn('SECRET_SENTINEL', json.dumps(rows))

    def test_pause_resume_keeps_run_and_changes_invocation(self):
        runtime = self.runtime()
        first = runtime.start('澄清演示', session='pause')
        self.assertEqual(first['status'], 'awaiting_user')
        second = runtime.resume('9月和10月', session='pause')
        self.assertEqual(second['status'], 'completed')
        rows = self.rows()
        self.assertEqual({r['run_id'] for r in rows}, {first['run_id']})
        self.assertEqual(len({r['invocation_id'] for r in rows}), 2)
        self.assertTrue(any(r['event'] == 'node_waiting_user' for r in rows))
        self.assertFalse(any(r['level'] == 'ERROR' for r in rows))

    def test_model_failure_logs_role_without_api_exception_body(self):
        client = ModelClient.__new__(ModelClient)
        client.root = ROOT
        client.model = 'mock'
        client.client = Mock()
        client.client.chat.completions.create.side_effect = RuntimeError('SECRET_SENTINEL')
        log = DiagnosticLog(self.folder/'diagnostics.jsonl')
        try:
            with log.bind(run_id='model', session_id='session'):
                with self.assertRaises(RuntimeError):
                    client.invoke('analyst', {}, {}, Mock())
        finally:
            log.close()
        rows = self.rows()
        self.assertEqual([r['event'] for r in rows], ['model_started', 'model_request_failed', 'model_finished'])
        self.assertTrue(all(r['role'] == 'analyst' for r in rows))
        self.assertEqual(rows[-1]['status'], 'failed')
        self.assertNotIn('SECRET_SENTINEL', json.dumps(rows))

    def test_standalone_query_has_own_scope(self):
        runner = QueryRunner(ROOT, OfflineKnowledge(ROOT), OfflineGenerator(), self.folder)
        result = runner.query('离线固定查询', mode='offline_scripted')
        self.assertEqual(result['status'], 'completed')
        rows = self.rows()
        self.assertEqual({r['run_id'] for r in rows}, {Path(result['run_dir']).name})
        self.assertTrue(all(r['node'] == 'query' for r in rows))
        self.assertEqual(rows[-1]['event'], 'query_finished')


if __name__ == '__main__':
    unittest.main()
