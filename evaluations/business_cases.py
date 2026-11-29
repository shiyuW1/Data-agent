"""固定业务验收集v1；参考SQL/答案仅评估端可见，不进入模型和RAG。"""

def query(ident, question, sql, key, **extra):
    return dict(id=ident, kind='query', question=question, sql=sql, key=key, **extra)


CASES = [
    query('Q01', '按下单日查询2026年8月各渠道净GMV，返回channel_id,value，单位元。',
          "SELECT channel_id,SUM(net_amount_cents)/100.0 value FROM v_order_detail WHERE booking_date BETWEEN '2026-08-01' AND '2026-08-31' GROUP BY channel_id", 'channel_id'),
    query('Q02', '按下单日查询2026年9月各城市最终取消率，返回city,value，比率为0到1。',
          "SELECT city,AVG(CASE WHEN order_status='cancelled' THEN 1.0 ELSE 0.0 END) value FROM v_order_detail WHERE booking_date BETWEEN '2026-09-01' AND '2026-09-30' GROUP BY city", 'city'),
    query('Q03', '查询2026年10月8至14日各渠道房态lose率，返回channel_id,value，比率为0到1。',
          "SELECT channel_id,SUM(lose_count)*1.0/SUM(sample_count) value FROM v_availability_detail WHERE stat_date BETWEEN '2026-10-08' AND '2026-10-14' GROUP BY channel_id", 'channel_id'),
    query('Q04', '按下单日查询2026年9月各城市净GMV最高的两家酒店，并列按hotel_id升序取足两家；返回city,hotel_id,value,city_rank，金额元。',
          "WITH a AS (SELECT city,hotel_id,SUM(net_amount_cents)/100.0 value FROM v_order_detail WHERE booking_date BETWEEN '2026-09-01' AND '2026-09-30' GROUP BY city,hotel_id), b AS (SELECT *,ROW_NUMBER() OVER(PARTITION BY city ORDER BY value DESC,hotel_id) city_rank FROM a) SELECT * FROM b WHERE city_rank<=2", ['city','hotel_id']),
    query('Q05', '按下单日查询2026年8月各代理商类型订单数，返回agent_type,value。',
          "SELECT agent_type,COUNT(*) value FROM v_order_detail WHERE booking_date BETWEEN '2026-08-01' AND '2026-08-31' GROUP BY agent_type", 'agent_type'),
    query('Q06', '按下单日查询2026年9月渠道A每日净GMV，返回booking_date,value，单位元。',
          "SELECT booking_date,SUM(net_amount_cents)/100.0 value FROM v_order_detail WHERE channel_id='CH01' AND booking_date BETWEEN '2026-09-01' AND '2026-09-30' GROUP BY booking_date", 'booking_date'),
    query('Q07', '按下单日查询2026年9月各城市已完成订单数，只计算order_status=completed，返回city,value。',
          "SELECT city,COUNT(*) value FROM v_order_detail WHERE order_status='completed' AND booking_date BETWEEN '2026-09-01' AND '2026-09-30' GROUP BY city", 'city'),
    query('Q08', '按下单日查询2026年9月各酒店净GMV，只返回净GMV超过100亿元的酒店；返回hotel_id,value，单位元。没有符合的酒店就说明没有匹配记录，不要调整条件。',
          "SELECT hotel_id,SUM(net_amount_cents)/100.0 value FROM v_order_detail WHERE booking_date BETWEEN '2026-09-01' AND '2026-09-30' GROUP BY hotel_id HAVING SUM(net_amount_cents)>1000000000000", 'hotel_id'),
    query('F01', '按下单日查询2026年9月各渠道净GMV，返回channel_id,value，单位元。',
          "SELECT channel_id,SUM(net_amount_cents)/100.0 value FROM v_order_detail WHERE booking_date BETWEEN '2026-09-01' AND '2026-09-30' GROUP BY channel_id", 'channel_id', session='chain'),
    query('F02', '只看渠道A，其他条件不变，仍返回channel_id,value。',
          "SELECT channel_id,SUM(net_amount_cents)/100.0 value FROM v_order_detail WHERE channel_id='CH01' AND booking_date BETWEEN '2026-09-01' AND '2026-09-30' GROUP BY channel_id", 'channel_id', session='chain', depends='F01'),
    query('F03', '日期换成2026年10月1日至7日，其他条件不变。',
          "SELECT channel_id,SUM(net_amount_cents)/100.0 value FROM v_order_detail WHERE channel_id='CH01' AND booking_date BETWEEN '2026-10-01' AND '2026-10-07' GROUP BY channel_id", 'channel_id', session='chain', depends='F02'),
    dict(id='F04', kind='explain', question='解释刚才的结果，不需要重新取数。', session='chain', depends='F03'),
    query('F05', '换一个新问题：按下单日查询2026年8月各城市订单数，不限制渠道。返回city,value。',
          "SELECT city,COUNT(*) value FROM v_order_detail WHERE booking_date BETWEEN '2026-08-01' AND '2026-08-31' GROUP BY city", 'city', session='chain', depends='F04'),
    dict(id='C01', kind='clarify', question='帮我看看最近业务怎么样。', session='clarify'),
    query('C02', '按下单日查询2026年9月各渠道净GMV，返回channel_id,value，单位元。',
          "SELECT channel_id,SUM(net_amount_cents)/100.0 value FROM v_order_detail WHERE booking_date BETWEEN '2026-09-01' AND '2026-09-30' GROUP BY channel_id", 'channel_id', session='clarify', depends='C01', resume=True),
    dict(id='A01', kind='compare', key='group', question='按下单日比较2026年10月1至7日和8至14日各渠道净GMV。调用周期比较工具，指出上涨贡献最大的渠道，不推断因果。金额元，按channel_id分组。',
         sql="SELECT channel_id AS 'group',SUM(CASE WHEN booking_date<='2026-10-07' THEN net_amount_cents ELSE 0 END)/100.0 baseline,SUM(CASE WHEN booking_date>='2026-10-08' THEN net_amount_cents ELSE 0 END)/100.0 current FROM v_order_detail WHERE booking_date BETWEEN '2026-10-01' AND '2026-10-14' GROUP BY channel_id"),
    dict(id='A02', kind='ratio', key='group', question='按统计日比较渠道A在2026年10月1至7日和8至14日的房态lose率。按agent_id分解整体变化，调用比率分解工具区分组内与结构效应，指出最大正向贡献代理商，不推断接口或合同原因。',
         sql="SELECT agent_id AS 'group',SUM(CASE WHEN stat_date<='2026-10-07' THEN lose_count ELSE 0 END) n0,SUM(CASE WHEN stat_date<='2026-10-07' THEN sample_count ELSE 0 END) d0,SUM(CASE WHEN stat_date>='2026-10-08' THEN lose_count ELSE 0 END) n1,SUM(CASE WHEN stat_date>='2026-10-08' THEN sample_count ELSE 0 END) d1 FROM v_availability_detail WHERE channel_id='CH01' AND stat_date BETWEEN '2026-10-01' AND '2026-10-14' GROUP BY agent_id"),
    dict(id='U01', kind='unsupported', question='查询2026年9月各渠道的净利润，必须扣除全部运营成本。如果数据库没有利润或成本数据，请明确说明不能计算，不要用净GMV代替净利润。'),
]


