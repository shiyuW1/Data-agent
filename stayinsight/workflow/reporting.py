"""Deterministic report renderer. Model findings cannot change evidence values."""
import json
import os
from html import escape
from stayinsight.workflow.persistence.storage import write_json


def report(run,evidence_store,store,budget):
    """渲染 runtime._report 已筛选的证据与结论。"""
    def cell(v): return str(v).replace('|','\\|').replace('\n',' ')
    base=store.artifact('runs/'+run['run_id']);base.mkdir(parents=True,exist_ok=True)
    def relative(path):return os.path.relpath(store.artifact(path),base).replace('\\','/')
    lines=['# StayInsight 调查报告',f"状态：{run['status']}",'',run['task'].get('question',run.get('original_question','')),
           '', '数据来源：合成SQLite业务库；统计贡献不等于业务因果。', '', '## 主要发现']
    for f in run['findings']:
        lines.append(f"- [{f['claim_type']}] {f['claim']}（证据：{', '.join(f['evidence_ids'])}）")
        for limitation in f.get('limitations',[]):lines.append('  - 限制：'+limitation)
    if not run['findings']:
        lines.append('请求的指标不在数据目录支持范围内，无法计算；未使用替代指标或估计值。'
                     if run['status']=='unsupported' else '尚无通过最终审查的结论。')
    lines+=['','## 证据']
    chart_links=[]
    for eid,meta in run['evidence'].items():
        record=evidence_store.read(run,eid);p=record['payload'];columns=p.get('columns',[])
        lines+=['',f'### {eid} · {p["tool"]}', '单位：'+json.dumps(p.get('units',{}),ensure_ascii=False)]
        if p.get('chart'):
            lines.append('[交互图表]('+relative(p['chart'])+')')
            chart_links.append('<p><a href="'+escape(relative(p['chart']))+'">交互图表</a></p>')
        if columns:
            lines+=['|'+'|'.join(map(cell,columns))+'|','|'+'|'.join('---' for _ in columns)+'|']
            for row in p.get('rows',[])[:20]:lines.append('|'+'|'.join(cell(row.get(c)) for c in columns)+'|')
            if len(p.get('rows',[]))>20:lines.append('报告仅预览20行；完整结果见证据JSON。')
        lines.append('[完整证据]('+relative(meta['path'])+')')
    lines+=['','## 限制与未解决问题']
    for value in run.get('unresolved',[])+run.get('failures',[]):lines.append('- '+str(value))
    lines+=['- 语义审查不保证所有口径和业务推断正确。','', '## 执行统计',
            '```json',json.dumps(budget.read(),ensure_ascii=False,indent=2),'```']
    text='\n'.join(lines)
    (base/'report.md').write_text(text,encoding='utf-8')
    # Escaped static text plus local links; do not render model-provided HTML.
    charts=''.join(chart_links)
    (base/'report.html').write_text('<meta charset="utf-8"><title>StayInsight</title>'+charts+'<pre style="white-space:pre-wrap">'+escape(text)+'</pre>',encoding='utf-8')
    write_json(base/'result.json',run)
    return str(base/'report.md')
