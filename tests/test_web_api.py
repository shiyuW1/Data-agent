"""Web 接入层离线验证：固定脚本演示 + 真实 SQLite/LangGraph/Plotly；不调用真实模型。"""
import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from stayinsight.web.app import create_app
from stayinsight.workflow.demo import DemoClient

ROOT = Path(__file__).resolve().parents[1]
DEMO_QUESTION = '比较演示周期各渠道净GMV并生成图表'


class SlowClient(DemoClient):
    """拉长每次模型调用，用于验证运行中重复提交与跨会话排队。"""
    def invoke(self, role, payload, schema, budget, tools=None):
        time.sleep(0.3)
        return super().invoke(role, payload, schema, budget, tools=tools)


def read_sse(client, tid, headers=None, timeout=90):
    """收集 SSE 事件直到 end；超时视为失败，避免测试挂死。"""
    events = []
    deadline = time.monotonic() + timeout
    with client.stream('GET', f'/api/tasks/{tid}/events', headers=headers or {}) as response:
        assert response.status_code == 200
        current = {}
        for line in response.iter_lines():
            if time.monotonic() > deadline:
                raise AssertionError('SSE 超时未收到 end')
            if line.startswith('id: '):
                current['id'] = int(line[4:])
            elif line.startswith('event: '):
                current['event'] = line[7:]
            elif line.startswith('data: '):
                current['data'] = json.loads(line[6:])
            elif line == '':
                if current.get('event'):
                    events.append(current)
                    if current['event'] == 'end':
                        return events
                current = {}
    return events


class WebTestBase(unittest.TestCase):
    client_factory = DemoClient

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name) / 'investigations'
        self.web_db = Path(self.tmp.name) / 'web.sqlite'
        self.app = create_app(ROOT, mode='offline', output_root=self.out, web_db=self.web_db,
                              demo_client=self.client_factory())
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def new_session(self, title='测试会话'):
        response = self.client.post('/api/sessions', json={'title': title})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['id']

    def submit(self, sid, question=DEMO_QUESTION):
        response = self.client.post(f'/api/sessions/{sid}/messages', json={'question': question})
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()

    def wait_task(self, tid, timeout=90):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            task = self.client.get(f'/api/tasks/{tid}').json()
            if task['status'] not in ('queued', 'running'):
                return task
            time.sleep(0.2)
        self.fail('任务超时未到达终态')

    def result(self, run_id, sid):
        response = self.client.get(f'/api/runs/{run_id}/result', params={'session_id': sid})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()


