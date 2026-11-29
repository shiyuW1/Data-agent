"""LangGraph investigation CLI. --offline is an explicit fixed scripted demonstration."""
import argparse
from pathlib import Path
from dotenv import load_dotenv
from stayinsight.text2sql.query_service import QueryService
from stayinsight.workflow.runtime import InvestigationRuntime
from stayinsight.workflow.persistence.memory import ExperienceMemory


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--question');parser.add_argument('--session',default='default')
    parser.add_argument('--owner',default='local',help='本地命名空间，不是用户认证')
    parser.add_argument('--resume',action='store_true');parser.add_argument('--offline',action='store_true')
    parser.add_argument('--no-memory',action='store_true');parser.add_argument('--single-agent',action='store_true')
    args=parser.parse_args(argv)
    root=Path(__file__).resolve().parents[2]
    load_dotenv(root/'.env')
    kb=None;memory=None;runtime=None
    try:
        if args.offline:
            if args.question and not args.resume:parser.error('离线模式是固定演示，不接受自定义问题')
            if args.single_agent:parser.error('离线固定演示使用双Agent；单Agent比较使用评估入口')
            from stayinsight.workflow.demo import DemoClient,DemoKnowledge,DemoGenerator
            kb=DemoKnowledge();generator=DemoGenerator();client=DemoClient()
            message='比较演示周期各渠道净GMV并生成图表'
            print('离线脚本模式：真实SQLite与LangGraph，不验证真实LLM或向量检索。')
        else:
            from stayinsight.text2sql.knowledge_base import SimpleKnowledgeBase
            from stayinsight.text2sql.sql_generator import SimpleSQLGenerator
            from stayinsight.workflow.agents.model_client import ModelClient
            kb=SimpleKnowledgeBase(root);generator=SimpleSQLGenerator();client=ModelClient(root)
            message=args.question or (None if args.resume else input('请输入分析问题：').strip())
        runtime=InvestigationRuntime(root,QueryService(root,kb,generator),client,
            mode='offline_scripted' if args.offline else 'live',strategy='single' if args.single_agent else 'dual')
        if not args.offline and not args.no_memory:
            memory=ExperienceMemory(runtime.store.root/'experience.sqlite',kb);runtime.memory=memory
        run=runtime.resume(args.question,args.session,args.owner) if args.resume else runtime.start(message,args.session,args.owner)
        print('状态：',run['status']);print('会话：',args.session)
        if run['status']=='awaiting_user':
            print('需要补充：',run['clarification'])
            resume_command = (
                f'python main.py --session "{args.session}" '
                f'--owner "{args.owner}" --resume'
            )
            if args.offline:
                resume_command += " --offline"
            if args.single_agent:
                resume_command += " --single-agent"
            if args.no_memory:
                resume_command += " --no-memory"
            print("继续：" + resume_command + ' --question "你的补充"')
        else:
            print('报告：',run.get('report_path'));print('调用统计：',run.get('usage'))
            if memory:
                eid=memory.candidate(run)
                if eid:print('候选经验（未审核，不会自动用于检索）：',eid)
        if run['status']=='failed':raise SystemExit(1)
    finally:
        if memory:memory.close()
        if runtime:runtime.close()
        if kb and hasattr(kb,'close'):kb.close()


