"""生成住宿分销合成业务库。仅标准库，不连接网络，不读取真实业务资料。"""
import argparse
from collections import Counter
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import random
import sqlite3

START=date(2026,8,1)
END=date(2026,10,29)
AS_OF=date(2026,11,10)
SEED=20261111


def days(start,end):
    return [start+timedelta(days=i) for i in range((end-start).days+1)]


def create_database(path, schema_path, seed=SEED):
    rng=random.Random(seed)
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    # 拒绝覆盖已有库。
    with path.open('xb'):
        pass
    conn=sqlite3.connect(path)
    try:
        conn.executescript(Path(schema_path).read_text(encoding='utf-8-sig'))
        with conn:
            calendar=[(str(d),d.year,d.month,d.isoweekday(),int(d.weekday()>=5),int(date(2026,10,1)<=d<=date(2026,10,7))) for d in days(START,AS_OF)]
            conn.executemany('INSERT INTO dim_date VALUES (?,?,?,?,?,?)',calendar)
            agents=[(f'A{i:03d}',f'模拟代理商{i:02d}','一手' if i%3==1 else '二手',['华东','华北','华南'][i%3]) for i in range(1,13)]
            conn.executemany('INSERT INTO dim_agent VALUES (?,?,?,?)',agents)
            conn.executemany('INSERT INTO dim_channel VALUES (?,?,?)',[
                ('CH01','渠道A','综合旅行'),('CH02','渠道B','企业差旅'),('CH03','渠道C','本地生活'),('CH04','渠道D','会员分销')])
            cities=['北京','上海','杭州','成都','广州','济南']
            hotels=[(f'H{i:03d}',f'模拟{cities[(i-1)%6]}酒店{i:02d}',cities[(i-1)%6],['经济型','舒适型','高档型'][(i-1)//12],
                     [18000,35000,65000][(i-1)//12]+rng.randint(-3000,6000)) for i in range(1,37)]
            conn.executemany('INSERT INTO dim_hotel VALUES (?,?,?,?,?)',hotels)
            hotel_map={h[0]:h for h in hotels}
            routes=[]
            for i,agent in enumerate(agents):
                # 每个代理商覆盖全部四渠道和每座城市各一家酒店。
                selected=[f'H{1+city+6*((i+city)%6):03d}' for city in range(6)]
                for ch in range(1,5):
                    for h in selected:
                        route=(f'R{len(routes)+1:04d}',agent[0],f'CH{ch:02d}',h,'预付' if rng.random()<.35 else '直连')
                        routes.append(route)
            conn.executemany('INSERT INTO dim_supply_route VALUES (?,?,?,?,?)',routes)
            orders=[]
            availability=[]
            agent_type={a[0]:a[2] for a in agents}
            for d in days(START,END):
                for route_id,agent,ch,hotel,mode in routes:
                    h=hotel_map[hotel]
                    campaign=h[2]=='杭州' and date(2026,10,1)<=d<=date(2026,10,7)
                    samples=rng.randint(40,180)
                    lose_rate=.045 if agent_type[agent]=='一手' else .085
                    lose_rate += .015 if mode=='预付' else 0
                    if agent=='A002' and ch=='CH01' and date(2026,10,8)<=d<=date(2026,10,14):
                        lose_rate += .28
                    lose=sum(rng.random()<lose_rate for _ in range(samples))
                    availability.append((str(d),route_id,samples,lose))
                    count=rng.choices([0,1,2,3,4],[.15,.35,.30,.15,.05])[0]
                    if d.weekday()>=5:
                        count+=rng.choice([0,1])
                    if campaign:
                        count+=3
                    for _ in range(count):
                        lead=rng.randint(1,7)
                        nights=rng.choices([1,2,3,4],[.55,.30,.10,.05])[0]
                        rooms=1 if rng.random()<.90 else 2
                        checkin=d+timedelta(days=lead)
                        checkout=checkin+timedelta(days=nights)
                        nightly=int(round(h[4]*rng.uniform(.85,1.20)*(1.15 if campaign else 1)))
                        amount=nightly*rooms*nights
                        cancellation=.10 if ch=='CH02' else .07
                        if ch=='CH02' and date(2026,10,15)<=d<=date(2026,10,21):
                            cancellation+=.25
                        cancelled=rng.random()<cancellation
                        orders.append((f'O{len(orders)+1:08d}',str(d),route_id,str(checkin),str(checkout),rooms,nights,amount,
                            'cancelled' if cancelled else 'completed',str(d+timedelta(days=rng.randint(0,lead))) if cancelled else None,
                            amount if cancelled else 0))
            conn.executemany('INSERT INTO fact_order VALUES (?,?,?,?,?,?,?,?,?,?,?)',orders)
            conn.executemany('INSERT INTO fact_availability_daily VALUES (?,?,?,?)',availability)
            metadata={'dataset_version':'business_synthetic_v1','seed':seed,'start_date':str(START),'end_date':str(END),
                'as_of_date':str(AS_OF),'synthetic':True,'currency':'CNY','money_unit':'cent',
                'availability_grain':'stat_date + route_id','order_grain':'one booking order',
                'warning':'合成数据，非任何企业正式数据或指标定义；订单与房态采样不存在逐条转化关系。'}
            conn.executemany('INSERT INTO dataset_metadata VALUES (?,?)',[(k,json.dumps(v,ensure_ascii=False)) for k,v in metadata.items()])
        conn.execute('ANALYZE')
        return validate_database(conn)
    finally:
        conn.close()


def validate_database(conn):
    checks={}
    checks['integrity']=conn.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
    checks['foreign_keys']=not conn.execute('PRAGMA foreign_key_check').fetchall()
    checks['no_future_checkout']=conn.execute('SELECT COUNT(*) FROM fact_order WHERE checkout_date>?',(str(AS_OF),)).fetchone()[0]==0
    checks['complete_daily_coverage']=conn.execute('SELECT COUNT(*) FROM fact_availability_daily').fetchone()[0]==90*conn.execute('SELECT COUNT(*) FROM dim_supply_route').fetchone()[0]
    checks['order_view_no_fanout']=conn.execute('SELECT COUNT(*),SUM(booked_amount_cents) FROM fact_order').fetchone()==conn.execute('SELECT COUNT(*),SUM(booked_amount_cents) FROM v_order_detail').fetchone()
    checks['availability_view_no_fanout']=conn.execute('SELECT COUNT(*),SUM(sample_count),SUM(lose_count) FROM fact_availability_daily').fetchone()==conn.execute('SELECT COUNT(*),SUM(sample_count),SUM(lose_count) FROM v_availability_detail').fetchone()
    tables=['dim_date','dim_agent','dim_channel','dim_hotel','dim_supply_route','fact_order','fact_availability_daily']
    counts={t:conn.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0] for t in tables}
    # 条件效应只作为生成器验收，不据此宣称真实业务因果关系。
    def lose(start,end):
        return conn.execute("SELECT SUM(lose_count)*1.0/SUM(sample_count) FROM v_availability_detail WHERE agent_id='A002' AND channel_id='CH01' AND stat_date BETWEEN ? AND ?",(start,end)).fetchone()[0]
    before,after=lose('2026-10-01','2026-10-07'),lose('2026-10-08','2026-10-14')
    checks['injected_lose_pattern']=after-before>.15
    def cancel(start,end):
        return conn.execute("SELECT AVG(CASE WHEN order_status='cancelled' THEN 1.0 ELSE 0 END) FROM v_order_detail WHERE channel_id='CH02' AND booking_date BETWEEN ? AND ?",(start,end)).fetchone()[0]
    cancel_before,cancel_after=cancel('2026-10-08','2026-10-14'),cancel('2026-10-15','2026-10-21')
    checks['injected_cancellation_pattern']=cancel_after-cancel_before>.15
    def demand(start,end):
        return conn.execute("SELECT COUNT(*) FROM v_order_detail WHERE city='杭州' AND booking_date BETWEEN ? AND ?",(start,end)).fetchone()[0]
    demand_before,demand_after=demand('2026-09-24','2026-09-30'),demand('2026-10-01','2026-10-07')
    checks['injected_demand_pattern']=demand_after>demand_before*1.5
    return {'checks':checks,'passed':all(checks.values()),'row_counts':counts,
        'generator_pattern_checks':{'A002_CH01_lose_rate':[before,after],
            'CH02_cancel_rate':[cancel_before,cancel_after],'Hangzhou_order_count':[demand_before,demand_after]}}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,help='默认data/stayinsight_business_v1.sqlite；已有文件拒绝覆盖')
    parser.add_argument('--seed',type=int,default=SEED)
    args=parser.parse_args()
    root=Path(__file__).resolve().parents[1]
    target=(args.output or root/'data/stayinsight_business_v1.sqlite').resolve()
    report=create_database(target,root/'sql/business_schema.sql',args.seed)
    report.update(database=str(target),seed=args.seed,sha256=hashlib.sha256(target.read_bytes()).hexdigest())
    report_path=target.with_suffix('.manifest.json')
    report_path.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False,indent=2))
    print('验收清单：',report_path)
    if not report['passed']:
        raise SystemExit(1)


if __name__=='__main__':
    main()
