"""Legacy CLI facade: artifact persistence and report formatting."""
import json
from pathlib import Path
import uuid
from stayinsight.diagnostics import DiagnosticLog
from .query_service import QueryService, QueryRequest
from .response_validation import validate_response


def save(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False, default=str), encoding='utf-8')


def report_text(result):
    lines=['# StayInsight Text-to-SQL',f"状态：{result['status']}",'','数据来源：合成SQLite业务库。']
    if result.get('message'):lines+=['','模型说明（未作完整语义事实核验）：'+result['message']]
    if result.get('sql'):lines+=['','```sql',result['sql'],'```','', '绑定参数：`'+json.dumps(result.get('params',{}),ensure_ascii=False)+'`']
    query=result.get('query_result')
    if query:
        columns=query['columns'];lines+=['','|'+'|'.join(c.replace('|','\\|') for c in columns)+'|','|'+'|'.join('---' for _ in columns)+'|']
        for row in query['rows']:
            lines.append('|'+'|'.join(str(row[c]).replace('|','\\|').replace('\n',' ') if row[c] is not None else 'NULL' for c in columns)+'|')
        if not query['rows']:lines+=['没有匹配记录。']
        if query['has_more']:lines+=['结果超过行数上限，仅展示部分行；不能据此推算全量总计。']
        lines+=['','数值为SQL原始结果，金额与比率单位以查询表达式及指标目录为准。']
    return '\n'.join(lines)


class QueryRunner:
    def __init__(self, root, knowledge_base, generator, output_root=None):
        self.root = Path(root)
        self.service = QueryService(root, knowledge_base, generator)
        self.settings, self.catalog, self.database = self.service.settings, self.service.catalog, self.service.database
        self.kb, self.generator = knowledge_base, generator
        self.output_root = Path(output_root) if output_root else self.root / 'outputs/text2sql'

    def query(self, question, mode='live'):
        request = QueryRequest(question=question)
        folder = self.output_root / uuid.uuid4().hex
        folder.mkdir(parents=True)
        save(folder / 'request.json', {'question': question, 'mode': mode})
        diagnostics=DiagnosticLog(self.output_root/'diagnostics.jsonl')
        try:
            with diagnostics.bind(run_id=folder.name,session_id=None,node='query',invocation_id=uuid.uuid4().hex):
                outcome = self.service.execute(request)
        finally:
            diagnostics.close()
        for name in ('context', 'provenance', 'retrieval', 'attempts'):
            save(folder / (name + '.json'), getattr(outcome, name))
        result = {**outcome.result, 'mode': mode, 'run_dir': str(folder)}
        save(folder / 'result.json', result)
        (folder / 'report.md').write_text(report_text(result), encoding='utf-8')
        return result
