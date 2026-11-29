"""Render only existing evidence; standalone HTML includes Plotly, no CDN required."""
import json
from stayinsight.workflow.contracts import ChartSpec
from stayinsight.workflow.tools.statistics import number


def render_chart(source,args,store,run_id,action_id):
    import plotly.graph_objects as go
    if args.x not in source['columns'] or args.y not in source['columns']: raise ValueError('图表字段不存在')
    rows=source['rows']
    if not rows or len(rows)>1000: raise ValueError('图表需要1至1000行完整数据')
    if args.sort_by:
        if args.sort_by not in source['columns']: raise ValueError('排序字段不存在：'+args.sort_by+'；可用列：'+','.join(source['columns']))
        numeric=all(type(r[args.sort_by]) in (int,float) for r in rows)
        rows=sorted(rows,key=lambda r:r[args.sort_by] if numeric else str(r[args.sort_by]),reverse=args.sort_descending)
    # 标签与标题以数据传给Plotly，由其在输出HTML时自行转义；提前escape会把&amp;等实体当普通文本画出来。
    x=[args.label_mapping.get(str(r[args.x]),str(r[args.x])) for r in rows];y=[number(r[args.y]) for r in rows]
    texts=[format(v,args.value_format) if args.value_format else str(v) for v in y] if args.show_values else None
    unit=source.get('units',{}).get(args.y,'未声明单位')
    if args.chart_type=='bar':
        trace=go.Bar(x=x,y=y,text=texts,textposition='auto') if texts else go.Bar(x=x,y=y)
    else:
        mode='lines+markers' if args.chart_type=='line' else 'markers'
        trace=go.Scatter(x=x,y=y,mode=mode+'+text',text=texts,textposition='top center') if texts else go.Scatter(x=x,y=y,mode=mode)
    fig=go.Figure(trace)
    fig.update_layout(title=args.title,xaxis_title=args.x_label or args.x,yaxis_title=args.y_label or args.y+' ('+unit+')')
    relative=f'runs/{run_id}/charts/{action_id}.html';path=store.artifact(relative)
    path.parent.mkdir(parents=True,exist_ok=True);fig.write_html(str(path),include_plotlyjs=True,auto_open=False)
    return {'tool':'render_chart','complete':True,'rows':rows,'columns':source['columns'],
            'units':source.get('units',{}),'summary':source.get('summary',{}),
            'chart':relative,'chart_spec':args.model_dump()}


def check_chart_delivery(run,records,requirement,store):
    """程序对照图表交付约定与实际产物；只检查约定中声明的非默认展示要求。

    证明的是产物与配置符合约定，不证明视觉效果清晰；交付验收仍应打开图表检查。
    """
    spec=ChartSpec.model_validate(requirement)
    required={'chart_type':spec.chart_type,'x':spec.x,'y':spec.y}
    for name in ('title','x_label','y_label','value_format','sort_by'):
        value=getattr(spec,name)
        if value is not None:required[name]=value
    if spec.label_mapping:required['label_mapping']=spec.label_mapping
    if spec.show_values:required['show_values']=True
    if spec.sort_by and not spec.sort_descending:required['sort_descending']=False
    charts=[eid for eid in run.get('subtask_submission',[]) if records[eid]['payload']['tool']=='render_chart']
    if not charts:
        raise ValueError('本子任务声明了图表交付约定，但提交中没有render_chart证据；数据表不能代替图表。请调用render_chart生成图表后提交图表证据ID')
    inputs=set(run.get('subtask_input_evidence_ids',[]))
    best=None
    for eid in charts:
        payload=records[eid]['payload'];gaps=[]
        path=store.artifact(payload['chart'])
        if not path.exists() or path.stat().st_size==0:gaps.append('图表文件缺失或为空：'+payload['chart'])
        applied=payload.get('chart_spec',{})
        for name,expected in required.items():
            actual=applied.get(name)
            if name=='label_mapping':
                # 允许执行者补充额外映射，但约定的每一项必须原样满足。
                missing={k:v for k,v in expected.items() if (actual or {}).get(k)!=v}
                if missing:gaps.append('标签映射缺少或不符合要求：'+json.dumps(missing,ensure_ascii=False))
            elif actual!=expected:
                gaps.append('要求'+name+'='+json.dumps(expected,ensure_ascii=False)+'，实际为'+json.dumps(actual,ensure_ascii=False))
        if inputs:
            ancestry=set();stack=list(records[eid].get('parents',[]))
            while stack:
                parent=stack.pop()
                if parent in ancestry:continue
                ancestry.add(parent);stack.extend(records.get(parent,{}).get('parents',[]))
            if not inputs&ancestry:gaps.append('图表未使用分析者指定的输入证据：'+','.join(sorted(inputs)))
        if not gaps:return
        if best is None or len(gaps)<len(best[1]):best=(eid,gaps)
    raise ValueError('图表已生成（证据ID '+best[0]+'），但不符合交付约定：'+'；'.join(best[1])
                     +'。请按差异修正展示配置后重新调用render_chart；数据无误时无需重新查询')