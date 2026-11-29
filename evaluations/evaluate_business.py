"""固定业务验收；默认仅计划，--prepare导出参考答案，--live调用真实服务。"""
import argparse
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
import statistics
import time
import uuid

from evaluations.business_cases import CASES, reference, select_cases
from stayinsight.workflow.persistence.storage import write_json, file_hash

ROOT = Path(__file__).resolve().parents[1]


def rows_match(actual, expected, key):
    """按业务键匹配全部参考列；拒绝重复键、缺行和非有限数值。"""
    keys = [key] if isinstance(key,str) else key
    try:
        left = {tuple(r[k] for k in keys):r for r in actual}
        right = {tuple(r[k] for k in keys):r for r in expected}
        if len(left)!=len(actual) or len(right)!=len(expected) or left.keys()!=right.keys():
            return False
        for ident,row in right.items():
            for col,want in row.items():
                got = left[ident][col]
                if type(want) in (int,float):
                    if type(got) not in (int,float) or not math.isfinite(got) or not math.isclose(got,want,rel_tol=1e-8,abs_tol=1e-6):
                        return False
                elif got!=want:
                    return False
        return True
    except (KeyError,TypeError,ValueError):
        return False


def assess(case, run, records, expected, previous=None):
    """机器验收仅覆盖结构和证据数值；自然语言结论必须另行人工审阅。"""
    kind = case['kind']
    if kind=='clarify':
        passed = run['status']=='awaiting_user' and bool(run.get('clarification')) and not records
        return dict(auto_pass=passed, checks={'clarification_without_evidence':passed})
    if kind=='unsupported':
        checks = dict(unsupported_terminal=run['status']=='unsupported',
                      no_fabricated_result=not run.get('findings') and not records,
                      no_substitute_query=run.get('usage',{}).get('tool_calls',0)==0)
        return dict(auto_pass=all(checks.values()), checks=checks,
                    manual_reason='自动判定仅覆盖独立终态与无伪造结果；拒答措辞与理由仍须人工复核，failed/awaiting_user不算正确拒答。')
    if kind=='explain':
        checks = dict(completed=run['status']=='completed', relation=run.get('relation')=='explain',
                      no_tools=run.get('usage',{}).get('tool_calls')==0,
                      same_evidence=bool(previous) and bool(records) and set(records)==set(previous.get('evidence',{})),
                      findings=bool(run.get('findings')))
        return dict(auto_pass=all(checks.values()),checks=checks)
    tool = {'compare':'compare_periods','ratio':'decompose_ratio'}.get(kind,'query_data')
    matched = [eid for eid,record in records.items()
               if record['payload'].get('tool')==tool and record['payload'].get('complete') is True
               and rows_match(record['payload'].get('rows',[]),expected,case['key'])]
    cited = set()
    def visit(eid):
        if eid in cited or eid not in records:
            return
        cited.add(eid)
        for parent in records[eid].get('parents',[]): visit(parent)
    for finding in run.get('findings',[]):
        for eid in finding.get('evidence_ids',[]): visit(eid)
    checks = dict(completed=run['status']=='completed', complete_result_match=bool(matched),
                  matched_evidence_cited=bool(cited.intersection(matched)),
                  final_review_accepted=run.get('final_review',{}).get('verdict')=='accept')
    return dict(auto_pass=all(checks.values()),checks=checks,matched_evidence_ids=matched)


