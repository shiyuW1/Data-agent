"""
memory 管理 CLI
List, review, retire and index method memory. No automatic approvals.
"""
import argparse,json
from pathlib import Path
from dotenv import load_dotenv
from stayinsight.workflow.persistence.memory import ExperienceMemory


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('command',choices=['list','approve','retire','index']);p.add_argument('--id');p.add_argument('--note',default='')
    p.add_argument('--owner',default='local');a=p.parse_args();root=Path(__file__).resolve().parents[1]
    load_dotenv(root/'.env');folder=root/'outputs/investigations';folder.mkdir(parents=True,exist_ok=True);kb=None
    if a.command=='index':
        from stayinsight.text2sql.knowledge_base import SimpleKnowledgeBase
        kb=SimpleKnowledgeBase(root)
    memory=ExperienceMemory(folder/'experience.sqlite',kb)
    try:
        if a.command=='list':print(json.dumps(memory.list(a.owner),ensure_ascii=False,indent=2))
        elif a.command=='index':print('索引数量：',memory.index(a.owner))
        else:
            if not a.id or not a.note:p.error('审核/撤回需要--id与--note')
            memory.review(a.id,a.owner,a.command=='approve',a.note);print('经验状态已更新')
    finally:
        memory.close()
        if kb:kb.close()


if __name__=='__main__':main()
