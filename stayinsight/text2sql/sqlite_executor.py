"""将模型生成的SQL放进执行边界"""
import json
from pathlib import Path
import sqlite3
import time

ALLOWED_TABLES={'dim_date','dim_agent','dim_channel','dim_hotel','dim_supply_route',
                'fact_order','fact_availability_daily','v_order_detail','v_availability_detail'}
FUNCTIONS={'count','sum','total','avg','min','max','round','abs','coalesce','nullif','ifnull',
 'date','datetime','strftime','julianday','unixepoch','cast','substr','substring','length','lower','upper','trim',
 'ltrim','rtrim','replace','like','glob','row_number','rank','dense_rank','lag','lead','first_value','last_value',
 'nth_value','ntile','percent_rank','cume_dist','iif','typeof'}

# 统一表示查询被拒绝或执行失败
class SQLRejected(ValueError):
    pass


class SQLiteExecutor:
    def __init__(self, path, max_rows=100, timeout_seconds=5):
        self.conn=sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True,timeout=2,cached_statements=0)
        self.conn.execute('PRAGMA query_only=ON')
        self.conn.execute('PRAGMA trusted_schema=OFF')
        self.conn.enable_load_extension(False)
        self.conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH,1_000_000)
        self.conn.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH,30_000)
        self.conn.setlimit(sqlite3.SQLITE_LIMIT_COLUMN,100)
        self.conn.execute('BEGIN')
        self.conn.execute('SELECT COUNT(*) FROM dataset_metadata').fetchone()
        self.max_rows=max_rows; self.timeout_seconds=timeout_seconds
        self.denied=None
        self.conn.set_authorizer(self._authorize)

    # 允许指定表和函数，拒绝其他操作
    def _authorize(self,action,arg1,arg2,database,source):
        if action==sqlite3.SQLITE_SELECT:
            return sqlite3.SQLITE_OK
        if action==sqlite3.SQLITE_READ and database=='main' and arg1 in ALLOWED_TABLES:
            return sqlite3.SQLITE_OK
        if action==sqlite3.SQLITE_FUNCTION and (arg2 or '').lower() in FUNCTIONS:
            return sqlite3.SQLITE_OK
        self.denied=f'禁止的数据库操作/对象/函数：{action}/{arg1}/{arg2}'
        return sqlite3.SQLITE_DENY

    def close(self):
        self.conn.close()

    def execute(self,sql,params):
        if not isinstance(sql,str) or not sql.strip() or len(sql)>30000:
            raise SQLRejected('SQL必须是非空且不超过30000字符的单条查询。')
        if not isinstance(params,dict) or any(not isinstance(k,str) or type(v) not in (str,int,float,type(None)) for k,v in params.items()):
            raise SQLRejected('params必须为命名参数到标量值的JSON对象。')
        try:
            json.dumps(params,allow_nan=False)
        except ValueError:
            raise SQLRejected('参数不能包含NaN或Infinity。')
        sql=sql.strip().rstrip(';').rstrip()
        begin=time.perf_counter();self.denied=None
        self.conn.set_progress_handler(lambda:int(time.perf_counter()-begin>self.timeout_seconds),1000)
        try:
            # 让SQLite自身解析，解析阶段的authorizer同时阻止写入、PRAGMA、ATTACH及越权表。
            plan=[list(r) for r in self.conn.execute('EXPLAIN QUERY PLAN '+sql,params).fetchall()]
            if self.denied:
                raise SQLRejected(self.denied)
            wrapped=f'SELECT * FROM (\n{sql}\n) AS __stayinsight_result LIMIT {self.max_rows+1}'
            cursor=self.conn.execute(wrapped,params)
            columns=[c[0] for c in cursor.description]
            if len(set(columns))!=len(columns):
                raise SQLRejected('结果列名重复，请为各列设置唯一别名。')
            rows=[dict(zip(columns,r)) for r in cursor.fetchmany(self.max_rows+1)]
            if len(json.dumps(rows,ensure_ascii=False))>250000:
                raise SQLRejected('结果文本过大，请缩减列数或范围。')
            return {'columns':columns,'rows':rows[:self.max_rows],'has_more':len(rows)>self.max_rows,
                    'returned_rows':min(len(rows),self.max_rows),'query_plan':plan,
                    'executed_sql':wrapped,'params':params,'elapsed_ms':round((time.perf_counter()-begin)*1000,3)}
        except sqlite3.Error as exc:
            if self.denied:
                raise SQLRejected(self.denied) from exc
            raise SQLRejected(str(exc)) from exc
        finally:
            self.conn.set_progress_handler(None,0)