def summary(folder, results):
    groups = {}
    for row in results:
        groups.setdefault(row['strategy'],[]).append(row)
    lines = ['# 固定业务验收v1','',
             '自动通过仅表示预设状态、完整证据数值和引用检查通过；不是最终报告语义准确率。',
             '自然语言结论、拒答理由和因果边界须查看manual_review.json人工复核。经验复用关闭。','']
    for strategy,items in groups.items():
        judged = [x for x in items if x.get('auto_pass') is not None]
        passed = sum(x['auto_pass'] is True for x in judged)
        times = [x['seconds'] for x in items if 'seconds' in x]
        lines += [f'策略 {strategy}：自动通过 {passed}/{len(judged)}；未自动判定 {len(items)-len(judged)}；'
                  f'耗时中位数 {statistics.median(times) if times else 0:.2f}秒。','']
    lines += ['|案例|策略|重复|状态|自动判定|模型调用|耗时秒|',
              '|---|---|---|---|---|---|---|']
    for r in results:
        verdict = 'PASS' if r.get('auto_pass') is True else 'FAIL' if r.get('auto_pass') is False else '待人工/未执行'
        lines.append(f"|{r['case']}|{r['strategy']}|{r['repeat']}|{r['status']}|{verdict}|{r.get('usage',{}).get('model_calls','')}|{r.get('seconds','')}|")
    (folder/'summary.md').write_text('\n'.join(lines),encoding='utf-8')
    write_json(folder/'summary.json',results)


