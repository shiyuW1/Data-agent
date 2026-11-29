"""Tool schemas, scoped evidence access and the existing Text-to-SQL adapter."""
import json
from pydantic import Field
from stayinsight.workflow.contracts import Contract, Text, ChartSpec
from stayinsight.workflow.persistence.storage import file_hash
from ...text2sql.query_service import QueryRequest
from stayinsight.workflow.tools.statistics import compare_periods, decompose_ratio


class QueryArgs(Contract):
    question: Text
    required_columns: list[Text] = Field(default_factory=list)
    grain: list[Text] = Field(default_factory=list)
    units: dict[str, Text] = Field(default_factory=dict)


class CompareArgs(Contract):
    evidence_id: Text
    group: Text = Field(description='分组列；输入必须是宽表：每个分组一行，基期/本期为两个独立数值列；含period列的长表需先透视')
    baseline: Text = Field(description='基期数值列名，必须与current不同列')
    current: Text = Field(description='本期数值列名，必须与baseline不同列')
    metric_id: Text


class RatioArgs(Contract):
    evidence_id: Text
    group: Text = Field(description='分组列；输入必须是宽表：每个分组一行，含两期分子分母四个独立列，如agent_id,n0,d0,n1,d1；含period列的长表需先用query_data以CASE WHEN透视')
    numerator0: Text = Field(description='基期分子列名')
    denominator0: Text = Field(description='基期分母列名')
    numerator1: Text = Field(description='本期分子列名；不得与numerator0同列且denominator1与denominator0同列')
    denominator1: Text = Field(description='本期分母列名')
    metric_id: Text


class ReadArgs(Contract):
    evidence_id: Text
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=50, ge=1, le=100)


class ChartArgs(ChartSpec):
    # 展示配置继承ChartSpec（与expected_output.chart同源）；证据ID等执行信息由执行者填写。
    evidence_id: Text
    title: Text = Field(description='图表标题')


