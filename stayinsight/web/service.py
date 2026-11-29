"""单 worker 串行执行分析任务：运行时对象只在 worker 线程创建与使用。

提交只写 WebStore 并入队，立即返回；耗时分析在后台线程执行，不阻塞 FastAPI 事件循环。
同一会话同时最多一个活跃任务；服务重启遗留任务只标记中断，不自动重跑付费请求。
"""
import queue
import sqlite3
import threading
from pathlib import Path

from stayinsight.text2sql.query_service import QueryService
from stayinsight.web.store import WebStore, ACTIVE_STATUSES


class SubmitConflict(Exception):
    """同会话已有活跃任务、或需先显式恢复中断任务。"""


class AnalysisService:
    def __init__(self, root, mode='offline', output_root=None, web_db=None, demo_client=None):
        self.root = Path(root).resolve()
        self.mode = mode
        self.output_root = Path(output_root).resolve() if output_root else self.root / 'outputs/investigations'
        self.owner = 'web'  # 本地命名空间，不是用户认证
        self.web = WebStore(web_db or self.root / 'outputs/web/web.sqlite')
        self.web.mark_interrupted()
        self.demo_client = demo_client
        self._shared = None  # live 模式跨任务复用的 (QueryService, ModelClient, KnowledgeBase)
        self._queue = queue.Queue()
        self._worker = threading.Thread(target=self._loop, name='stayinsight-web-worker', daemon=True)
        self._worker.start()

    # ---- 提交路由：依据持久化状态判断 新任务/追问 还是 澄清恢复 ----

    def submit(self, session_id, question):
        if not isinstance(question, str) or not question.strip() or len(question) > 8000:
            raise ValueError('问题长度必须1至8000')
        with self.web.lock:
            if not self.web.session(session_id):
                raise KeyError('会话不存在')
            latest = self.web.latest_task(session_id)
            if latest and latest['status'] in ACTIVE_STATUSES:
                raise SubmitConflict('该会话已有任务在排队或运行，请等待完成后再提交')
            if latest and latest['status'] == 'interrupted':
                raise SubmitConflict('上一任务已中断；请先点击“恢复中断任务”，或新建会话提问')
            kind = 'resume' if latest and latest['status'] == 'awaiting_user' else 'start'
            task = self.web.create_task(session_id, kind, question.strip(), self._watermark())
            self.web.add_message(session_id, 'user', question.strip(), task['id'])
        self._queue.put(task['id'])
        return task

    def resume_interrupted(self, session_id):
        with self.web.lock:
            if not self.web.session(session_id):
                raise KeyError('会话不存在')
            latest = self.web.latest_task(session_id)
            if latest and latest['status'] in ACTIVE_STATUSES:
                raise SubmitConflict('该会话已有任务在排队或运行')
            if not latest or latest['status'] != 'interrupted':
                raise SubmitConflict('没有需要恢复的中断任务')
            task = self.web.create_task(session_id, 'resume', None, self._watermark())
        self._queue.put(task['id'])
        return task

    def _watermark(self):
        """提交时核心 events 表的最大 id；SSE 只读此后的新事件。"""
        db = self.output_root / 'sessions.sqlite'
        if not db.exists():
            return 0
        conn = sqlite3.connect(db.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
        try:
            row = conn.execute('SELECT MAX(id) FROM events').fetchone()
            return row[0] or 0
        finally:
            conn.close()

    # ---- 后台执行 ----

    def _loop(self):
        while True:
            tid = self._queue.get()
            if tid is None:
                break
            try:
                self._execute(tid)
            except Exception as exc:
                try:
                    self.web.update_task(tid, status='failed', error='任务执行异常：' + type(exc).__name__)
                except Exception:
                    pass  # 服务已关闭时不再写库
            finally:
                self._queue.task_done()

    def _execute(self, tid):
        task = self.web.task(tid)
        if not task or task['status'] != 'queued':
            return
        self.web.update_task(tid, status='running')
        runtime = None
        memory = None
        try:
            runtime, memory = self._build_runtime()
            if task['kind'] == 'resume':
                run = runtime.resume(task['question'], task['session_id'], self.owner)
            else:
                run = runtime.start(task['question'], task['session_id'], self.owner)
            status = run['status']
            clarification = run.get('clarification') if status == 'awaiting_user' else None
            self.web.update_task(tid, status=status, run_id=run['run_id'], clarification=clarification)
            summary = (clarification or '需要补充信息') if status == 'awaiting_user' else self._summary(run)
            self.web.add_message(task['session_id'], 'assistant', summary, tid)
        except (ValueError, PermissionError) as exc:
            # 运行时自身的业务/协议拒绝信息是本地生成的，可安全展示。
            self.web.update_task(tid, status='failed', error=str(exc)[:300])
            self.web.add_message(task['session_id'], 'assistant', '任务失败：' + str(exc)[:300], tid)
        except Exception as exc:
            # 其他异常只展示类型名，避免把远端服务响应文本（可能含凭据）带入前端。
            self.web.update_task(tid, status='failed', error='执行失败：' + type(exc).__name__)
            self.web.add_message(task['session_id'], 'assistant', '任务失败：' + type(exc).__name__, tid)
        finally:
            if memory:
                memory.close()
            if runtime:
                runtime.close()

    def _build_runtime(self):
        """每任务新建 Runtime 并在收尾关闭（与 CLI 生命周期一致）；重资源跨任务复用。"""
        from stayinsight.workflow.runtime import InvestigationRuntime
        if self.mode == 'offline':
            from stayinsight.workflow.demo import DemoClient, DemoKnowledge, DemoGenerator
            kb = DemoKnowledge()
            generator = DemoGenerator()
            client = self.demo_client or DemoClient()
            runtime = InvestigationRuntime(self.root, QueryService(self.root, kb, generator), client,
                                           output_root=self.output_root, mode='offline_scripted')
            return runtime, None
        if self._shared is None:
            # 首次 live 任务才连接 Milvus / 构造 SDK 客户端；BGE-M3 沿用 KB 内部懒加载。
            from stayinsight.text2sql.knowledge_base import SimpleKnowledgeBase
            from stayinsight.text2sql.sql_generator import SimpleSQLGenerator
            from stayinsight.workflow.agents.model_client import ModelClient
            kb = SimpleKnowledgeBase(self.root)
            self._shared = (QueryService(self.root, kb, SimpleSQLGenerator()), ModelClient(self.root), kb)
        query_service, client, kb = self._shared
        runtime = InvestigationRuntime(self.root, query_service, client,
                                       output_root=self.output_root, mode='live')
        from stayinsight.workflow.persistence.memory import ExperienceMemory
        # ExperienceMemory 连接是线程绑定的：与 CLI 相同，每任务在 worker 内创建/关闭。
        memory = ExperienceMemory(runtime.store.root / 'experience.sqlite', kb)
        runtime.memory = memory
        return runtime, memory

    @staticmethod
    def _summary(run):
        if run['status'] == 'unsupported':
            return '数据目录不支持所请求的指标，无法计算；未使用替代指标。'
        findings = run.get('findings') or []
        if findings:
            return findings[0]['claim']
        unresolved = run.get('unresolved') or []
        return unresolved[0] if unresolved else '尚无通过审查的结论，详见运行记录。'

    def close(self, timeout=5.0):
        self._queue.put(None)
        self._worker.join(timeout)
        if not self._worker.is_alive():
            if self._shared:
                kb = self._shared[2]
                if hasattr(kb, 'close'):
                    try:
                        kb.close()
                    except Exception:
                        pass
            self.web.close()
        # worker 仍在执行长任务时不强行关闭其正在使用的连接；进程退出由 daemon 线程自然结束。