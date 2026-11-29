"""agent运行时的轻量本地持久层，产物路径约束和执行记录，为追踪与恢复提供基础"""
import hashlib
import json
from pathlib import Path
import re
import sqlite3

# 把任意 Python 对象序列化为规范 JSON，再计算 SHA‑256 哈希，返回十六进制摘要字符串。
def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()

# 读取文件全部字节，计算 SHA‑256
def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

# 原子安全写入json
def write_json(path, value):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
    tmp.replace(path)


class Store:
    def __init__(self, root):
        self.root = Path(root).resolve(); self.root.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.root / 'sessions.sqlite', check_same_thread=False)
        # 创建会话表sessions，回执表receipts，事件流水表events
        self.conn.executescript('''
        CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, owner TEXT NOT NULL, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS receipts (id TEXT PRIMARY KEY, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, run_id TEXT, kind TEXT, payload TEXT);
        CREATE TABLE IF NOT EXISTS actions (id TEXT PRIMARY KEY, payload TEXT NOT NULL);
        '''); self.conn.commit()

    def close(self): self.conn.close()

    # 读取会话
    def session(self, session_id, owner):
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', session_id):
            raise ValueError('会话ID仅允许字母数字下划线与短横线')
        row = self.conn.execute('SELECT owner,payload FROM sessions WHERE id=?', (session_id,)).fetchone()
        if row and row[0] != owner: raise PermissionError('会话所有者不匹配')
        return json.loads(row[1]) if row else None

    # 保存/更新会话
    def save_session(self, session_id, owner, payload):
        self.session(session_id, owner)
        with self.conn:
            self.conn.execute('INSERT INTO sessions VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload',
                              (session_id, owner, json.dumps(payload, ensure_ascii=False)))

    def receipt(self, key):
        row = self.conn.execute('SELECT payload FROM receipts WHERE id=?', (key,)).fetchone()
        return json.loads(row[0]) if row else None

    # 进度记录本
    def action(self, key):
        row = self.conn.execute('SELECT payload FROM actions WHERE id=?', (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def save_action(self, key, payload):
        with self.conn:
            self.conn.execute('INSERT INTO actions VALUES (?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload',
                              (key, json.dumps(payload, ensure_ascii=False, allow_nan=False)))

    def complete_action(self, key, payload, event=None):
        """回执与完成事件一并提交；重放不会再插入事件。"""
        with self.conn:
            inserted = self.conn.execute('INSERT OR IGNORE INTO receipts VALUES (?,?)',
                (key, json.dumps(payload, ensure_ascii=False, allow_nan=False))).rowcount
            if inserted and event:
                run_id, kind, detail = event
                self.conn.execute('INSERT INTO events(run_id,kind,payload) VALUES (?,?,?)',
                    (run_id, kind, json.dumps(detail, ensure_ascii=False)))
        return self.receipt(key)

    def save_receipt(self, key, payload):
        with self.conn:
            self.conn.execute('INSERT OR REPLACE INTO receipts VALUES (?,?)', (key, json.dumps(payload, ensure_ascii=False)))

    def event(self, run_id, kind, payload):
        with self.conn:
            self.conn.execute('INSERT INTO events(run_id,kind,payload) VALUES (?,?,?)',
                              (run_id, kind, json.dumps(payload, ensure_ascii=False)))

    # 获取沙箱内产物的绝对路径。
    def artifact(self, relative):
        path = (self.root / relative).resolve()
        if not path.is_relative_to(self.root): raise ValueError('产物路径越界')
        return path
