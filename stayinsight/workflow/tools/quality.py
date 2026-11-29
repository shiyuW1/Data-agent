"""Coverage checks for the documented static synthetic supply population."""
from contextlib import closing
from datetime import date
import sqlite3


def check_coverage(database,task,catalog):
    if not task.get('periods'):raise ValueError('缺少明确日期，须先澄清')
    checks=[]
    with closing(sqlite3.connect(database.resolve().as_uri()+'?mode=ro',uri=True)) as conn:
        for period in task['periods']:
            column=period['column'];start=date.fromisoformat(period['start']);end=date.fromisoformat(period['end'])
            if start>end:raise ValueError('日期顺序错误')
            if column in ('booking_date','stat_date'):
                lo,hi=catalog[column+'_range']
            elif column=='checkin_date':lo,hi=conn.execute('SELECT MIN(checkin_date),MAX(checkin_date) FROM fact_order').fetchone()
            else:raise ValueError('不支持的时间字段')
            if str(start)<lo or str(end)>hi:raise ValueError('日期超出数据覆盖范围')
            info={'column':column,'start':str(start),'end':str(end),'days':(end-start).days+1}
            if column=='stat_date':
                # Dimensions are static in this dataset; never assume this invariant for live data.
                filters=[];values=[]
                for name,value in task.get('filters',{}).items():
                    if name not in catalog['analysis_views']['v_availability_detail']['dimensions']:
                        raise ValueError('房态覆盖检查不支持的筛选字段：'+name)
                    candidates=value if isinstance(value,list) else [value]
                    if not candidates or any(type(v) not in (str,int,float) for v in candidates):raise ValueError('非法筛选值')
                    filters.append(name+' IN ('+','.join('?' for _ in candidates)+')');values.extend(candidates)
                where=(' AND '+' AND '.join(filters)) if filters else ''
                # View contains every static route in healthy generated data.
                route_sql='''SELECT COUNT(*) FROM dim_supply_route JOIN dim_agent USING(agent_id)
                  JOIN dim_hotel USING(hotel_id) WHERE 1=1'''+where
                routes=conn.execute(route_sql,values).fetchone()[0]
                actual=conn.execute('SELECT COUNT(*) FROM v_availability_detail WHERE stat_date BETWEEN ? AND ?'+where,
                                    [str(start),str(end),*values]).fetchone()[0]
                info.update(expected_rows=routes*info['days'],actual_rows=actual)
                if routes==0:raise ValueError('筛选未匹配供给路径')
                if actual!=info['expected_rows']:raise ValueError('房态日期/路径覆盖不完整，停止分析')
            else:info['limitation']='订单某天零记录不自动认定数据缺失；无独立入库水位证明'
            checks.append(info)
    return checks
