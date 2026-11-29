"""Frozen-production live evaluation. No prompt changes or experience read/write."""
import argparse,time,uuid,hashlib
from pathlib import Path
from dotenv import load_dotenv
from stayinsight.text2sql.query_service import QueryService
from stayinsight.text2sql.knowledge_base import SimpleKnowledgeBase
from stayinsight.text2sql.sql_generator import SimpleSQLGenerator
from stayinsight.workflow.agents.model_client import ModelClient
from stayinsight.workflow.runtime import InvestigationRuntime
from stayinsight.workflow.persistence.storage import write_json


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument('--live',action='store_true',help='执行真实模型评估，会产生API调用费用')
    mode.add_argument('--dry-run',action='store_true',help='仅显示固定场景，不连接数据库或模型（默认）')
    args=parser.parse_args(argv)
    cases=[
        ('F01','chain','按下单日查询2026年9月各渠道净GMV，返回channel_id,value，value单位元。'),
        ('F02','chain','只看渠道A，其他条件不变。'),
        ('F03','chain','换成2026年10月1日至7日，其他条件不变。'),
        ('F04','chain','解释刚才的结果，不需要重新取数。'),
        ('F05','chain','换个新问题：按下单日查询2026年9月各城市最终取消率，不限制渠道，返回city,value，value为0到1的小数。'),
        ('F06','clarify','帮我看看最近业务怎么样。'),
        ('A01','analysis','按房态统计日比较渠道A在2026年10月1日至7日与8日至14日的lose率。按代理商分解整体变化，区分组内与结构效应，指出最大正向贡献代理商。不要推断接口故障或合同等业务原因。'),
    ]
    if not args.live:
        print('计划模式：7个初始任务；澄清暂停后最多追加1次回答。执行真实评估请显式传入 --live。')
        for ident,session,question in cases:
            print(ident,session,question)
        return
    root=Path(__file__).resolve().parents[1];load_dotenv(root/'.env')
    folder=root/'outputs/evaluations'/('followups_'+uuid.uuid4().hex)
    folder.mkdir(parents=True)
    kb=SimpleKnowledgeBase(root);service=QueryService(root,kb,SimpleSQLGenerator());client=ModelClient(root)
    runtime=InvestigationRuntime(root,service,client,folder/'runtime',memory=None)
    results=[]
    write_json(folder/'manifest.json',{'model':client.model,'cases':cases,'memory':False,
        'source_sha256':{str(p.relative_to(root)):hashlib.sha256(p.read_bytes()).hexdigest()
           for base in ['stayinsight/workflow','prompts/investigation'] for p in (root/base).rglob('*') if p.suffix in ['.py','.md']},
        'note':'一次固定小集；生产代码冻结，不在评估中修改提示词。pending场景不自动补答案。'})
    try:
        for ident,session,question in cases:
            start=time.perf_counter()
            try:
                run=runtime.start(question,session=session,owner='live-evaluation')
                item={'id':ident,'question':question,'status':run['status'],'task':run['task'],
                      'relation':run.get('relation'),'findings':run.get('findings',[]),
                      'candidate':run.get('candidate',[]),'failures':run.get('failures',[]),
                      'unresolved':run.get('unresolved',[]),'clarification':run.get('clarification'),
                      'run_id':run['run_id'],'usage':runtime.budget(run).read(),
                      'evidence':[runtime.evidence.read(run,e) for e in run['evidence']],
                      'seconds':round(time.perf_counter()-start,3)}
            except Exception as exc:
                item={'id':ident,'question':question,'status':'error','error_type':type(exc).__name__,'message':str(exc)[:180]}
            results.append(item)
            write_json(folder/'results.json',results)
            print(ident,item['status'],item.get('run_id',''),flush=True)
        # Explicit answer to the clarification scenario, if it paused.
        if results[5]['status']=='awaiting_user':
            run=runtime.resume('按下单日查询2026年9月各渠道最终取消率，返回channel_id,value，value为0到1的小数。',session='clarify',owner='live-evaluation')
            results.append({'id':'F07','status':run['status'],'task':run['task'],'relation':run.get('relation'),
                'usage':runtime.budget(run).read(),'run_id':run['run_id'],'failures':run.get('failures',[]),
                'findings':run.get('findings',[]),'evidence':[runtime.evidence.read(run,e) for e in run['evidence']]})
            write_json(folder/'results.json',results);print('F07',run['status'],flush=True)
    finally:runtime.close();kb.close()
    print('REPORT_DIRECTORY',folder,flush=True)


if __name__=='__main__':main()