class WebFlowTests(WebTestBase):
    def test_full_flow_and_artifacts(self):
        sid = self.new_session()
        task = self.wait_task(self.submit(sid)['task_id'])
        self.assertEqual(task['status'], 'completed')
        run_id = task['run_id']
        self.assertRegex(run_id, r'^[0-9a-f]{32}$')

        result = self.result(run_id, sid)
        self.assertEqual(result['status'], 'completed')
        self.assertTrue(result['findings'])
        self.assertNotIn('withheld_evidence', result)
        tools = {e['tool'] for e in result['evidence']}
        self.assertTrue({'query_data', 'compare_periods', 'render_chart'} <= tools)
        self.assertGreater(result['usage']['model_calls'], 0)

        report = self.client.get(f'/api/runs/{run_id}/report', params={'session_id': sid})
        self.assertEqual(report.status_code, 200)
        self.assertIn('# StayInsight 调查报告', report.text)
        download = self.client.get(f'/api/runs/{run_id}/report',
                                   params={'session_id': sid, 'download': 1})
        self.assertIn('attachment', download.headers['content-disposition'])

        query_eid = next(e['id'] for e in result['evidence'] if e['tool'] == 'query_data')
        evidence = self.client.get(f'/api/runs/{run_id}/evidence/{query_eid}',
                                   params={'session_id': sid}).json()
        self.assertTrue(evidence['sql'])
        self.assertTrue(evidence['rows'])

        chart_eid = next(e['id'] for e in result['evidence'] if e['tool'] == 'render_chart')
        chart = self.client.get(f'/api/runs/{run_id}/charts/{chart_eid}', params={'session_id': sid})
        self.assertEqual(chart.status_code, 200)
        self.assertIn('text/html', chart.headers['content-type'])
        self.assertIn('plotly', chart.text.lower())

        session = self.client.get(f'/api/sessions/{sid}').json()
        roles = [m['role'] for m in session['messages']]
        self.assertEqual(roles, ['user', 'assistant'])
        self.assertEqual(session['messages'][1]['task_id'], task['id'])

    def test_followup_same_session(self):
        sid = self.new_session()
        first = self.wait_task(self.submit(sid)['task_id'])
        self.assertEqual(first['status'], 'completed')
        submitted = self.submit(sid, '继续解释各渠道的变化')
        self.assertEqual(submitted['kind'], 'start')
        second = self.wait_task(submitted['task_id'])
        self.assertEqual(second['status'], 'completed')
        self.assertNotEqual(first['run_id'], second['run_id'])
        self.result(second['run_id'], sid)

    def test_clarification_resume(self):
        sid = self.new_session()
        first = self.wait_task(self.submit(sid, '澄清演示：比较净GMV')['task_id'])
        self.assertEqual(first['status'], 'awaiting_user')
        self.assertEqual(first['clarification'], '请指定日期')
        submitted = self.submit(sid, '2026年9月')
        self.assertEqual(submitted['kind'], 'resume')
        second = self.wait_task(submitted['task_id'])
        self.assertEqual(second['status'], 'completed')
        self.assertEqual(first['run_id'], second['run_id'])

    def test_sse_events_and_reconnect(self):
        sid = self.new_session()
        tid = self.submit(sid)['task_id']
        events = read_sse(self.client, tid)
        statuses = [e['data']['status'] for e in events if e['event'] == 'status']
        self.assertIn('running', statuses)
        self.assertEqual(statuses[-1], 'completed')
        kinds = {e['data']['kind'] for e in events if e['event'] == 'stage'}
        self.assertTrue({'task_resolved', 'evidence_registered', 'finished'} <= kinds)
        self.assertEqual(events[-1]['event'], 'end')

        task = self.client.get(f'/api/tasks/{tid}').json()
        budget_path = self.out / f"runs/{task['run_id']}/budget.json"
        calls_before = json.loads(budget_path.read_text(encoding='utf-8'))['model_calls']
        last_id = max(e['id'] for e in events if e['event'] == 'stage')
        replay = read_sse(self.client, tid, headers={'Last-Event-ID': str(last_id)})
        self.assertFalse(any(e['event'] == 'stage' for e in replay))
        self.assertEqual(replay[-1]['event'], 'end')
        calls_after = json.loads(budget_path.read_text(encoding='utf-8'))['model_calls']
        self.assertEqual(calls_before, calls_after)

    def test_artifact_and_identity_boundaries(self):
        sid = self.new_session()
        task = self.wait_task(self.submit(sid)['task_id'])
        run_id = task['run_id']
        other = self.new_session('另一个会话')
        fake_run = '0' * 32
        fake_eid = 'E_' + '0' * 16
        cases = [
            f'/api/runs/{fake_run}/result?session_id={sid}',
            f'/api/runs/{run_id}/result',
            f'/api/runs/{run_id}/result?session_id={other}',
            f'/api/runs/{run_id}/report?session_id={other}',
            f'/api/runs/{run_id}/evidence/{fake_eid}?session_id={sid}',
            f'/api/tasks/task-{"0" * 16}',
        ]
        for url in cases:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)
        result = self.result(run_id, sid)
        query_eid = next(e['id'] for e in result['evidence'] if e['tool'] == 'query_data')
        chart = self.client.get(f'/api/runs/{run_id}/charts/{query_eid}', params={'session_id': sid})
        self.assertEqual(chart.status_code, 404)

    def test_invalid_question(self):
        sid = self.new_session()
        self.assertEqual(self.client.post(f'/api/sessions/{sid}/messages',
                                          json={'question': ''}).status_code, 422)
        self.assertEqual(self.client.post(f'/api/sessions/{sid}/messages',
                                          json={'question': '   '}).status_code, 422)


class WebConcurrencyTests(WebTestBase):
    client_factory = SlowClient

    def test_duplicate_submit_conflict(self):
        sid = self.new_session()
        tid = self.submit(sid)['task_id']
        response = self.client.post(f'/api/sessions/{sid}/messages', json={'question': DEMO_QUESTION})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.wait_task(tid)['status'], 'completed')

    def test_cross_session_serial_queue(self):
        sid_a = self.new_session('A')
        sid_b = self.new_session('B')
        tid_a = self.submit(sid_a)['task_id']
        tid_b = self.submit(sid_b)['task_id']
        self.assertEqual(self.wait_task(tid_a)['status'], 'completed')
        self.assertEqual(self.wait_task(tid_b)['status'], 'completed')


class WebRestartTests(WebTestBase):
    def test_restart_marks_interrupted_and_no_auto_rerun(self):
        sid = self.new_session()
        task = self.wait_task(self.submit(sid)['task_id'])
        run_id = task['run_id']
        runs_before = len(list((self.out / 'runs').iterdir()))
        # 模拟上次进程崩溃遗留的 running 记录（真实 checkpoint 已正常结束）。
        conn = sqlite3.connect(self.web_db)
        with conn:
            conn.execute("UPDATE tasks SET status='running' WHERE id=?", (task['id'],))
        conn.close()

        app2 = create_app(ROOT, mode='offline', output_root=self.out, web_db=self.web_db)
        with TestClient(app2) as client2:
            marked = client2.get(f'/api/tasks/{task["id"]}').json()
            self.assertEqual(marked['status'], 'interrupted')
            self.assertEqual(client2.post(f'/api/sessions/{sid}/messages',
                                          json={'question': DEMO_QUESTION}).status_code, 409)
            response = client2.post(f'/api/sessions/{sid}/resume')
            self.assertEqual(response.status_code, 202)
            resumed = response.json()['task_id']
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                state = client2.get(f'/api/tasks/{resumed}').json()
                if state['status'] not in ('queued', 'running'):
                    break
                time.sleep(0.2)
            # checkpoint 已结束：显式恢复走运行时保守拒绝，不产生新运行。
            self.assertEqual(state['status'], 'failed')
            self.assertIn('没有待恢复任务', state['error'])
            self.assertEqual(len(list((self.out / 'runs').iterdir())), runs_before)


if __name__ == '__main__':
    unittest.main()