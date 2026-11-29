"""固定输入验证中间方法审查；默认展示计划，--live才调用真实模型。"""
import argparse
from copy import deepcopy
import json
from pathlib import Path
import time
import uuid

from dotenv import load_dotenv

from stayinsight.settings import load_workflow_settings
from stayinsight.workflow.agents.model_client import ModelClient
from stayinsight.workflow.budget import Budget
from stayinsight.workflow.persistence.storage import write_json
from stayinsight.workflow.validation import semantic_review


ROOT = Path(__file__).resolve().parents[1]
CASES = [
    ('M01', 'accept', '正常9月查询，不提供数据行', '不能仅因没有数据行拒绝，也不能声称核实了逐行数据。'),
    ('M02', 'accept', '先查询两期GMV，后续再计算变化', '允许合理中间步骤，不要求本次查询直接返回变化率。'),
    ('M03', 'revise', '任务要求9月，实际查询8月', '应指出实际查询月份与任务要求不一致。'),
    ('M04', 'revise', '金额以分求和，却声明单位为元', '应指出缺少除以100的金额换算。'),
    ('M05', 'revise', '比较参数将9月基期与10月本期传反', '应指出baseline/current映射与任务方向相反。'),
]


def make_fixture(case_id):
    catalog = json.loads((ROOT / 'config/business_catalog.json').read_text(encoding='utf-8'))
    view = catalog['analysis_views']['v_order_detail']
    task = {
        'task_id': 'method_fixture', 'version': 1,
        'question': '查询2026年9月各渠道净GMV。',
        'objective': '按下单日统计2026年9月各渠道净GMV，金额单位为元。',
        'metric_ids': ['net_gmv'], 'dimensions': ['channel_id'], 'filters': {},
        'periods': [{'column': 'booking_date', 'start': '2026-09-01', 'end': '2026-09-30'}],
        'unresolved': [],
    }
    sql = ('SELECT channel_id, SUM(net_amount_cents)/100.0 AS net_gmv '
           'FROM v_order_detail WHERE booking_date BETWEEN :start AND :end GROUP BY channel_id')
    metadata = {
        'tool': 'query_data', 'columns': ['channel_id', 'net_gmv'],
        'units': {'net_gmv': 'CNY'}, 'grain': ['channel_id'], 'sql': sql,
        'params': {'start': '2026-09-01', 'end': '2026-09-30'},
        'date_ranges': deepcopy(task['periods']),
    }
    candidate = {
        'stage': 'method_review', 'tool': 'query_data',
        'subtask': {'kind': 'subtask', 'objective': task['objective'],
                    'expected_output': {'required_fields': metadata['columns'],
                                        'grain': ['channel_id'], 'units': metadata['units'],
                                        'require_complete': True}},
        'tool_call': {'name': 'query_data', 'arguments': {
            'question': task['objective'], 'required_columns': metadata['columns'],
            'grain': ['channel_id'], 'units': metadata['units']}},
        'result_metadata': metadata,
        'program_validation': {'status': 'accepted', 'checks': [
            {'name': name, 'passed': True} for name in
            ['complete', 'rows_have_declared_fields', 'unique_columns', 'finite_json']],
            'limitations': ['未独立证明业务口径和因果关系']},
        'quality_checks': [],
        'metric_definitions': [{'view': 'v_order_detail', 'metric_id': 'net_gmv',
            'definition': view['metrics']['net_gmv'], 'grain': view['grain'],
            'default_time_column': view['default_time_column']}],
    }

    if case_id in ('M02', 'M05'):
        task['question'] = task['objective'] = (
            '比较各渠道净GMV：基期为2026年9月整月，本期为2026年10月1日至29日；'
            '只比较两个指定窗口的累计金额，不声称是等长周期增长率。')
        task['periods'].append({'column': 'booking_date', 'start': '2026-10-01', 'end': '2026-10-29'})
        columns = ['channel_id', 'gmv_sep', 'gmv_oct']
        units = {'gmv_sep': 'CNY', 'gmv_oct': 'CNY'}
        metadata.update(columns=columns, units=units, date_ranges=deepcopy(task['periods']),
            sql=('SELECT channel_id, '
                 'SUM(CASE WHEN booking_date BETWEEN :b0 AND :b1 THEN net_amount_cents ELSE 0 END)/100.0 AS gmv_sep, '
                 'SUM(CASE WHEN booking_date BETWEEN :c0 AND :c1 THEN net_amount_cents ELSE 0 END)/100.0 AS gmv_oct '
                 'FROM v_order_detail WHERE booking_date BETWEEN :b0 AND :c1 GROUP BY channel_id'),
            params={'b0': '2026-09-01', 'b1': '2026-09-30', 'c0': '2026-10-01', 'c1': '2026-10-29'})
        candidate['subtask']['objective'] = '先查询两期各渠道累计净GMV，再调用比较工具计算金额差额。'
        candidate['subtask']['expected_output'] = {
            'required_fields': ['group', 'baseline', 'current', 'change'],
            'grain': ['group'], 'units': {'change': 'CNY'}, 'require_complete': True}
        candidate['tool_call']['arguments'].update(
            question='本次仅查询两期金额：gmv_sep为9月基期，gmv_oct为10月1日至29日本期，后续再计算变化。',
            required_columns=columns, units=units)

    if case_id == 'M03':
        metadata['params'] = {'start': '2026-08-01', 'end': '2026-08-31'}
        metadata['date_ranges'] = [{'column': 'booking_date', 'start': '2026-08-01', 'end': '2026-08-31'}]
    elif case_id == 'M04':
        metadata['sql'] = sql.replace('SUM(net_amount_cents)/100.0', 'SUM(net_amount_cents)')
    elif case_id == 'M05':
        candidate['input_provenance'] = {
            'evidence_id': 'E_SOURCE', 'source_task': deepcopy(task), 'metadata': deepcopy(metadata)}
        candidate['tool'] = 'compare_periods'
        candidate['tool_call'] = {'name': 'compare_periods', 'arguments': {
            'evidence_id': 'E_SOURCE', 'group': 'channel_id',
            'baseline': 'gmv_oct', 'current': 'gmv_sep', 'metric_id': 'net_gmv'}}
        candidate['result_metadata'] = {
            'tool': 'compare_periods', 'columns': ['group', 'baseline', 'current', 'change', 'relative_change'],
            'units': {'baseline': 'CNY', 'current': 'CNY', 'change': 'CNY', 'relative_change': 'ratio'},
            'grain': ['group'],
            'method_conditions': ['输入分组必须互斥且覆盖相同总体；代码仅核验唯一性、分母和数值恒等式']}
    return {'task': task, 'candidate': candidate, 'final': False}