class Registry:
    # 统计工具的实际输出协议；输入字段可自定义，结果列名固定。
    output_contracts = {
        'compare_periods': {'columns':['group','baseline','current','change','relative_change'],
            'summary':['baseline','current','change'],
            'note':'group保存输入分组列的值；适用于可加总指标。结果不要另起字段别名。'},
        'decompose_ratio': {'columns':['group','baseline','current','weight0','weight1','within','mix','contribution'],
            'summary':['baseline','current','change','within','mix'],
            'note':'group保存输入分组列的值；baseline/current为两期比率，within/mix/contribution为比率差，不是百分点。输入分子分母保留在上游证据，不在结果列中。'}
    }
    schemas = {'query_data': QueryArgs, 'compare_periods': CompareArgs,
               'decompose_ratio': RatioArgs, 'read_evidence': ReadArgs, 'render_chart': ChartArgs}

    def __init__(self,query_service,evidence_store,catalog,store,*,max_result_rows=None,entities=None):
        self.query = query_service
        self.evidence = evidence_store
        self.catalog = catalog
        self.store = store
        self.max_result_rows = max_result_rows
        self.entities = entities or {}

    def _check_filter_entities(self,filters):
        """过滤值必须是维表ID；名称已在解析时归一化，这里拦截漏网名称与未知值，避免空结果重试循环。"""
        for column,value in filters.items():
            mapping=self.entities.get(column)
            if not mapping:continue
            names={name:ident for ident,name in mapping.items()}
            for item in (value if isinstance(value,list) else [value]):
                if isinstance(item,str) and item not in mapping:
                    hint='；是否指'+names[item]+'（'+item+'）' if item in names else ''
                    raise ValueError('过滤值'+item+'不是'+column+'的有效ID'+hint+'；请修正筛选对象后重新查询，不要原样重试')

    def descriptions(self):
        return {k: v.model_json_schema() for k,v in self.schemas.items()}

    def execute(self, name, arguments, run, action_id, budget):
        if name not in self.schemas: raise ValueError('未知工具')
        args = self.schemas[name].model_validate(arguments)
        if name == 'query_data':
            if file_hash(self.query.database) != run['dataset_version']: raise ValueError('数据库版本已变化')
            self._check_filter_entities(run['task'].get('filters',{}))
            from stayinsight.workflow.tools.quality import check_coverage
            quality=check_coverage(self.query.database,run['task'],self.catalog)
            question = args.question + '\n必须遵守当前任务约定：' + json.dumps(run['task'], ensure_ascii=False)
            allowance = min(self.query.settings['max_attempts'], budget.remaining())
            budget.reserve(allowance)
            outcome = self.query.execute(QueryRequest(question=question, required_columns=args.required_columns,
                                                     require_complete=True, max_model_calls=allowance,
                                                      max_result_rows=self.max_result_rows))
            budget.refund(allowance-outcome.result['model_calls'])
            budget.record_usage('text2sql', outcome.result.get('usage', []))
            r=outcome.result
            if r['status'] != 'completed':
                return {'tool':name,'complete':False,'status':r['status'],'message':r['message'], 'audit':outcome.__dict__}
            if file_hash(self.query.database) != run['dataset_version']: raise ValueError('查询期间数据库版本变化')
            return {'tool':name,'complete':r['complete'],'rows':r['query_result']['rows'],
                    'columns':r['query_result']['columns'],'units':args.units,'grain':args.grain,
                    'sql':r['sql'],'params':r['params'],'date_ranges':r['date_ranges'],
                    'audit':outcome.__dict__, 'quality_checks':quality, 'summary':{}}
        record = self.evidence.read(run, args.evidence_id, allow_pending=True)
        source = record['payload']
        if name == 'read_evidence':
            rows = source.get('rows', [])
            if args.offset > len(rows): raise ValueError('读取偏移超出证据行数')
            view = {'tool': name, 'evidence_id': args.evidence_id,
                    'columns': source.get('columns', []), 'units': source.get('units', {}),
                    'summary': source.get('summary', {}), 'rows': [],
                    'total_rows': len(rows), 'offset': args.offset, 'shown_rows': 0,
                    'result_complete': bool(source.get('complete')), 'is_preview': True,
                    'next_offset': None}
            if len(json.dumps(view, ensure_ascii=False)) > 7500:
                raise ValueError('证据元数据过大，请请求更精简的汇总证据')
            for row in rows[args.offset:args.offset + args.limit]:
                view['rows'].append(row)
                if len(json.dumps(view, ensure_ascii=False)) > 7500:
                    view['rows'].pop(); break
            if not view['rows'] and args.offset < len(rows):
                raise ValueError('单行证据过大，请请求更少字段的结果')
            shown = len(view['rows']); end = args.offset + shown
            view.update(shown_rows=shown, is_preview=args.offset != 0 or end < len(rows),
                        next_offset=end if end < len(rows) else None)
            return view
        if name == 'render_chart':
            from stayinsight.workflow.tools.charts import render_chart
            return render_chart(source, args, self.store, run['run_id'], action_id)
        metrics = {k:v for info in self.catalog['analysis_views'].values() for k,v in info['metrics'].items()}
        metric=metrics.get(args.metric_id)
        if metric is None: raise ValueError('未知指标')
        if name == 'compare_periods':
            if metric['metric_type'] != 'additive': raise ValueError('加总分解仅适用于可加总指标')
            result=compare_periods(source['rows'], args.group, args.baseline, args.current)
            units={k:metric['unit'] for k in ['baseline','current','change']}; units['relative_change']='ratio'
        else:
            if metric['metric_type'] != 'ratio': raise ValueError('比率分解仅适用于目录中的比率指标')
            result=decompose_ratio(source['rows'],args.group,args.numerator0,args.denominator0,
                                   args.numerator1,args.denominator1,metric.get('bounded_ratio',False))
            units={k:metric['unit'] for k in ['baseline','current','within','mix','contribution']}
        return {**result,'tool':name,'complete':True,'units':units,'grain':['group'],
                'method_conditions':['输入分组必须互斥且覆盖相同总体；代码仅核验唯一性、分母和数值恒等式']}
