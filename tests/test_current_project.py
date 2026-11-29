"""Current production boundaries; scripted models do not measure LLM accuracy."""
import json
import sqlite3
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from pydantic import ValidationError
from stayinsight.settings import load_settings
from stayinsight.text2sql.corpus import build_documents
from stayinsight.text2sql.sqlite_executor import SQLiteExecutor, SQLRejected
from stayinsight.text2sql.query_service import QueryService, QueryRequest
from stayinsight.commands.query import OfflineKnowledge, OfflineGenerator
from stayinsight.workflow.contracts import delegating_decision_adapter
from stayinsight.workflow.demo import DemoClient, DemoKnowledge, DemoGenerator
from stayinsight.workflow.runtime import InvestigationRuntime
from stayinsight.workflow.tools.statistics import decompose_ratio, compare_periods

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / 'data/stayinsight_business_v1.sqlite'


class QueryTests(unittest.TestCase):
    def test_unified_settings_and_knowledge(self):
        settings = load_settings(ROOT)
        self.assertGreater(settings.workflow.max_model_calls, 0)
        docs, version = build_documents(ROOT)
        self.assertEqual({d['type'] for d in docs}, {'ddl', 'description', 'qsql'})
        self.assertEqual(version, build_documents(ROOT)[1])
        self.assertFalse(any('synthetic_ground_truth' in d['source'] for d in docs))

    def test_readonly_sql_boundaries(self):
        executor = SQLiteExecutor(DB)
        self.addCleanup(executor.close)
        for sql in ['DELETE FROM fact_order', 'SELECT * FROM sqlite_master',
                    'SELECT 1; SELECT 2', "ATTACH DATABASE ':memory:' AS x"]:
            with self.subTest(sql=sql), self.assertRaises(SQLRejected):
                executor.execute(sql, {})

    def test_query_service_matches_independent_top_three(self):
        service = QueryService(ROOT, OfflineKnowledge(ROOT), OfflineGenerator())
        outcome = service.execute(QueryRequest(question='固定离线查询'))
        self.assertEqual(outcome.result['status'], 'completed')
        rows = outcome.result['query_result']['rows']
        conn = sqlite3.connect(DB.resolve().as_uri()+'?mode=ro', uri=True)
        try:
            raw = conn.execute("SELECT city,hotel_id,SUM(net_amount_cents)/100.0 FROM v_order_detail WHERE booking_date BETWEEN '2026-09-01' AND '2026-09-30' GROUP BY city,hotel_id").fetchall()
        finally:
            conn.close()
        expected = {}
        for city in {r[0] for r in raw}:
            expected[city] = [r[1] for r in sorted((r for r in raw if r[0]==city), key=lambda r:(-r[2],r[1]))[:3]]
        actual = {city:[r['hotel_id'] for r in rows if r['city']==city] for city in expected}
        self.assertEqual(actual, expected)


class StatisticsTests(unittest.TestCase):
    def test_ratio_contributions(self):
        result = decompose_ratio([
            {'g':'A','n0':5,'d0':50,'n1':2.4,'d1':20},
            {'g':'B','n0':10,'d0':50,'n1':17.6,'d1':80},
        ], 'g','n0','d0','n1','d1')
        self.assertAlmostEqual(result['summary']['change'], .05)
        self.assertAlmostEqual(result['summary']['within'], .02)
        self.assertAlmostEqual(result['summary']['mix'], .03)
        self.assertAlmostEqual(result['rows'][1]['contribution'], .076)

    def test_invalid_statistics_inputs(self):
        with self.assertRaises(ValueError):
            compare_periods([{'g':'A','a':1,'b':2}]*2,'g','a','b')
        with self.assertRaises(ValueError):
            decompose_ratio([{'g':'A','a':0,'b':0,'c':1,'d':2}],'g','a','b','c','d')


class ExplainClient(DemoClient):
    def invoke(self,role,payload,schema,budget,tools=None):
        if role=='conversation' and payload['message']=='解释刚才的结果':
            budget.reserve()
            task=payload['previous']['task']
            return {'relation':'explain','objective':'解释已有证据','metric_ids':task['metric_ids'],
                    'periods':task['periods'],'filters':task['filters'],'dimensions':task['dimensions']}
        return super().invoke(role,payload,schema,budget,tools)


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def runtime(self):
        runtime=InvestigationRuntime(ROOT,QueryService(ROOT,DemoKnowledge(),DemoGenerator()),
            ExplainClient(),Path(self.temp.name),mode='offline_scripted')
        self.addCleanup(runtime.close)
        return runtime

    def test_dual_protocol_rejects_direct_tool(self):
        with self.assertRaises(ValidationError):
            delegating_decision_adapter.validate_json(json.dumps({'kind':'request_action','action':{
                'purpose':'取数','request':{'kind':'tool','tool_name':'query_data','arguments':{}}}}))

    def test_real_graph_delegation_and_artifacts(self):
        runtime=self.runtime();run=runtime.start('比较并绘图',session='test')
        self.assertEqual(run['status'],'completed')
        self.assertEqual(run['usage']['tool_calls'],3)
        folder=Path(run['report_path']).parent
        events=json.loads((folder/'trace.json').read_text(encoding='utf-8'))
        actions=[e['payload'] for e in events if e['kind']=='analyst_decision' and e['payload']['kind']=='request_action']
        self.assertEqual(len(actions),2)
        self.assertTrue(all(a['action']['request']['kind']=='subtask' for a in actions))
        calls=[e['payload']['name'] for e in events if e['kind']=='executor_call']
        self.assertEqual(calls,['query_data','compare_periods','finish_subtask','render_chart','finish_subtask'])
        self.assertTrue(list(folder.glob('charts/*.html')))

    def test_explain_reuses_evidence_and_owner_isolation(self):
        runtime=self.runtime();first=runtime.start('比较',session='follow')
        second=runtime.start('解释刚才的结果',session='follow')
        self.assertEqual(second['status'],'completed')
        self.assertEqual(second['usage']['tool_calls'],0)
        self.assertEqual(set(first['evidence']),set(second['evidence']))
        with self.assertRaises(PermissionError):runtime.start('查看',session='follow',owner='other')

    def test_interrupt_resume(self):
        runtime=self.runtime();run=runtime.start('澄清演示',session='pause')
        self.assertEqual(run['status'],'awaiting_user')
        self.assertEqual(runtime.resume('9月和10月',session='pause')['status'],'completed')

    def test_evidence_missing_tampering_and_version(self):
        runtime=self.runtime();run=runtime.start('比较',session='evidence')
        eid=next(iter(run['evidence']))
        with self.assertRaises(ValueError):runtime.evidence.read(run,'missing')
        changed=deepcopy(run);changed['dataset_version']='changed'
        with self.assertRaises(ValueError):runtime.evidence.read(changed,eid)
        path=runtime.store.artifact(run['evidence'][eid]['path'])
        path.write_text('{}',encoding='utf-8')
        with self.assertRaises(ValueError):runtime.evidence.read(run,eid)


if __name__ == '__main__':
    unittest.main()
