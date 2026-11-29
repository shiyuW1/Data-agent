"""FastAPI 应用工厂：HTTP + SSE + 受控产物读取；不挂载 outputs 目录，不允许任意路径读取。"""
import asyncio
import json
import re
import sqlite3
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from stayinsight.web.service import AnalysisService, SubmitConflict
from stayinsight.web.store import TERMINAL_STATUSES

RUN_ID = re.compile(r'[0-9a-f]{32}')
EVIDENCE_ID = re.compile(r'E_[0-9a-f]{16}')
SESSION_ID = re.compile(r'[A-Za-z0-9_-]{1,80}')
TASK_ID = re.compile(r'task-[0-9a-f]{16}')


class SessionBody(BaseModel):
    title: str = ''


class QuestionBody(BaseModel):
    question: str = Field(min_length=1, max_length=8000)


def _sse(event, data, event_id=None):
    lines = []
    if event_id is not None:
        lines.append(f'id: {event_id}')
    lines.append(f'event: {event}')
    lines.append('data: ' + json.dumps(data, ensure_ascii=False))
    return '\n'.join(lines) + '\n\n'


def create_app(root=None, mode='offline', output_root=None, web_db=None, demo_client=None, static_dir=None):
    project_root = Path(root).resolve() if root else Path(__file__).resolve().parents[2]
    service = AnalysisService(project_root, mode=mode, output_root=output_root,
                              web_db=web_db, demo_client=demo_client)
    web = service.web
    base = service.output_root

    @asynccontextmanager
    async def lifespan(app):
        yield
        service.close()

    app = FastAPI(title='StayInsight Web', lifespan=lifespan)

    # ---- 公共校验与受控路径 ----

    def session_or_404(sid):
        if not SESSION_ID.fullmatch(sid):
            raise HTTPException(404, '会话不存在')
        session = web.session(sid)
        if not session or session['owner'] != service.owner:
            raise HTTPException(404, '会话不存在')
        return session

    def run_context(run_id, sid):
        """run 必须属于指定 Web 会话；产物目录由程序拼接，不接受外部路径。"""
        if not RUN_ID.fullmatch(run_id) or not sid or not SESSION_ID.fullmatch(sid):
            raise HTTPException(404, '运行不存在')
        task = web.task_by_run(run_id)
        if not task or task['session_id'] != sid:
            raise HTTPException(404, '运行不存在')
        session_or_404(sid)
        return task, base / f'runs/{run_id}'

    def safe_path(run_dir, relative):
        path = (base / relative).resolve()
        if not path.is_relative_to(base) or not path.is_relative_to(run_dir.resolve()):
            raise HTTPException(404, '产物不存在')
        return path

    def load_result(run_id, sid):
        task, run_dir = run_context(run_id, sid)
        path = run_dir / 'result.json'
        if not path.exists():
            raise HTTPException(409, '运行结果尚未生成（运行中、等待补充或已中断）')
        return task, run_dir, json.loads(path.read_text(encoding='utf-8'))

    def accepted_meta(run, eid):
        if not EVIDENCE_ID.fullmatch(eid):
            raise HTTPException(404, '证据不存在')
        meta = run.get('evidence', {}).get(eid)
        # result.json 的 evidence 已由运行时筛选为 accepted；这里再显式核对一次。
        if not meta or meta.get('method_status') != 'accepted':
            raise HTTPException(404, '证据不存在或未通过审查')
        return meta

    # ---- 会话与消息 ----

    @app.get('/api/config')
    def config():
        return {'mode': service.mode, 'owner': service.owner,
                'notice': '离线模式为固定脚本演示，不代表真实模型能力' if service.mode == 'offline' else ''}

    @app.post('/api/sessions')
    def create_session(body: SessionBody):
        return web.create_session(service.owner, body.title)

    @app.get('/api/sessions')
    def list_sessions():
        return web.list_sessions(service.owner)

    @app.get('/api/sessions/{sid}')
    def get_session(sid: str):
        session = session_or_404(sid)
        return {'session': session, 'messages': web.messages(sid), 'latest_task': web.latest_task(sid)}

    @app.post('/api/sessions/{sid}/messages', status_code=202)
    def post_message(sid: str, body: QuestionBody):
        session_or_404(sid)
        try:
            task = service.submit(sid, body.question)
        except SubmitConflict as exc:
            raise HTTPException(409, str(exc))
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        return {'task_id': task['id'], 'kind': task['kind'], 'status': task['status']}

    @app.post('/api/sessions/{sid}/resume', status_code=202)
    def resume_session(sid: str):
        session_or_404(sid)
        try:
            task = service.resume_interrupted(sid)
        except SubmitConflict as exc:
            raise HTTPException(409, str(exc))
        return {'task_id': task['id'], 'kind': task['kind'], 'status': task['status']}

    @app.get('/api/tasks/{tid}')
    def get_task(tid: str):
        task = web.task(tid) if TASK_ID.fullmatch(tid) else None
        if not task:
            raise HTTPException(404, '任务不存在')
        task.pop('event_watermark', None)
        return task

    # ---- SSE：只读真实落盘事件与任务状态，不重新执行任务 ----

    def read_events(cursor):
        db = base / 'sessions.sqlite'
        if not db.exists():
            return []
        conn = sqlite3.connect(db.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
        try:
            rows = conn.execute('SELECT id,run_id,kind,payload FROM events WHERE id>? ORDER BY id LIMIT 200',
                                (cursor,)).fetchall()
            return [{'id': r[0], 'run_id': r[1], 'kind': r[2], 'payload': json.loads(r[3])} for r in rows]
        finally:
            conn.close()

    async def event_stream(task_id, cursor):
        task = web.task(task_id)
        if cursor is None:
            cursor = task['event_watermark']
        run_id = task['run_id']
        last_status = None
        last_heartbeat = time.monotonic()
        while True:
            task = web.task(task_id)
            if task is None:
                break
            if task['status'] != last_status:
                last_status = task['status']
                yield _sse('status', {'status': last_status, 'run_id': task['run_id'], 'kind': task['kind'],
                                      'clarification': task['clarification'], 'error': task['error']})
            if task['run_id'] and not run_id:
                run_id = task['run_id']
            rows = await asyncio.to_thread(read_events, cursor)
            for row in rows:
                cursor = row['id']
                if run_id is None:
                    run_id = row['run_id']  # 串行单 worker：水位线后首条事件即本任务
                if row['run_id'] != run_id:
                    continue
                yield _sse('stage', {'kind': row['kind'], 'payload': row['payload'], 'run_id': row['run_id']},
                           event_id=row['id'])
            if last_status in TERMINAL_STATUSES or last_status == 'awaiting_user':
                for row in await asyncio.to_thread(read_events, cursor):
                    cursor = row['id']
                    if row['run_id'] == run_id:
                        yield _sse('stage', {'kind': row['kind'], 'payload': row['payload'], 'run_id': row['run_id']},
                                   event_id=row['id'])
                yield _sse('end', {'status': last_status, 'run_id': run_id})
                break
            if time.monotonic() - last_heartbeat >= 15:
                last_heartbeat = time.monotonic()
                yield ': ping\n\n'
            await asyncio.sleep(0.5)

    @app.get('/api/tasks/{tid}/events')
    async def task_events(tid: str, request: Request):
        if not TASK_ID.fullmatch(tid) or not web.task(tid):
            raise HTTPException(404, '任务不存在')
        last_id = request.headers.get('last-event-id') or request.query_params.get('after_id')
        try:
            cursor = int(last_id) if last_id else None
        except ValueError:
            cursor = None
        return StreamingResponse(event_stream(tid, cursor), media_type='text/event-stream',
                                 headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})

    # ---- 运行产物：报告 / 结果 / 证据 / 图表 ----

    @app.get('/api/runs/{run_id}/result')
    def run_result(run_id: str, session_id: str = '', download: int = 0):
        task, run_dir, run = load_result(run_id, session_id)
        evidence = [{'id': m['id'], 'tool': m['tool'], 'columns': m.get('columns', []),
                     'row_count': m.get('row_count'), 'units': m.get('units', {}),
                     'parents': m.get('parents', []), 'artifact': m.get('artifact'),
                     'applied_spec': m.get('applied_spec')}
                    for m in run.get('evidence', {}).values() if m.get('method_status') == 'accepted']
        payload = {'run_id': run_id, 'status': run['status'], 'question': run.get('original_question'),
                   'task': {k: run.get('task', {}).get(k) for k in
                            ('objective', 'metric_ids', 'periods', 'filters', 'dimensions')},
                   'findings': run.get('findings', []), 'unresolved': run.get('unresolved', []),
                   'usage': run.get('usage', {}), 'evidence': evidence,
                   'report_available': (run_dir / 'report.md').exists()}
        if download:
            return JSONResponse(payload, headers={
                'Content-Disposition': f'attachment; filename="result-{run_id[:8]}.json"'})
        return payload

    @app.get('/api/runs/{run_id}/report')
    def run_report(run_id: str, session_id: str = '', download: int = 0):
        task, run_dir = run_context(run_id, session_id)
        path = run_dir / 'report.md'
        if not path.exists():
            raise HTTPException(409, '报告尚未生成')
        headers = {'Content-Disposition': f'attachment; filename="report-{run_id[:8]}.md"'} if download else {}
        return PlainTextResponse(path.read_text(encoding='utf-8'),
                                 media_type='text/markdown; charset=utf-8', headers=headers)

    @app.get('/api/runs/{run_id}/evidence/{eid}')
    def run_evidence(run_id: str, eid: str, session_id: str = '', download: int = 0):
        task, run_dir, run = load_result(run_id, session_id)
        meta = accepted_meta(run, eid)
        path = safe_path(run_dir, meta['path'])
        if not path.exists():
            raise HTTPException(404, '证据文件不存在')
        if download:
            return FileResponse(path, media_type='application/json', filename=eid + '.json')
        record = json.loads(path.read_text(encoding='utf-8'))
        payload = record['payload']
        return {'evidence_id': eid, 'tool': payload['tool'], 'columns': payload.get('columns', []),
                'rows': payload.get('rows', []), 'units': payload.get('units', {}),
                'sql': payload.get('sql'), 'params': payload.get('params'),
                'date_ranges': payload.get('date_ranges', []), 'summary': payload.get('summary', {}),
                'chart_spec': payload.get('chart_spec'), 'parents': record.get('parents', []),
                'quality_checks': payload.get('quality_checks', [])}

    @app.get('/api/runs/{run_id}/charts/{eid}')
    def run_chart(run_id: str, eid: str, session_id: str = ''):
        task, run_dir, run = load_result(run_id, session_id)
        meta = accepted_meta(run, eid)
        artifact = meta.get('artifact') or {}
        relative = artifact.get('path', '')
        if artifact.get('type') != 'html' or not relative.startswith(f'runs/{run_id}/charts/'):
            raise HTTPException(404, '图表不存在')
        path = safe_path(run_dir, relative)
        if not path.exists():
            raise HTTPException(404, '图表文件不存在')
        # 前端用 sandbox iframe 嵌入；自包含 Plotly HTML 不访问外部资源。
        return FileResponse(path, media_type='text/html',
                            headers={'X-Content-Type-Options': 'nosniff'})

    # ---- 前端静态托管（同源） ----

    dist = Path(static_dir) if static_dir else project_root / 'web/dist'
    if dist.is_dir():
        @app.get('/', include_in_schema=False)
        def index():
            # index.html 不缓存，避免前端更新后浏览器仍加载旧 bundle；
            # 带哈希的 assets 由 StaticFiles 正常提供。
            return FileResponse(dist / 'index.html', headers={'Cache-Control': 'no-cache'})

        app.mount('/', StaticFiles(directory=dist, html=True), name='static')
    else:
        @app.get('/')
        def index():
            return PlainTextResponse('StayInsight Web API 已运行。前端尚未构建：'
                                     '请在 web/ 目录执行 npm install 与 npm run build，或使用 Vite 开发模式。')

    return app