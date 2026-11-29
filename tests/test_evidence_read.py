import json
import tempfile
import unittest
from pathlib import Path
from copy import deepcopy
from stayinsight.workflow.demo import DemoClient, DemoKnowledge, DemoGenerator
from stayinsight.workflow.runtime import InvestigationRuntime
from stayinsight.text2sql.query_service import QueryService

ROOT = Path(__file__).resolve().parents[1]


class ReadClient(DemoClient):
    saw_rows = False

    def invoke(self, role, payload, schema, budget, tools=None):
        if role == 'reviewer' and payload['candidate'].get('tool') == 'read_evidence':
            raise AssertionError('Read must not incur semantic review')
        if role == 'executor' and len(payload['subtask_results']) == 1:
            meta = payload['subtask_results'][0]
            if meta['tool'] == 'query_data':
                result = payload.get('last_tool_result')
                if not result:
                    budget.reserve()
                    return {'name':'read_evidence','arguments':{'evidence_id':meta['id']}}
                assert result['evidence_id'] == meta['id']
                assert result['shown_rows'] == 4 and not result['is_preview']
                assert len(result['rows']) == 4
                self.saw_rows = True
        return super().invoke(role,payload,schema,budget,tools)


class ReadTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.client=ReadClient()
        self.runtime=InvestigationRuntime(ROOT,QueryService(ROOT,DemoKnowledge(),DemoGenerator()),
            self.client,Path(temp.name),mode='offline_scripted')
        self.addCleanup(self.runtime.close)

    def test_read_feedback_without_duplicate_evidence(self):
        run=self.runtime.start('比较',session='read')
        self.assertEqual(run['status'],'completed')
        self.assertTrue(self.client.saw_rows)
        self.assertEqual(len(run['evidence']),3)
        self.assertEqual(run['usage']['tool_calls'],4)
        events=json.loads((Path(run['report_path']).parent/'trace.json').read_text(encoding='utf-8'))
        self.assertEqual(sum(e['kind']=='evidence_read' for e in events),1)
        self.assertEqual(sum(e['kind']=='evidence_registered' for e in events),3)

    def test_paging_permissions_and_receipt_replay(self):
        run=self.runtime.start('比较',session='pages')
        eid=next(iter(run['evidence']))
        original=deepcopy(run['evidence'])
        run['step']+=1
        run['pending']={'name':'read_evidence','arguments':{'evidence_id':eid,'limit':2}}
        state={'run':run,'route':'tool'}
        result=self.runtime._tool(state)
        view=result['run']['last_tool_result']
        self.assertTrue(view['is_preview']);self.assertEqual(view['next_offset'],2)
        self.assertEqual(result['run']['evidence'],original)
        count=self.runtime.budget(run).read()['tool_calls']
        again=self.runtime._tool(state)
        self.assertEqual(again,result)
        self.assertEqual(self.runtime.budget(run).read()['tool_calls'],count)
        second=self.runtime.registry.execute('read_evidence',{'evidence_id':eid,'offset':2,'limit':2},run,'unused',self.runtime.budget(run))
        self.assertEqual(second['shown_rows'],2);self.assertIsNone(second['next_offset'])
        other=deepcopy(run);other['owner']='other'
        with self.assertRaises(PermissionError):
            self.runtime.registry.execute('read_evidence',{'evidence_id':eid},other,'unused',self.runtime.budget(run))

    def test_cross_subtask_read_then_chart(self):
        class ReadBeforeFinishAndChart(DemoClient):
            def invoke(self, role, payload, schema, budget, tools=None):
                if role == 'executor':
                    items = payload['subtask_results']
                    eid = None
                    if items and items[-1]['tool'] == 'compare_periods':
                        eid = items[-1]['id']
                    elif not items and '柱状图' in payload['subtask']['objective']:
                        eid = payload['input_evidence_ids'][0]
                    if eid and eid not in payload['subtask_read_ids']:
                        budget.reserve()
                        return {'name': 'read_evidence', 'arguments': {'evidence_id': eid}}
                    if eid:
                        assert payload['last_tool_result']['evidence_id'] == eid
                        assert payload['last_tool_result']['shown_rows'] == 4
                return super().invoke(role, payload, schema, budget, tools)

        client = ReadBeforeFinishAndChart()
        self.runtime.analyst.client = client
        self.runtime.executor.client = client
        run = self.runtime.start('比较后绘图', session='cross-subtask')
        self.assertEqual(run['status'], 'completed')
        self.assertEqual(run['failures'], [])
        self.assertEqual(run['usage']['tool_calls'], 5)
        events = json.loads((Path(run['report_path']).parent/'trace.json').read_text(encoding='utf-8'))
        reads = [e['payload']['evidence_id'] for e in events if e['kind'] == 'evidence_read']
        self.assertEqual(len(reads), 2)
        self.assertEqual(reads[0], reads[1])
        chart = next(m for m in run['evidence'].values() if m['tool'] == 'render_chart')
        payload = self.runtime.evidence.read(run, chart['id'])['payload']
        self.assertTrue(self.runtime.store.artifact(payload['chart']).is_file())

    def test_same_subtask_duplicate_read_still_blocked(self):
        run = self.runtime.start('比较', session='same-subtask')
        eid = next(iter(run['evidence']))
        run['subtask'] = {'kind': 'subtask', 'objective': '读取证据', 'expected_output': {}}
        run['subtask_id'] = 'ST_read_test'
        run['subtask_read_ids'] = []
        run['step'] += 1
        run['pending'] = {'name': 'read_evidence', 'arguments': {'evidence_id': eid}}
        state = {'run': run}
        first = self.runtime._tool(state)
        count = self.runtime.budget(run).read()['tool_calls']
        self.assertEqual(self.runtime._tool(state), first)
        self.assertEqual(self.runtime.budget(run).read()['tool_calls'], count)
        repeated = deepcopy(first['run'])
        repeated['step'] += 1
        result = self.runtime._tool({'run': repeated})
        self.assertIn('已成功执行', result['run']['feedback'])
        self.assertEqual(result['run']['errors'], first['run']['errors'] + 1)
        self.assertEqual(self.runtime.budget(run).read()['tool_calls'], count)

    def test_read_chart_reread_blocked_while_cached_visible(self):
        # 读取缓存使内容在绘图清场后仍可见；此时重读是可证明的冗余，规则A拦截并给出可提交清单。
        run = self.runtime.start('比较', session='read-chart-read')
        eid = next(e for e, m in run['evidence'].items() if m['tool'] == 'query_data')
        run['subtask'] = {'kind': 'subtask', 'objective': '绘图后核对数据', 'expected_output': {}}
        run['subtask_id'] = 'ST_chart_read'
        run['subtask_results'] = []
        run['subtask_read_ids'] = []
        run['subtask_reads'] = {}
        run['subtask_action_history'] = []
        call = {'name': 'read_evidence', 'arguments': {'evidence_id': eid}}
        run['step'] += 1
        run['pending'] = call
        first = self.runtime._tool({'run': run})['run']
        view = deepcopy(first['last_tool_result'])
        first['step'] += 1
        first['pending'] = {'name': 'render_chart', 'arguments': {
            'evidence_id': eid, 'chart_type': 'bar', 'x': 'channel_id',
            'y': 'baseline', 'title': '读取后绘图回归'}}
        chart = self.runtime._tool({'run': first})['run']
        self.assertNotIn('last_tool_result', chart)
        self.assertIn(eid, chart['subtask_read_ids'])
        self.assertEqual(chart['subtask_reads'][eid]['payload'], view)
        count = self.runtime.budget(chart).read()['tool_calls']
        chart['step'] += 1
        chart['pending'] = call
        reread = self.runtime._tool({'run': chart})
        self.assertIn('subtask_reads中可见', reread['run']['feedback'])
        self.assertIn(eid, reread['run']['feedback'])
        self.assertIn('finish_subtask', reread['run']['feedback'])
        self.assertEqual(reread['run']['errors'], chart['errors'] + 1)
        self.assertEqual(reread['run']['subtask_reads'][eid]['payload'], view)
        self.assertEqual(self.runtime.budget(chart).read()['tool_calls'], count)

    def test_alternating_reread_blocked_with_submittable_list(self):
        # 复现bfa9756d乒乓循环：两份证据都已读入缓存后，交替重读被拦截且反馈列出可提交清单。
        run = self.runtime.start('比较', session='pingpong')
        ids = [e for e, m in run['evidence'].items() if m['tool'] in ('query_data', 'compare_periods')]
        run['subtask'] = {'kind': 'subtask', 'objective': '核对两份证据', 'expected_output': {}}
        run['subtask_id'] = 'ST_pingpong'
        run['subtask_results'] = []
        run['subtask_read_ids'] = []
        run['subtask_reads'] = {}
        run['subtask_action_history'] = []
        for eid in ids:
            run['step'] += 1
            run['pending'] = {'name': 'read_evidence', 'arguments': {'evidence_id': eid}}
            run = self.runtime._tool({'run': run})['run']
        self.assertEqual(set(run['subtask_reads']), set(ids))
        count = self.runtime.budget(run).read()['tool_calls']
        run['step'] += 1
        run['pending'] = {'name': 'read_evidence', 'arguments': {'evidence_id': ids[0]}}
        blocked = self.runtime._tool({'run': run})
        feedback = blocked['run']['feedback']
        self.assertIn('subtask_reads中可见', feedback)
        for eid in ids:
            self.assertIn(eid, feedback)
        self.assertEqual(blocked['run']['errors'], run['errors'] + 1)
        self.assertEqual(self.runtime.budget(run).read()['tool_calls'], count)

    def test_executor_payload_carries_history_and_cached_reads(self):
        captured = []

        class HistoryClient(DemoClient):
            def invoke(self, role, payload, schema, budget, tools=None):
                if role == 'executor':
                    captured.append(deepcopy(payload))
                    items = payload['subtask_results']
                    if items and items[0]['tool'] == 'query_data' and not payload.get('last_tool_result') \
                            and items[0]['id'] not in payload['subtask_read_ids']:
                        budget.reserve()
                        return {'name': 'read_evidence', 'arguments': {'evidence_id': items[0]['id']}}
                return super().invoke(role, payload, schema, budget, tools)

        client = HistoryClient()
        self.runtime.analyst.client = client
        self.runtime.executor.client = client
        run = self.runtime.start('比较', session='history-payload')
        self.assertEqual(run['status'], 'completed')
        # compare_periods清场后，查询证据的读取页仍在subtask_reads可见，调用历史含已发出的三步。
        after_compare = next(p for p in captured
                             if p['subtask_results'] and p['subtask_results'][-1]['tool'] == 'compare_periods')
        query_id = after_compare['subtask_results'][0]['id']
        self.assertIsNone(after_compare['last_tool_result'])
        self.assertIn(query_id, [r['evidence_id'] for r in after_compare['subtask_reads']])
        names = [h['name'] for h in after_compare['subtask_action_history']]
        self.assertEqual(names, ['query_data', 'read_evidence', 'compare_periods'])

    def test_oversize_cached_read_degrades_and_reread_allowed(self):
        run = self.runtime.start('比较', session='oversize-read')
        eid = next(iter(run['evidence']))
        run['subtask'] = {'kind': 'subtask', 'objective': '超限降级', 'expected_output': {}}
        run['subtask_id'] = 'ST_oversize'
        run['subtask_results'] = []
        run['subtask_read_ids'] = [eid]
        big = {'tool': 'read_evidence', 'evidence_id': eid, 'offset': 0, 'rows': [{'padding': 'x' * 26000}],
               'columns': ['padding'], 'units': {}, 'summary': {}, 'total_rows': 1, 'shown_rows': 1,
               'result_complete': True, 'is_preview': False, 'next_offset': None}
        run['subtask_reads'] = {eid: {'offset': 0, 'limit': 50, 'payload': big}}
        run['subtask_action_history'] = []
        seen_payloads = []

        class StubClient:
            def invoke(self, role, payload, schema, budget, tools=None):
                seen_payloads.append(payload)
                return {'name': 'read_evidence', 'arguments': {'evidence_id': eid}}

        from stayinsight.workflow.agents.executor import ExecutorAgent
        agent = ExecutorAgent(StubClient(), self.runtime.registry)
        agent.next_action(run, self.runtime.budget(run))
        self.assertEqual(run['subtask_reads_omitted'], [eid])
        self.assertEqual(seen_payloads[0]['subtask_reads'], [])
        self.assertLessEqual(len(json.dumps(seen_payloads[0], ensure_ascii=False)), 24000)
        # 内容被省略后重读必须放行：规则A不得拦截不可见内容的读取。
        run['step'] += 1
        run['pending'] = {'name': 'read_evidence', 'arguments': {'evidence_id': eid}}
        count = self.runtime.budget(run).read()['tool_calls']
        result = self.runtime._tool({'run': run})
        self.assertEqual(result['run']['errors'], run['errors'])
        self.assertEqual(result['run']['last_tool_result']['evidence_id'], eid)
        self.assertEqual(self.runtime.budget(run).read()['tool_calls'], count + 1)

    def test_revisit_previous_page_when_other_page_is_visible(self):
        run = self.runtime.start('比较', session='revisit-page')
        eid = next(iter(run['evidence']))
        run['subtask'] = {'kind': 'subtask', 'objective': '分页核对', 'expected_output': {}}
        run['subtask_id'] = 'ST_page_read'
        run['subtask_read_ids'] = []
        for offset in (0, 2, 0):
            run['step'] += 1
            run['pending'] = {'name': 'read_evidence', 'arguments': {
                'evidence_id': eid, 'offset': offset, 'limit': 2}}
            errors = run['errors']
            run = self.runtime._tool({'run': run})['run']
            self.assertEqual(run['last_tool_result']['offset'], offset)
            self.assertEqual(run['last_tool_result']['shown_rows'], 2)
            self.assertEqual(run['errors'], errors)
if __name__=='__main__':unittest.main()