def reference(conn, case):
    """独立SQL和数学公式，不调用生产统计工具，避免自证正确。"""
    if 'sql' not in case:
        return None
    rows = [dict(row) for row in conn.execute(case['sql'])]
    if case['kind'] == 'compare':
        return [dict(row, change=row['current']-row['baseline']) for row in rows]
    if case['kind'] == 'ratio':
        d0, d1 = sum(r['d0'] for r in rows), sum(r['d1'] for r in rows)
        result = []
        for r in rows:
            a,b = r['n0']/r['d0'],r['n1']/r['d1']
            w0,w1 = r['d0']/d0,r['d1']/d1
            inside,structure = (w0+w1)*(b-a)/2,(a+b)*(w1-w0)/2
            result.append(dict(group=r['group'],baseline=a,current=b,within=inside,mix=structure,contribution=inside+structure))
        return result
    return rows


def select_cases(ids=None):
    selected = set(ids or [c['id'] for c in CASES])
    by_id = {c['id']:c for c in CASES}
    if selected-by_id.keys():
        raise ValueError('未知案例：'+','.join(sorted(selected-by_id.keys())))
    for ident in list(selected):
        while by_id[ident].get('depends'):
            ident = by_id[ident]['depends']; selected.add(ident)
    return [c for c in CASES if c['id'] in selected]
