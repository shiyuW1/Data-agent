"""教程式Text-to-SQL主入口；--offline是固定模拟，不使用Milvus或DeepSeek。"""
import argparse
import json
from pathlib import Path
from dotenv import load_dotenv
from stayinsight.text2sql.corpus import build_documents,ADVANCED_EXAMPLES
from stayinsight.text2sql.query_runner import QueryRunner,report_text


class OfflineKnowledge:
    collection_name='offline_fixture_not_milvus'
    def __init__(self,root):self.documents=build_documents(root)[0]
    def search(self,question):
        return [{**d,'score':None} for d in self.documents if d['source'] in {'sqlite:v_order_detail','metric:net_gmv','advanced:1'}]


class OfflineGenerator:
    def generate(self,question,context,retrieved,previous):
        example=ADVANCED_EXAMPLES[0]
        return {'status':'query','message':'固定离线示例：城市内酒店净GMV前三名。','sql':example['sql'],
                'params':example['params'],'date_ranges':[{'column':'booking_date','start':'2026-09-01','end':'2026-09-30'}],
                'knowledge_ids':[d['id'] for d in retrieved]}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--offline',action='store_true')
    parser.add_argument('--question')
    args=parser.parse_args(argv)
    root=Path(__file__).resolve().parents[2]
    # 离线模式
    if args.offline:
        if args.question:parser.error('--offline仅运行固定示例，不接受自定义问题。')
        question=ADVANCED_EXAMPLES[0]['question']
        kb=OfflineKnowledge(root);generator=OfflineGenerator()
        print('离线模拟：不验证BGE-M3、Milvus或DeepSeek，不代表真实Text-to-SQL准确率。')
    # 在线模式
    else:
        load_dotenv(root/'.env')
        question=args.question or input('请输入数据分析问题：').strip()
        if not question:
            return
        from stayinsight.text2sql.knowledge_base import SimpleKnowledgeBase
        from stayinsight.text2sql.sql_generator import SimpleSQLGenerator
        try:
            kb=SimpleKnowledgeBase(root)
            try:
                generator=SimpleSQLGenerator()
            except Exception:
                kb.close();raise
        except Exception as exc:
            print(f'初始化失败：{type(exc).__name__}。先运行python -m scripts.build_text2sql_kb --check，按docs/guides/text2sql.md配置。')
            raise SystemExit(1)
    try:
        result=QueryRunner(root,kb,generator).query(question,'offline_fixture' if args.offline else 'live')
        print(report_text(result));print('任务目录：',result['run_dir'])
        if result['status'] not in {'completed','clarify','unsupported'}:raise SystemExit(1)
    finally:
        if hasattr(kb,'close'):kb.close()