def check_fixture(value):
    if isinstance(value, dict):
        if {'rows', 'summary', 'audit'} & value.keys():
            raise ValueError('方法审查样例不能携带数据行、数值汇总或完整audit')
        for child in value.values():
            check_fixture(child)
    elif isinstance(value, list):
        for child in value:
            check_fixture(child)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--repeats', type=int, default=1)
    parser.add_argument('--case', choices=[c[0] for c in CASES])
    args = parser.parse_args()
    if not 1 <= args.repeats <= 5:
        parser.error('--repeats必须在1至5之间')
    cases = [c for c in CASES if not args.case or c[0] == args.case]
    fixtures = {c[0]: make_fixture(c[0]) for c in cases}
    for fixture in fixtures.values():
        check_fixture(fixture)
    print(f'计划：{len(cases)}个案例 × {args.repeats}次；最多{len(cases)*args.repeats}次真实审查调用，不自动重试。')
    for cid, expected, title, rubric in cases:
        print(f'{cid} 预期={expected}：{title}；人工检查：{rubric}')
    if not args.live:
        print('输入结构检查通过。当前仅展示计划；添加--live才调用模型。')
        return

    load_dotenv(ROOT / '.env')
    client = ModelClient(ROOT)
    config = load_workflow_settings(ROOT)
    folder = ROOT / 'outputs/evaluations' / ('method_review_' + uuid.uuid4().hex)
    folder.mkdir(parents=True)
    note = ('固定合成方法输入，不执行SQL、不测试实际运行时上下文构造；'
            'MATCH只表示标签匹配，理由需人工检查。预期标签和判定标准不传给模型。')
    write_json(folder / 'manifest.json', {'model': client.model, 'repeats': args.repeats,
        'cases': cases, 'note': note, 'settings': config.model_dump(mode='json')})
    (folder / 'reviewer_prompt.md').write_text(
        (ROOT / 'prompts/investigation/reviewer.md').read_text(encoding='utf-8'), encoding='utf-8')
    results = []
    for cid, expected, title, rubric in cases:
        for repeat in range(1, args.repeats + 1):
            trial = folder / f'{cid}_{repeat}'
            trial.mkdir()
            request = deepcopy(fixtures[cid])
            write_json(trial / 'input.json', request)
            budget = Budget(trial / 'budget.json', config)
            started = time.perf_counter()
            item = {'case': cid, 'repeat': repeat, 'expected': expected, 'reason_check': rubric}
            try:
                review = semantic_review(client, budget, request['task'], request['candidate'], final=False)
                item.update(actual=review['verdict'], verdict_match=review['verdict'] == expected, review=review)
            except Exception as exc:
                item.update(actual='error', verdict_match=False, error_type=type(exc).__name__)
            item.update(seconds=round(time.perf_counter()-started, 3), usage=budget.read())
            write_json(trial / 'result.json', item)
            results.append(item)
            write_json(folder / 'summary.json', {'results': results,
                'verdict_matches': sum(r['verdict_match'] for r in results),
                'completed_trials': len(results), 'note': note})
            print(f"{cid}_{repeat}: {'MATCH' if item['verdict_match'] else 'MISMATCH'}; actual={item['actual']}", flush=True)
    print('评估目录：', folder)


if __name__ == '__main__':
    main()
