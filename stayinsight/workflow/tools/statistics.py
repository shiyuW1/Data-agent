"""General additive and ratio decomposition with explicit applicability checks."""
import math


def number(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError('需要有限数值，不接受NULL、布尔值或字符串')
    return value


def require_columns(rows, columns):
    missing = [c for c in columns if c not in rows[0]]
    if missing:
        raise ValueError('输入缺少列：' + ','.join(missing) + '；实际可用列：' + ','.join(map(str, rows[0]))
                         + '；请修正字段映射，或重新查询产出所需列')


def reject_total_row(rows, group, columns):
    """合计行会稀释分组贡献并使整体口径翻倍，且数值恒等式校验无法识破，必须显式拒绝。"""
    if len(rows) < 3: return
    for row in rows:
        if not any(row[c] != 0 for c in columns): continue
        others = [r for r in rows if r is not row]
        if all(math.isclose(row[c], sum(r[c] for r in others), rel_tol=1e-9, abs_tol=1e-9) for c in columns):
            raise ValueError('检测到疑似合计行：' + group + '=' + str(row[group])
                             + '，其各期数值等于其余分组之和；合计行会稀释分组贡献并使整体口径翻倍。'
                             '请剔除该行后重新调用，或用query_data单独产出整体汇总；不要把总计行与分组明细混在同一宽表')


def compare_periods(rows, group, baseline, current):
    if not rows: raise ValueError('没有可比较记录')
    require_columns(rows, [group, baseline, current])
    seen = set(); result = []
    for row in rows:
        key = str(row[group])
        if key in seen: raise ValueError('分组重复：需要宽表，每个分组一行且两期为独立列；'
                                         '若输入是含period列的长表，请先用query_data以CASE WHEN按期透视，或聚合到每分组一行再调用')
        seen.add(key); a, b = number(row[baseline]), number(row[current])
        result.append({'group': key, 'baseline': a, 'current': b, 'change': b-a,
                       'relative_change': (b-a)/abs(a) if a else None})
    reject_total_row(result, 'group', ['baseline', 'current'])
    total0 = sum(r['baseline'] for r in result); total1 = sum(r['current'] for r in result)
    return {'rows': result, 'summary': {'baseline': total0, 'current': total1, 'change': total1-total0},
            'columns': ['group', 'baseline', 'current', 'change', 'relative_change']}


def decompose_ratio(rows, group, numerator0, denominator0, numerator1, denominator1, bounded=True):
    if not rows: raise ValueError('没有可分解记录')
    if numerator0 == numerator1 and denominator0 == denominator1:
        raise ValueError('两期分子分母映射到相同列，无法区分基期与本期；'
                         '需要四个独立的周期字段，请先用query_data以CASE WHEN按期透视出n0,d0,n1,d1')
    require_columns(rows, [group, numerator0, denominator0, numerator1, denominator1])
    seen = set(); values = []
    for row in rows:
        key = str(row[group])
        if key in seen: raise ValueError('分组重复：比率分解需要宽表，每个分组一行，'
                                         'numerator0/denominator0/numerator1/denominator1为四个独立列；'
                                         '若输入是含period列的长表，请先用query_data以CASE WHEN按期透视，或聚合到每分组一行再调用')
        seen.add(key)
        n0,d0,n1,d1 = [number(row[k]) for k in [numerator0,denominator0,numerator1,denominator1]]
        if d0 <= 0 or d1 <= 0: raise ValueError('两期分母必须为正；新增/消失分组需单独处理，不能补零')
        if min(n0,n1)<0 or (bounded and (n0>d0 or n1>d1)): raise ValueError('分子不符合比率定义')
        values.append((key,n0,d0,n1,d1))
    reject_total_row(rows, group, [numerator0, denominator0, numerator1, denominator1])
    D0=sum(v[2] for v in values); D1=sum(v[4] for v in values)
    r0=sum(v[1] for v in values)/D0; r1=sum(v[3] for v in values)/D1
    output=[]
    for key,n0,d0,n1,d1 in values:
        a,b=n0/d0,n1/d1; w0,w1=d0/D0,d1/D1
        within=(w0+w1)/2*(b-a); mix=(a+b)/2*(w1-w0)
        output.append({'group':key,'baseline':a,'current':b,'weight0':w0,'weight1':w1,
                       'within':within,'mix':mix,'contribution':within+mix})
    if not math.isclose(sum(x['contribution'] for x in output), r1-r0, abs_tol=1e-10):
        raise ValueError('分解恒等式失败')
    return {'rows':output,'columns':list(output[0]),'summary':{'baseline':r0,'current':r1,'change':r1-r0,
            'within':sum(x['within'] for x in output),'mix':sum(x['mix'] for x in output)}}
