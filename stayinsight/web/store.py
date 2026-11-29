"""Web 聊天层独立持久化：会话/消息/任务关联；不改动核心 sessions/checkpoints/experience。"""
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

# 活跃任务禁止同会话再次提交；终态与等待澄清允许继续对话。
ACTIVE_STATUSES = ('queued', 'running')
TERMINAL_STATUSES = ('completed', 'partial', 'failed', 'unsupported', 'interrupted')


def _now():
    return datetime.now(timezone.utc).isoformat()


class WebStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # API 线程与 worker 都只做短读写；RLock 允许服务层在持锁期间复用本类方法。
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript('''
        CREATE TABLE IF NOT EXISTS sessions (
            id TEXT PRIMARY KEY, owner TEXT NOT NULL, title TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS tasks (
            id TEXT PRIMARY KEY, session_id TEXT NOT NULL, run_id TEXT, kind TEXT NOT NULL,
            question TEXT, status TEXT NOT NULL, clarification TEXT, error TEXT,
            event_watermark INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, role TEXT NOT NULL,
            task_id TEXT, content TEXT NOT NULL, created_at TEXT NOT NULL);
        ''')
        self.conn.commit()

    def close(self):
        self.conn.close()

    def create_session(self, owner, title=''):
        sid = 'web-' + uuid.uuid4().hex[:12]
        title = (title or '').strip()[:80] or '新的分析会话'
        with self.lock, self.conn:
            self.conn.execute('INSERT INTO sessions VALUES (?,?,?,?)', (sid, owner, title, _now()))
        return self.session(sid)

    def session(self, sid):
        with self.lock:
            row = self.conn.execute('SELECT * FROM sessions WHERE id=?', (sid,)).fetchone()
        return dict(row) if row else None

    def list_sessions(self, owner):
        with self.lock:
            rows = self.conn.execute('''
                SELECT s.*, (SELECT t.status FROM tasks t WHERE t.session_id=s.id
                             ORDER BY t.rowid DESC LIMIT 1) AS latest_status
                FROM sessions s WHERE s.owner=? ORDER BY s.rowid DESC''', (owner,)).fetchall()
        return [dict(r) for r in rows]

    def add_message(self, session_id, role, content, task_id=None):
        with self.lock, self.conn:
            cur = self.conn.execute(
                'INSERT INTO messages(session_id,role,task_id,content,created_at) VALUES (?,?,?,?,?)',
                (session_id, role, task_id, content, _now()))
        return cur.lastrowid

    def messages(self, session_id):
        with self.lock:
            rows = self.conn.execute('SELECT * FROM messages WHERE session_id=? ORDER BY id',
                                     (session_id,)).fetchall()
        return [dict(r) for r in rows]

    def create_task(self, session_id, kind, question, watermark):
        tid = 'task-' + uuid.uuid4().hex[:16]
        now = _now()
        with self.lock, self.conn:
            self.conn.execute('INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                              (tid, session_id, None, kind, question, 'queued', None, None,
                               watermark, now, now))
        return self.task(tid)

    def task(self, tid):
        with self.lock:
            row = self.conn.execute('SELECT * FROM tasks WHERE id=?', (tid,)).fetchone()
        return dict(row) if row else None

    def latest_task(self, session_id):
        with self.lock:
            row = self.conn.execute('SELECT * FROM tasks WHERE session_id=? ORDER BY rowid DESC LIMIT 1',
                                    (session_id,)).fetchone()
        return dict(row) if row else None

    def update_task(self, tid, **fields):
        allowed = {'run_id', 'status', 'clarification', 'error'}
        fields = {k: v for k, v in fields.items() if k in allowed}
        if not fields:
            return
        sets = ','.join(f'{k}=?' for k in fields)
        with self.lock, self.conn:
            self.conn.execute(f'UPDATE tasks SET {sets},updated_at=? WHERE id=?',
                              (*fields.values(), _now(), tid))

    def task_by_run(self, run_id):
        with self.lock:
            row = self.conn.execute('SELECT * FROM tasks WHERE run_id=? ORDER BY rowid DESC LIMIT 1',
                                    (run_id,)).fetchone()
        return dict(row) if row else None

    def mark_interrupted(self):
        """服务启动时识别上次进程遗留的活跃任务；只标记，不自动重跑。"""
        with self.lock, self.conn:
            self.conn.execute(
                "UPDATE tasks SET status='interrupted', error='服务重启导致任务中断；不会自动重跑，可显式恢复', updated_at=? "
                "WHERE status IN ('queued','running')", (_now(),))