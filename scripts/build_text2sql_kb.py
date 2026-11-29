"""知识库构建入口：
知识准备/依赖诊断/构建索引
导出不调用模型
索引使用本地BGE-M3与Milvus。"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
from urllib.parse import urlparse
import socket
from dotenv import load_dotenv
from stayinsight.text2sql.corpus import build_documents,load_config
from stayinsight.settings import load_deepseek_settings


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    options=parser.add_mutually_exclusive_group()
    options.add_argument('--export-only',action='store_true')
    options.add_argument('--check',action='store_true')
    args=parser.parse_args()
    root=Path(__file__).resolve().parents[1]
    load_dotenv(root/'.env')
    settings,catalog,database=load_config(root)
    if args.check:
        packages={p:bool(importlib.util.find_spec(p)) for p in ['pymilvus','sentence_transformers','torch','openai','dotenv']}
        uri=os.getenv('MILVUS_URI') or settings['milvus_uri'];address=urlparse(uri)
        service=False
        try:
            with socket.create_connection((address.hostname,address.port or 19530),timeout=2):service=True
        except OSError:pass
        model_path=os.getenv('BGE_M3_MODEL_PATH')
        try:
            load_deepseek_settings();deepseek_config_present=True
        except ValueError:
            deepseek_config_present=False
        print(json.dumps({'database_exists':database.is_file(),'packages':packages,'milvus_tcp_reachable':service,
            'note':'TCP可达不等于Milvus认证及检索验证成功；模型路径存在不等于模型可加载。',
            'bge_model':model_path or settings['embedding_model'],
            'local_model_directory_exists':Path(model_path).is_dir() if model_path else None,
            'deepseek_config_present':deepseek_config_present},ensure_ascii=False,indent=2))
        if not all(packages.values()) or not service:raise SystemExit(1)
        return

    # 生成三类知识文档及版本指纹
    docs,version=build_documents(root)

    # 导出知识json
    folder=root/'data/text2sql_knowledge';folder.mkdir(parents=True,exist_ok=True)
    (folder/f'{version[:16]}.json').write_text(json.dumps({'version':version,'documents':docs},ensure_ascii=False,indent=2),encoding='utf-8')
    print(f'已导出{len(docs)}条知识；版本{version[:16]}。')
    if args.export_only:
        return
    # 实例化向量数据知识库
    from stayinsight.text2sql.knowledge_base import SimpleKnowledgeBase
    kb=SimpleKnowledgeBase(root)
    try:
        print(json.dumps(kb.index(),ensure_ascii=False,indent=2))
    finally:
        kb.close()


if __name__=='__main__':main()
