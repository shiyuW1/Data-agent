"""Web 入口：python -m stayinsight.web [--offline] [--host 127.0.0.1] [--port 8000]。"""
import argparse
from pathlib import Path

from dotenv import load_dotenv


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--offline', action='store_true', help='固定脚本演示，不调用真实模型或Milvus')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8000)
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[2]
    load_dotenv(root / '.env')
    if not args.offline:
        # 启动即校验必填变量名（错误只列变量名，不输出凭据）；Milvus/BGE 仍由首个任务懒初始化。
        from stayinsight.settings import load_deepseek_settings
        load_deepseek_settings()
    import uvicorn
    from stayinsight.web.app import create_app
    app = create_app(root, mode='offline' if args.offline else 'live')
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == '__main__':
    main()