"""Fixed held-out SQL-result checks. Offline exercises plumbing, not model accuracy."""
import argparse,json,math,sqlite3,time,uuid
from pathlib import Path
from dotenv import load_dotenv
from stayinsight.text2sql.query_service import QueryService, QueryRequest
from stayinsight.workflow.runtime import InvestigationRuntime
from stayinsight.workflow.persistence.storage import write_json

CASES=[
 {'id':'gmv','question':'按下单日查询2026年8月各渠道净GMV，返回channel_id,value，value单位元。',
  'sql':"SELECT channel_id,SUM(net_amount_cents)/100.0 AS value FROM v_order_detail WHERE booking_date BETWEEN '2026-08-01' AND '2026-08-31' GROUP BY channel_id ORDER BY channel_id"},
 {'id':'cancel','question':'按下单日查询2026年9月各渠道最终取消率，返回channel_id,value，value为0到1的小数。',
  'sql':"SELECT channel_id,SUM(CASE WHEN order_status='cancelled' THEN 1 ELSE 0 END)*1.0/COUNT(*) AS value FROM v_order_detail WHERE booking_date BETWEEN '2026-09-01' AND '2026-09-30' GROUP BY channel_id ORDER BY channel_id"},
 {'id':'lose','question':'查询2026年10月8日至14日各渠道房态lose率，返回channel_id,value，value为0到1的小数。',
  'sql':"SELECT channel_id,SUM(lose_count)*1.0/SUM(sample_count) AS value FROM v_availability_detail WHERE stat_date BETWEEN '2026-10-08' AND '2026-10-14' GROUP BY channel_id ORDER BY channel_id"},
]


def matches(rows,reference):
    try:
        a={r['channel_id']:r['value'] for r in rows};b={r['channel_id']:r['value'] for r in reference}
        return len(a)==len(rows) and a.keys()==b.keys() and all(math.isclose(a[k],b[k],rel_tol=1e-8,abs_tol=1e-6) for k in a)
    except (KeyError,TypeError,ValueError):return False


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--live',action='store_true')
    p.add_argument('--strategies',nargs='+',choices=['text2sql','single','dual'],default=['text2sql','single','dual'])
    p.add_argument('--case',choices=[c['id'] for c in CASES]);p.add_argument('--repeats',type=int,default=1)
    args=p.parse_args()
    if not 1<=args.repeats<=5:p.error('repeats必须1至5')
    root=Path(__file__).resolve().parents[1];load_dotenv(root/'.env')
    folder=root/'outputs/evaluations'/uuid.uuid4().hex;folder.mkdir(parents=True)
    if not args.live:
        from stayinsight.workflow.demo import DemoClient,DemoKnowledge,DemoGenerator
        runtime=InvestigationRuntime(root,QueryService(root,DemoKnowledge(),DemoGenerator()),DemoClient(),folder/'runtime',mode='offline_scripted')
        try:run=runtime.start('固定离线示例',session='offline')
        finally:runtime.close()
        write_json(folder/'summary.json',{'mode':'offline_scripted','status':run['status'],
            'note':'仅流程冒烟，不是未见问题评估，不报告模型准确率','run':run})
        print('离线流程：',run['status'],'；报告：',folder);return
    from stayinsight.text2sql.knowledge_base import SimpleKnowledgeBase
    from stayinsight.text2sql.sql_generator import SimpleSQLGenerator
    from stayinsight.workflow.agents.model_client import ModelClient
    kb=SimpleKnowledgeBase(root);service=QueryService(root,kb,SimpleSQLGenerator());results=[]
    try:
        conn=sqlite3.connect(service.database.resolve().as_uri()+'?mode=ro',uri=True);conn.row_factory=sqlite3.Row
        try:references={c['id']:[dict(r) for r in conn.execute(c['sql'])] for c in CASES}
        finally:conn.close()
        for case in CASES:
            if args.case and case['id']!=args.case:continue
            for strategy in args.strategies:
                for repeat in range(args.repeats):
                    started=time.perf_counter();runtime=None
                    try:
                        if strategy=='text2sql':
                            outcome=service.execute(QueryRequest(question=case['question'],require_complete=True,required_columns=['channel_id','value']))
                            result=outcome.result;rows=[result.get('query_result',{}).get('rows',[])]
                            usage={'model_calls':result['model_calls'],'usage':result['usage']}
                            write_json(folder/f"{case['id']}_{strategy}_{repeat}.json",outcome.__dict__)
                        else:
                            runtime=InvestigationRuntime(root,service,ModelClient(root),folder/'runtime',strategy=strategy)
                            result=runtime.start(case['question'],session=uuid.uuid4().hex,owner='evaluation')
                            rows=[runtime.evidence.read(result,e)['payload'].get('rows',[]) for e in result['evidence']]
                            usage=result.get('usage',{})
                        passed=result['status']=='completed' and any(matches(r,references[case['id']]) for r in rows)
                        item={'case':case['id'],'strategy':strategy,'repeat':repeat+1,'status':result['status'],
                              'result_match':passed,'seconds':round(time.perf_counter()-started,3),'usage':usage,
                              'report':result.get('report_path')}
                    except Exception as exc:item={'case':case['id'],'strategy':strategy,'result_match':False,'error_type':type(exc).__name__}
                    finally:
                        if runtime:runtime.close()
                    results.append(item);write_json(folder/'summary.json',{'mode':'live','results':results,
                        'note':'固定小集结果一致性，不代表所有问题准确率；未评价因果解释；禁用经验读写。'})
                    print(case['id'],strategy,'PASS' if item['result_match'] else 'FAIL',flush=True)
    finally:kb.close()
    print('评估目录：',folder)


if __name__=='__main__':main()
