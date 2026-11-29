"""Reusable synchronous query service; no task directories, reports or tool dispatch.

Owns one SQLite connection per call. KB/generator are caller-owned and reused.
Calls on this service are serialized because generator usage is a shared ledger.
"""
from copy import deepcopy
from dataclasses import dataclass, field
import hashlib
from pathlib import Path
from threading import Lock
import time
import logging
from stayinsight.diagnostics import emit

from pydantic import BaseModel, ConfigDict, Field
from .corpus import load_config, schema_context
from .response_validation import validate_response
from .sqlite_executor import SQLiteExecutor


class QueryRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    question: str = Field(min_length=1, max_length=8000, pattern=r'\S')
    require_complete: bool = False
    required_columns: list[str] = Field(default_factory=list)
    # Outer runtime can lower, but cannot raise, the configured generation budget.
    max_model_calls: int | None = Field(default=None, ge=0)
    # 由程序调用方指定本次查询的行数上限；不指定则使用服务默认值。
    max_result_rows: int | None = Field(default=None, ge=1)

@dataclass
class QueryOutcome:
    result: dict
    context: dict = field(default_factory=dict)
    provenance: dict = field(default_factory=dict)
    retrieval: list = field(default_factory=list)
    attempts: list = field(default_factory=list)


class QueryService:
    def __init__(self, root, knowledge_base, generator):
        self.root = Path(root)
        self.settings, self.catalog, self.database = load_config(root)
        self.kb, self.generator = knowledge_base, generator
        self._lock = Lock()

    def execute(self, request: QueryRequest) -> QueryOutcome:
        """入口构造 QueryRequest 时完成校验；内部调用方不再修改请求。"""
        with self._lock:
            return self._execute(request)

    def _execute(self, request):
        started = time.perf_counter()
        result = {'status': 'failed', 'model_calls': 0, 'message': '', 'complete': False}
        outcome = QueryOutcome(result)
        executor = None
        usage_start = len(getattr(self.generator, 'usage', []))
        limit = self.settings['max_attempts']
        if request.max_model_calls is not None:
            limit = min(limit, request.max_model_calls)
        stage = 'context'
        emit(logging.INFO,'query_started',role='text2sql')
        try:
            if limit == 0:
                result.update(error_code='budget_exhausted', message='模型调用预算已耗尽。')
                return outcome
            outcome.context = schema_context(self.root)
            outcome.context['query_requirements'] = {
                'required_columns': request.required_columns,
                'require_complete': request.require_complete,
            }
            outcome.provenance = {
                'database': str(self.database),
                'sha256': hashlib.sha256(self.database.read_bytes()).hexdigest(),
                'knowledge_collection': getattr(self.kb, 'collection_name', 'offline_fixture'),
                'note': '静态库文件指纹；每次调用独立读取事务，不保证多次查询共享快照。',
            }
            stage = 'retrieval'
            outcome.retrieval = deepcopy(self.kb.search(request.question))
            if not outcome.retrieval:
                result.update(error_code='empty_retrieval', error_stage=stage,
                              message='知识检索为空，未调用SQL生成模型。')
                return outcome
            stage = 'execution_setup'
            row_limit = (
                request.max_result_rows
                if request.max_result_rows is not None
                else self.settings['max_result_rows']
            )
            executor = SQLiteExecutor(self.database, row_limit, self.settings['sql_timeout_seconds'])
            previous = None
            for number in range(1, limit + 1):
                response = None
                stage = 'generation'
                result['model_calls'] += 1
                emit(logging.INFO,'sql_attempt_started',role='text2sql',attempt=number)
                try:
                    response = deepcopy(self.generator.generate(
                        request.question, deepcopy(outcome.context), deepcopy(outcome.retrieval), deepcopy(previous)))
                    stage = 'validation'
                    validate_response(response, outcome.context, outcome.retrieval)
                    if response['status'] != 'query':
                        result.pop('error_code', None)
                        result.update(status=response['status'], message=response['message'])
                        outcome.attempts.append({'attempt': number, 'response': response, 'status': response['status']})
                        break
                    stage = 'execution'
                    query = executor.execute(response['sql'], response['params'])
                    attempt = {'attempt': number, 'response': response, 'query_result': query}
                    missing = set(request.required_columns) - set(query['columns'])
                    if missing:
                        error = '缺少请求字段：' + ', '.join(sorted(missing))
                        outcome.attempts.append({**attempt, 'status': 'rejected', 'error': error})
                        previous = {'response': response, 'error': error}
                        result.update(error_code='required_columns_missing', message=error)
                        emit(logging.WARNING,'sql_result_rejected',attempt=number,error_code='required_columns_missing')
                        continue
                    if request.require_complete and query['has_more']:
                        # Do not ask the model to hide truncation by adding LIMIT.
                        outcome.attempts.append({**attempt, 'status': 'rejected', 'error': '结果截断'})
                        result.update(error_code='incomplete_result', message='结果超过行数上限，不能用于要求完整数据的分析。')
                        emit(logging.WARNING,'sql_result_rejected',attempt=number,error_code='incomplete_result')
                        break
                    result.pop('error_code', None)
                    result.update(status='completed', message=response['message'], sql=response['sql'],
                                  params=response['params'], date_ranges=response['date_ranges'],
                                  knowledge_ids=response['knowledge_ids'], query_result=query,
                                  complete=not query['has_more'])
                    outcome.attempts.append({**attempt, 'status': 'completed'})
                    break
                except (ValueError, TypeError, KeyError) as exc:
                    emit(logging.WARNING,'sql_attempt_failed',exc=exc,attempt=number,stage=stage)
                    # Only protocol errors and SQLRejected are repairable here.
                    if stage not in {'validation', 'execution'} and not isinstance(exc, ValueError):
                        raise
                    error = str(exc)[:1500] if stage in {'validation', 'execution'} else '模型响应无法解析。'
                    outcome.attempts.append({'attempt': number, 'response': response, 'status': 'rejected', 'error': error})
                    previous = {'response': response, 'error': error}
                    result.update(error_code='attempts_exhausted', message='达到生成/修复次数上限，请查看attempts。')
        except Exception as exc:
            # Never serialize API exception text: it can contain credentials.
            outcome.attempts.append({'status': 'failed', 'stage': stage, 'error_type': type(exc).__name__})
            emit(logging.ERROR,'query_failed',exc=exc,stage=stage)
            result.update(error_code='service_error', error_type=type(exc).__name__, error_stage=stage,
                          message=f'{stage}阶段失败（{type(exc).__name__}）。')
        finally:
            if executor is not None:
                executor.close()
            result['elapsed_seconds'] = round(time.perf_counter() - started, 3)
            result['repair_attempts'] = max(0, result['model_calls'] - 1)
            result['usage'] = deepcopy(getattr(self.generator, 'usage', [])[usage_start:])
            emit(logging.INFO if result['status']!='failed' else logging.WARNING,'query_finished',
                 status=result['status'],stage=stage,model_calls=result['model_calls'],
                 error_code=result.get('error_code'),elapsed_seconds=result['elapsed_seconds'],
                 row_count=len(result.get('query_result',{}).get('rows',[])))
        return outcome
