"""查看合成业务库并运行预置只读示例：--query Q05 或 --all。"""
import argparse
import json
from pathlib import Path
import sqlite3
from contextlib import closing


def load_examples(path):
    statements=[s.strip() for s in Path(path).read_text(encoding='utf-8-sig').split(';') if s.strip()]
    return {f'Q{i:02d}':sql for i,sql in enumerate(statements,1)}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument('--query',default=None)
    mode.add_argument('--all',action='store_true')
    args=parser.parse_args()
    root=Path(__file__).resolve().parents[1]
    examples=load_examples(root/'sql/business_examples.sql')
    if args.query and args.query not in examples:
        parser.error('查询编号必须为Q01到Q10')
    keys=list(examples) if args.all else [args.query or 'Q01']
    database=(root/'data/stayinsight_business_v1.sqlite').resolve()
    folder=root/'outputs/business_queries'
    folder.mkdir(exist_ok=True,parents=True)
    with closing(sqlite3.connect(database.as_uri()+'?mode=ro',uri=True)) as conn:
        conn.row_factory=sqlite3.Row
        conn.execute('PRAGMA query_only=ON')
        for key in keys:
            records=[dict(r) for r in conn.execute(examples[key]).fetchall()]
            print(f'{key}：{len(records)}行，前5行：')
            print(json.dumps(records[:5],ensure_ascii=False,indent=2))
            (folder/f'{key}.json').write_text(json.dumps({'query_id':key,'sql':examples[key],
                'row_count':len(records),'rows':records},ensure_ascii=False,indent=2),encoding='utf-8')
    print('完整查询结果：',folder)


if __name__=='__main__':
    main()
