"""工程收尾边界：不联网，真实SQLite/LangGraph配合模拟外部服务。"""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch

from evaluations import evaluate_live_followups
from stayinsight.workflow.budget import Budget, BudgetExceeded
from stayinsight.workflow.persistence.memory import ExperienceMemory
from stayinsight.workflow.agents.model_client import ModelClient
from stayinsight.workflow.runtime import InvestigationRuntime
from stayinsight.workflow.demo import DemoClient, DemoKnowledge, DemoGenerator
from stayinsight.text2sql.query_service import QueryService

ROOT = Path(__file__).resolve().parents[1]


class EngineeringTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def runtime(self):
        rt = InvestigationRuntime(ROOT, QueryService(ROOT, DemoKnowledge(), DemoGenerator()),
                                  DemoClient(), self.folder/'runtime', mode='offline_scripted')
        self.addCleanup(rt.close)
        return rt

    def test_evaluation_help_and_plan_never_initialize_services(self):
        with patch.object(evaluate_live_followups, 'SimpleKnowledgeBase') as kb, \
             patch.object(evaluate_live_followups, 'ModelClient') as model, \
             patch.object(evaluate_live_followups, 'load_dotenv') as env, \
             patch.object(Path, 'mkdir') as mkdir, redirect_stdout(StringIO()):
            evaluate_live_followups.main([])
            evaluate_live_followups.main(['--dry-run'])
            with self.assertRaises(SystemExit) as result:
                evaluate_live_followups.main(['--help'])
            self.assertEqual(result.exception.code, 0)
            for dependency in (kb, model, env, mkdir):
                dependency.assert_not_called()

    def test_budget_persists_and_rejects_without_increment(self):
        config = SimpleNamespace(max_model_calls=1, max_tool_calls=1, max_elapsed_seconds=3)
        path = self.folder/'budget.json'
        budget = Budget(path, config)
        budget.reserve(); budget.tool()
        recovered = Budget(path, config)
        with self.assertRaises(BudgetExceeded): recovered.reserve()
        with self.assertRaises(BudgetExceeded): recovered.tool()
        self.assertEqual(recovered.read()['model_calls'], 1)
        self.assertEqual(recovered.read()['tool_calls'], 1)
        recovered.elapsed(3)
        with self.assertRaises(BudgetExceeded): recovered.check()

    def test_model_budget_exhaustion_produces_failed_report(self):
        rt = self.runtime()
        rt.config.max_model_calls = 1
        run = rt.start('比较', session='budget')
        self.assertEqual(run['status'], 'failed')
        self.assertEqual(run['usage']['model_calls'], 1)
        self.assertEqual(run['evidence'], {})
        self.assertEqual(run['findings'], [])
        self.assertTrue(Path(run['report_path']).exists())
        self.assertTrue(any('预算' in item for item in run['unresolved']))

    def test_internal_node_errors_stop_without_model_repair_or_clarification(self):
        rt = self.runtime()
        for name, target, method in [
            ('conversation', rt.client, 'invoke'),
            ('analyst', rt.analyst, 'decide'),
            ('executor', rt.executor, 'next_action'),
            ('tool', rt.registry, 'execute'),
        ]:
            for error in (KeyError, TypeError):
                with self.subTest(node=name, error=error.__name__):
                    with patch.object(target, method, side_effect=error('internal bug')) as operation:
                        run = rt.start('比较', session=name+'-'+error.__name__)
                    operation.assert_called_once()
                    self.assertEqual(run['status'], 'failed')
                    self.assertEqual(run['errors'], 0)
                    self.assertEqual(run['failures'], [])
                    self.assertIn(error.__name__, run['unresolved'][-1])
                    self.assertTrue(Path(run['report_path']).exists())

    def test_unexpected_tool_failure_stops_without_retry(self):
        rt = self.runtime()
        with patch.object(rt.registry, 'execute', side_effect=OSError('disk failure')) as execute:
            run = rt.start('比较', session='tool-io-error')
        execute.assert_called_once()
        self.assertEqual(run['status'], 'failed')
        self.assertEqual(run['errors'], 0)
        self.assertIn('OSError', run['unresolved'][-1])

    def test_final_review_budget_exhaustion_keeps_evidence_not_claims(self):
        rt = self.runtime()
        review = rt._review
        def exhaust(state):
            rt.config.max_model_calls = rt.budget(state['run']).read()['model_calls']
            return review(state)
        with patch.object(rt, '_review', side_effect=exhaust):
            run = rt.start('比较', session='final-budget')
        self.assertEqual(run['status'], 'partial')
        self.assertTrue(run['evidence'])
        self.assertEqual(run['findings'], [])
        self.assertTrue(any('预算' in item for item in run['unresolved']))

    def test_sdk_timeout_counted_once_and_workflow_stops(self):
        import httpx
        from openai import APITimeoutError
        rt = self.runtime()
        client = ModelClient.__new__(ModelClient)
        client.root = ROOT; client.model = 'mock'; client.client = Mock()
        client.client.chat.completions.create.side_effect = APITimeoutError(
            request=httpx.Request('POST', 'https://example.invalid'))
        rt.client = client
        run = rt.start('比较', session='timeout')
        client.client.chat.completions.create.assert_called_once()
        self.assertEqual(run['status'], 'failed')
        self.assertEqual(run['usage']['model_calls'], 1)
        self.assertEqual(run['findings'], [])
        self.assertTrue(Path(run['report_path']).exists())

    def test_experience_approval_revoke_and_stale_vector_filter(self):
        kb = Mock()
        kb.settings = dict(embedding_model='mock', embedding_revision=None, embedding_max_length=32)
        kb._embedding.return_value.encode.return_value = [[0.0]]
        memory = ExperienceMemory(self.folder/'memory.sqlite', kb)
        self.addCleanup(memory.close)
        def candidate(ident, owner='local', version='v1', metric='net_gmv'):
            return memory.candidate({'status':'completed', 'mode':'live', 'owner':owner,
                'run_id':ident, 'metric_version':version, 'task':{'metric_ids':[metric]},
                'evidence':{'E1':{'tool':'query_data', 'method_status':'accepted'}}})
        first = candidate('first')
        self.assertEqual(memory.search('问题','local','v1',['net_gmv']), [])
        kb.client.search.assert_not_called()
        with self.assertRaises(PermissionError): memory.review(first,'other',True,'审核')
        with self.assertRaises(ValueError): memory.review(first,'local',True,' ')
        memory.review(first,'local',True,'已核对方法')
        kb.client.search.return_value = [[{'id':first,'distance':1.0}]]
        self.assertEqual(memory.search('问题','local','v1',['net_gmv'])[0]['id'], first)
        memory.review(first,'local',False,'撤回')
        self.assertEqual(memory.search('问题','local','v1',['net_gmv']), [])
        second = candidate('second')
        memory.review(second,'local',True,'审核通过')
        other = candidate('other','other')
        old = candidate('old',version='v0')
        metric = candidate('metric',metric='cancel_rate')
        for ident,owner in [(other,'other'),(old,'local'),(metric,'local')]:
            memory.review(ident,owner,True,'审核通过')
        kb.client.search.return_value = [[{'id':ident,'distance':1.0}
                                         for ident in [first,second,other,old,metric]]]
        results = memory.search('问题','local','v1',['net_gmv'])
        self.assertEqual([r['id'] for r in results], [second])
        self.assertEqual(kb.client.search.call_args.kwargs['filter'], 'id in ["'+second+'"]')


if __name__ == '__main__':
    unittest.main()
