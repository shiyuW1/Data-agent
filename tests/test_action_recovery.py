"""模拟进程中断；不访问真实模型，也不修改业务库。"""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from stayinsight.text2sql.query_service import QueryService
from stayinsight.workflow.demo import DemoClient, DemoKnowledge, DemoGenerator
from stayinsight.workflow.runtime import InvestigationRuntime
from stayinsight.workflow.persistence.storage import digest

ROOT = Path(__file__).resolve().parents[1]


class Crash(BaseException):
    pass


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.runtime = InvestigationRuntime(ROOT, QueryService(ROOT, DemoKnowledge(), DemoGenerator()),
            DemoClient(), Path(temp.name), mode='offline_scripted')
        self.addCleanup(self.runtime.close)
        captured = []
        execute = self.runtime.registry.execute

        def capture(name, args, run, action_id, budget):
            if not captured:
                captured.append(deepcopy(run))
            return execute(name, args, run, action_id, budget)

        with patch.object(self.runtime.registry, 'execute', side_effect=capture):
            self.runtime.start('比较', session='recovery')
        run = captured[0]
        run['step'] = 100
        run['seen'] = {}
        self.state = {'run': run, 'route': 'tool'}
        self.key = 'A_' + digest([run['run_id'], run['step'], run['pending']])[:16]
        self.runtime.config.max_model_calls = 100
        self.runtime.config.max_tool_calls = 100
        self.runtime.config.max_elapsed_seconds = 10000

    def replay_after_saved_stage(self, stage):
        runtime = self.runtime
        save = runtime.store.save_action

        def crash_after_save(key, value):
            save(key, value)
            if value['stage'] == stage:
                raise Crash()

        with patch.object(runtime.store, 'save_action', side_effect=crash_after_save):
            with self.assertRaises(Crash):
                runtime._tool(self.state)
        before = runtime.budget(self.state['run']).read()
        with patch.object(runtime.registry, 'execute', side_effect=AssertionError('重复取数')):
            result = runtime._tool(self.state)
        after = runtime.budget(self.state['run']).read()
        self.assertEqual(before['tool_calls'], after['tool_calls'])
        # 双Agent取数只做程序检查，方法审查已移到子任务收尾，重放不再产生模型调用。
        self.assertEqual(after['model_calls'] - before['model_calls'], 0)
        self.assertEqual(len(result['run']['evidence']), 1)
        self.assertEqual(runtime._tool(self.state), result)
        self.assertEqual(runtime.budget(self.state['run']).read(), after)

    def test_saved_result_reused(self):
        self.replay_after_saved_stage('result_saved')

    def test_new_runtime_resumes_langgraph_checkpoint(self):
        runtime = self.runtime
        save = runtime.store.save_action

        def crash_after_query(key, value):
            save(key, value)
            if value['stage'] == 'result_saved':
                raise Crash()

        with patch.object(runtime.store, 'save_action', side_effect=crash_after_query):
            with self.assertRaises(Crash):
                runtime.start('比较', session='restart')
        fresh = InvestigationRuntime(ROOT, QueryService(ROOT, DemoKnowledge(), DemoGenerator()),
            DemoClient(), runtime.store.root, mode='offline_scripted')
        self.addCleanup(fresh.close)
        execute = fresh.registry.execute

        def reject_duplicate_query(name, *args):
            self.assertNotEqual(name, 'query_data')
            return execute(name, *args)

        with patch.object(fresh.registry, 'execute', side_effect=reject_duplicate_query):
            result = fresh.graph.invoke(None, fresh.config_for('restart', 'local'))
        self.assertEqual(result['run']['status'], 'completed')
        self.assertEqual(result['run']['usage']['tool_calls'], 3)

    def test_unknown_result_stops_without_retry(self):
        runtime = self.runtime
        with patch.object(runtime.registry, 'execute', side_effect=Crash()):
            with self.assertRaises(Crash):
                runtime._tool(self.state)
        before = runtime.budget(self.state['run']).read()
        with patch.object(runtime.registry, 'execute', side_effect=AssertionError('不应自动重试')):
            result = runtime._tool(self.state)
        self.assertEqual(result['route'], 'report')
        self.assertIn('结果未确认', result['run']['unresolved'][-1])
        self.assertEqual(runtime.budget(self.state['run']).read(), before)

    def capture_finish_state(self, crash_stage):
        """跑到首个子任务收尾，捕获finish_subtask时的run，并让方法审查在指定阶段中断。"""
        runtime = self.runtime
        captured = {}
        finish = runtime._finish_subtask

        def capture(run, budget):
            if 'state' not in captured:
                captured['state'] = {'run': deepcopy(run), 'route': 'subtask_review'}
            return finish(run, budget)

        save = runtime.store.save_action

        def crash_at(key, value):
            save(key, value)
            if value['stage'] == crash_stage:
                raise Crash()

        with patch.object(runtime, '_finish_subtask', side_effect=capture):
            with patch.object(runtime.store, 'save_action', side_effect=crash_at):
                with self.assertRaises(Crash):
                    runtime.start('比较', session='finishcap')
        return captured['state']

    def allow_executor_block_reviewer(self, runtime):
        invoke = runtime.client.invoke

        def guard(role, payload, schema, budget, tools=None):
            if role == 'reviewer':
                raise AssertionError('不应重复审查')
            return invoke(role, payload, schema, budget, tools)

        return guard

    def test_subtask_review_saved_reused(self):
        runtime = self.runtime
        state = self.capture_finish_state('review_saved')
        before = runtime.budget(state['run']).read()
        with patch.object(runtime.client, 'invoke', side_effect=self.allow_executor_block_reviewer(runtime)):
            result = runtime._subtask_review(state)
        after = runtime.budget(state['run']).read()
        self.assertEqual(result['route'], 'analyst')
        self.assertIsNone(result['run']['subtask'])
        # 审查复用账本缓存，仅执行者重新决策一次。
        self.assertEqual(after['model_calls'] - before['model_calls'], 0)
        self.assertEqual(runtime._subtask_review(state), result)

    def test_subtask_review_interrupted_stops(self):
        runtime = self.runtime
        state = self.capture_finish_state('review_started')
        with patch.object(runtime.client, 'invoke', side_effect=self.allow_executor_block_reviewer(runtime)):
            result = runtime._subtask_review(state)
        self.assertEqual(result['route'], 'report')
        self.assertIn('结果未确认', result['run']['unresolved'][-1])

    def test_evidence_saved_before_receipt_and_conflict_protection(self):
        runtime = self.runtime
        register = runtime.evidence.register
        records = []

        def crash_after_evidence(*args):
            records.append(register(*args))
            raise Crash()

        with patch.object(runtime.evidence, 'register', side_effect=crash_after_evidence):
            with self.assertRaises(Crash):
                runtime._tool(self.state)
        with patch.object(runtime.registry, 'execute', side_effect=AssertionError('重复执行')):
            result = runtime._tool(self.state)
        meta = records[0]
        self.assertEqual(result['run']['evidence'][meta['id']], meta)
        record = runtime.evidence.read(result['run'], meta['id'], allow_pending=True)
        changed = deepcopy(record['payload'])
        changed['summary'] = {'unexpected': True}
        with self.assertRaisesRegex(ValueError, '拒绝覆盖'):
            register(self.state['run'], self.key, changed, record['validation'])
        runtime._tool(self.state)
        events = runtime.store.conn.execute("SELECT payload FROM events WHERE kind='evidence_registered'").fetchall()
        self.assertEqual(sum(meta['id'] in row[0] for row in events), 1)

    def test_receipt_and_event_transaction_rolls_back(self):
        runtime = self.runtime
        runtime.store.conn.execute("""CREATE TRIGGER reject_completion BEFORE INSERT ON events
            WHEN NEW.kind='evidence_registered' BEGIN SELECT RAISE(ABORT, 'test crash'); END""")
        with self.assertRaises(Exception):
            runtime._tool(self.state)
        self.assertIsNone(runtime.store.receipt(self.key))
        runtime.store.conn.execute('DROP TRIGGER reject_completion')
        with patch.object(runtime.registry, 'execute', side_effect=AssertionError('重复执行')):
            result = runtime._tool(self.state)
        self.assertEqual(len(result['run']['evidence']), 1)


if __name__ == '__main__':
    unittest.main()
