"""知识文档由真实DDL、指标目录、业务说明和示例SQL构造。禁止采集运行结果/造数答案。"""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from .sqlite_executor import ALLOWED_TABLES
from stayinsight.settings import load_query_settings

ADVANCED_EXAMPLES=[
 {'question':'2026年9月每个城市扣退款GMV最高的三家酒店', 'sql':'''WITH hotel_sales AS (
 SELECT city,hotel_id,hotel_name,SUM(net_amount_cents)/100.0 AS net_gmv
 FROM v_order_detail WHERE booking_date BETWEEN :start AND :end
 GROUP BY city,hotel_id,hotel_name
), ranked AS (
 SELECT *,ROW_NUMBER() OVER(PARTITION BY city ORDER BY net_gmv DESC,hotel_id) AS rn FROM hotel_sales
)
SELECT city,hotel_id,hotel_name,net_gmv,rn FROM ranked WHERE rn<=3 ORDER BY city,rn''',
  'params':{'start':'2026-09-01','end':'2026-09-30'}},
 {'question':'2026年10月8至14日相对1至7日，订单上升但扣退款GMV下降的代理商', 'sql':'''WITH periods AS (
 SELECT agent_id,agent_name,
 SUM(CASE WHEN booking_date BETWEEN :b0 AND :b1 THEN 1 ELSE 0 END) AS before_orders,
 SUM(CASE WHEN booking_date BETWEEN :c0 AND :c1 THEN 1 ELSE 0 END) AS current_orders,
 SUM(CASE WHEN booking_date BETWEEN :b0 AND :b1 THEN net_amount_cents ELSE 0 END)/100.0 AS before_gmv,
 SUM(CASE WHEN booking_date BETWEEN :c0 AND :c1 THEN net_amount_cents ELSE 0 END)/100.0 AS current_gmv
 FROM v_order_detail WHERE booking_date BETWEEN :b0 AND :c1 GROUP BY agent_id,agent_name
)
SELECT * FROM periods WHERE current_orders>before_orders AND current_gmv<before_gmv ORDER BY agent_id''',
  'params':{'b0':'2026-10-01','b1':'2026-10-07','c0':'2026-10-08','c1':'2026-10-14'}},
 {'question':'2026年10月8至14日渠道A连续至少三天房态lose率超过20%的代理商及连续区间', 'sql':'''WITH daily AS (
 SELECT agent_id,stat_date,SUM(lose_count)*1.0/SUM(sample_count) AS lose_rate
 FROM v_availability_detail WHERE channel_id=:channel AND stat_date BETWEEN :start AND :end
 GROUP BY agent_id,stat_date
), qualified AS (
 SELECT agent_id,stat_date,julianday(stat_date)-ROW_NUMBER() OVER(PARTITION BY agent_id ORDER BY stat_date) AS island
 FROM daily WHERE lose_rate>:threshold
)
SELECT agent_id,MIN(stat_date) AS start_date,MAX(stat_date) AS end_date,COUNT(*) AS consecutive_days
FROM qualified GROUP BY agent_id,island HAVING COUNT(*)>=3 ORDER BY agent_id,start_date''',
  'params':{'channel':'CH01','start':'2026-10-08','end':'2026-10-14','threshold':.2}}
]

# 读取配置、指标目录和数据库路径
def load_config(root):
    root=Path(root)
    settings = load_query_settings(root)
    catalog=json.loads((root/'config/business_catalog.json').read_text(encoding='utf-8-sig'))
    path=(root/catalog['database']).resolve()
    if not path.is_relative_to((root/'data').resolve()):
        raise ValueError('业务库必须位于项目data目录。')
    return settings,catalog,path


def build_documents(root):
    root=Path(root);settings,catalog,path=load_config(root)
    docs=[]
    def add(kind,source,content):
        # 避免BGE-M3输入过长；DDL/SQL示例当前均短于2600字符。
        for offset in range(0,len(content),2200):
            chunk=content[max(0,offset-150):offset+2200]
            key=hashlib.sha256((kind+'|'+source+'|'+chunk).encode()).hexdigest()
            docs.append({'id':key,'type':kind,'source':source,'content':chunk})
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as conn:
        for name,sql in conn.execute("SELECT name,sql FROM sqlite_master WHERE type IN ('table','view') AND sql IS NOT NULL ORDER BY name"):
            if name in ALLOWED_TABLES:
                add('ddl','sqlite:'+name,sql)
        for table,key,label in [('dim_channel','channel_id','channel_name'),('dim_agent','agent_id','agent_name'),('dim_hotel','hotel_id','hotel_name')]:
            values=conn.execute(f'SELECT {key},{label} FROM {table} ORDER BY {key}').fetchall()
            add('description','values:'+table,json.dumps(values,ensure_ascii=False))
    for view,info in catalog['analysis_views'].items():
        for name,metric in info['metrics'].items():
            add('description','metric:'+name,json.dumps({'view':view,'metric':name,**metric,'grain':info['grain'],
                'date_column':info['default_time_column'],'dimensions':info['dimensions']},ensure_ascii=False))
    text = (root / 'docs/architecture/business_data_model.md').read_text(encoding='utf-8-sig')
    # 只取业务口径，排除后面的运行/命令说明。
    text=text.split('## 如何生成和查看')[0]
    for i,part in enumerate(re.split(r'(?m)^## ',text)):
        if part.strip():add('description',f'business_data_model:{i}',part)
    examples=(root/'sql/business_examples.sql').read_text(encoding='utf-8-sig')
    for i,part in enumerate(examples.split(';')):
        if part.strip():add('qsql',f'business_examples:Q{i+1:02d}',part.strip())
    for i,example in enumerate(ADVANCED_EXAMPLES):
        add('qsql',f'advanced:{i+1}',json.dumps(example,ensure_ascii=False))
    serialized=json.dumps(docs,ensure_ascii=False,sort_keys=True)
    fingerprint=hashlib.sha256((serialized+json.dumps({k:settings[k] for k in ['embedding_model','embedding_revision','embedding_max_length']},sort_keys=True)).encode()).hexdigest()
    return docs,fingerprint

# 提供完整数据库结构、指标目录和日期范围
def schema_context(root):
    # 小型SQLite库可附上完整真实模式，避免相似度top-k遗漏JOIN依赖。
    settings,catalog,path=load_config(root)
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as conn:
        schema=[sql for name,sql in conn.execute("SELECT name,sql FROM sqlite_master WHERE type IN ('table','view') ORDER BY name") if name in ALLOWED_TABLES]
        checkin=list(conn.execute('SELECT MIN(checkin_date),MAX(checkin_date) FROM fact_order').fetchone())
    return {'schema':schema,'catalog':catalog,'checkin_date_range':checkin}
