"""任务诊断日志：标准logging、JSON Lines、上下文隔离；不记录业务正文。"""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import traceback


_context = ContextVar('stayinsight_diagnostics', default=None)
_fields = {'run_id', 'session_id', 'node', 'invocation_id', 'action_id', 'review_key',
           'tool', 'role', 'stage', 'status', 'route', 'attempt', 'elapsed_seconds',
           'error_code', 'error_type', 'stack', 'repair_count', 'verdict', 'issue_count',
           'evidence_count', 'model_calls', 'tool_calls', 'row_count', 'complete', 'cached'}


class JsonFormatter(logging.Formatter):
    def format(self, record):
        entry = {'timestamp': datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
                 'level': record.levelname, 'event': record.getMessage()}
        entry.update({k: v for k, v in record.details.items() if k in _fields})
        return json.dumps(entry, ensure_ascii=False, allow_nan=False)


class DiagnosticLog:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.logger = logging.Logger('stayinsight', level=logging.INFO)
        self.logger.propagate = False
        self.handler = RotatingFileHandler(self.path, maxBytes=2*1024*1024,
                                           backupCount=2, encoding='utf-8')
        self.handler.setFormatter(JsonFormatter())
        self.logger.addHandler(self.handler)

    def close(self):
        self.logger.removeHandler(self.handler)
        self.handler.close()

    @contextmanager
    def bind(self, **details):
        token = _context.set((self.logger, {k: v for k, v in details.items() if k in _fields}))
        try:
            yield
        finally:
            _context.reset(token)


@contextmanager
def diagnostic_scope(**details):
    current = _context.get()
    if current is None:
        yield
        return
    logger, inherited = current
    token = _context.set((logger, {**inherited, **{k:v for k,v in details.items() if k in _fields}}))
    try:
        yield
    finally:
        _context.reset(token)


def emit(level, event, *, exc=None, **details):
    """event和字段由代码提供；异常只保留类型和栈位置，不序列化异常文本或局部变量。"""
    current = _context.get()
    if current is None:
        return
    logger, inherited = current
    safe = {**inherited, **{k:v for k,v in details.items() if k in _fields}}
    if exc is not None:
        safe['error_type'] = type(exc).__name__
        safe['stack'] = [{'file': Path(f.filename).name, 'line': f.lineno, 'function': f.name}
                         for f in traceback.extract_tb(exc.__traceback__)]
    logger.log(level, event, extra={'details': safe})