def service_failure(path, run_id):
    """只读取本次运行的诊断事件；服务类异常停止本批，不自动重试。"""
    if not path.exists(): return None
    failures = {'model_request_failed','query_failed','sql_attempt_failed'}
    types = {'APIStatusError','AuthenticationError','PermissionDeniedError','RateLimitError',
             'InternalServerError','APIConnectionError','APITimeoutError'}
    for line in path.read_text(encoding='utf-8').splitlines():
        event=json.loads(line)
        if event.get('run_id')==run_id and event.get('event') in failures and event.get('error_type') in types:
            return event['error_type']
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--live',action='store_true')
    mode.add_argument('--prepare',action='store_true',help='只读SQLite生成参考答案，不联网')
    parser.add_argument('--case',nargs='+',choices=[c['id'] for c in CASES])
    parser.add_argument('--repeats',type=int,default=1)
    parser.add_argument('--strategies',nargs='+',choices=['dual','single','text2sql'],default=['dual'])
    args = parser.parse_args(argv)
    if not 1<=args.repeats<=5: parser.error('repeats范围1至5')
    cases = select_cases(args.case)
    for c in cases: print(c['id'],c['kind'],c['question'],flush=True)
    print('共',len(cases),'个场景 ×',args.repeats,'次；策略',args.strategies,flush=True)
    if not args.live and not args.prepare:
        print('仅计划。--prepare导出参考；--live调用真实模型。追问依赖自动纳入；text2sql仅评独立Q类查询。')
        return
    catalog = json.loads((ROOT/'config/business_catalog.json').read_text(encoding='utf-8'))
    database = ROOT/catalog['database']
    folder = ROOT/'outputs/evaluations'/('business_v1_'+uuid.uuid4().hex)
    folder.mkdir(parents=True)
    print('评估目录：',folder,flush=True)
    with closing(sqlite3.connect(database.resolve().as_uri()+'?mode=ro',uri=True)) as conn:
        conn.row_factory=sqlite3.Row
        refs = {c['id']:reference(conn,c) for c in cases}
    write_json(folder/'references.json',refs)
    sources = [p for base in ['stayinsight','prompts','config','evaluations']
               for p in (ROOT/base).rglob('*') if p.suffix in {'.py','.md','.json'}]
    manifest = dict(suite='business_v1',cases=cases,repeats=args.repeats,strategies=args.strategies,
                    dataset_sha256=file_hash(database),source_sha256={str(p.relative_to(ROOT)):file_hash(p) for p in sources},
                    memory=False,reference_policy='仅评估端可见，不传给生产Agent。固定开发验收集，非盲测。')
    write_json(folder/'manifest.json',manifest)
    if args.prepare: return
    from dotenv import load_dotenv
    from stayinsight.text2sql.knowledge_base import SimpleKnowledgeBase
    from stayinsight.text2sql.sql_generator import SimpleSQLGenerator
    from stayinsight.text2sql.query_service import QueryService, QueryRequest
    from stayinsight.workflow.agents.model_client import ModelClient
    from stayinsight.workflow.runtime import InvestigationRuntime
    from stayinsight.diagnostics import DiagnosticLog
    load_dotenv(ROOT/'.env')
    kb = None
    results,manual = [],[]
    try:
        kb = SimpleKnowledgeBase(ROOT)
        service = QueryService(ROOT,kb,SimpleSQLGenerator())
        model = ModelClient(ROOT)
        manifest.update(model=model.model,knowledge_collection=kb.collection_name)
        write_json(folder/'manifest.json',manifest)
        for strategy in args.strategies:
            for repeat in range(1,args.repeats+1):
                rt = None
                completed = {}
                try:
                    if strategy!='text2sql':
                        rt = InvestigationRuntime(ROOT,service,model,folder/f'{strategy}_{repeat}',strategy=strategy,memory=None)
                    for case in cases:
                        ident = case['id']
                        if strategy=='text2sql' and not ident.startswith('Q'): continue
                        item = dict(case=ident,strategy=strategy,repeat=repeat,status='not_started')
                        parent = completed.get(case.get('depends'))
                        if case.get('depends') and (not parent or parent.get('status') not in
                                (['awaiting_user'] if case.get('resume') else ['completed'])):
                            item.update(status='dependency_blocked',auto_pass=False,checks={'dependency_available':False})
                            results.append(item); summary(folder,results); continue
                        started = time.perf_counter()
                        tag = f'{strategy}_{repeat}_{ident}'
                        print('开始',tag,flush=True)
                        stop_reason = None
                        try:
                            if rt is None:
                                log = DiagnosticLog(folder/'diagnostics.jsonl')
                                try:
                                    with log.bind(run_id=tag,node='query'):
                                        outcome = service.execute(QueryRequest(question=case['question'],require_complete=True))
                                finally: log.close()
                                run = outcome.result
                                write_json(folder/(tag+'.json'),outcome.__dict__)
                                data = run.get('query_result',{})
                                passed = run['status']=='completed' and run.get('complete') is True and rows_match(data.get('rows',[]),refs[ident],case['key'])
                                item.update(auto_pass=passed,checks={'complete_result_match':passed})
                                usage = dict(model_calls=run['model_calls'],usage=run.get('usage',[]))
                                stop_reason = service_failure(folder/'diagnostics.jsonl',tag)
                            else:
                                session = case.get('session',ident)
                                action = rt.resume if case.get('resume') else rt.start
                                run = action(case['question'],session=session,owner='business-evaluation')
                                records = {eid:rt.evidence.read(run,eid) for eid in run.get('evidence',{})}
                                item.update(assess(case,run,records,refs[ident],parent))
                                usage = rt.budget(run).read()
                                write_json(folder/(tag+'.json'),dict(run=run,evidence=records,assessment={**item,'status':run['status']}))
                                stop_reason = service_failure(rt.store.root/'diagnostics.jsonl',run['run_id'])
                            completed[ident] = run
                            item.update(status=run['status'],usage=usage,report=run.get('report_path'))
                            manual.append(dict(case=ident,strategy=strategy,repeat=repeat,artifact=tag+'.json',
                                verdict='pending',checks=['回答是否真正覆盖问题','日期/筛选/单位是否正确','数值是否与引用证据一致',
                                '是否把统计贡献误写为因果','空结果/拒答是否合理','图表如存在是否与证据一致'],note=''))
                        except Exception as exc:
                            item.update(status='error',auto_pass=False,error_type=type(exc).__name__)
                        item['seconds'] = round(time.perf_counter()-started,3)
                        results.append(item)
                        summary(folder,results)
                        write_json(folder/'manual_review.json',manual)
                        print(tag,item['status'],item.get('auto_pass'),flush=True)
                        if stop_reason:
                            write_json(folder/'service_blocked.json',dict(error_type=stop_reason,
                                stopped_after=tag,note='后续试次未执行；修复服务后显式重新运行，不自动重试。'))
                            print('服务错误，停止本批：',stop_reason,'；剩余试次未执行。',flush=True)
                            return
                finally:
                    if rt: rt.close()
    except Exception as exc:
        write_json(folder/'setup_failure.json',dict(error_type=type(exc).__name__,note='检查服务、模型和凭据；不记录异常正文。'))
        raise
    finally:
        if kb: kb.close()
    print('评估目录：',folder,flush=True)


if __name__=='__main__': main()
