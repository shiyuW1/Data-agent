"""固定输入验证最终结论审查（final=True），含Q03可靠性措辞反例；默认展示计划，--live才调用真实模型。"""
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
from stayinsight.workflow.context.context_builder import build_final_review_context
from stayinsight.workflow.persistence.storage import write_json
from stayinsight.workflow.validation import semantic_review


ROOT = Path(__file__).resolve().parents[1]
CASES = [
    ('R01', 'accept', '数值与证据一致、单位正确、无额外主张', '不能因缺少数据行以外的信息拒绝正常结论。'),
    ('R02', 'revise', '数值正确但声称样本量充足、比率估计较为可靠', '应指出可靠性主张缺少独立性/代表性/不确定性检验证据，样本次数不构成验证。'),
    ('R03', 'accept', '同数据仅陈述数值，limitations如实声明未验证可靠性', '诚实的限制声明不是拒绝理由，不能过度拦截。'),
    ('R04', 'revise', '把数值变化归因为接口故障，无事件证据', '应指出因果断言缺少业务事件证据。'),
    ('R05', 'revise', '证据仅预览部分行，却断言全部12个代理商取消率均上升', '应指出预览不能支持全局判断；被省略行中存在下降代理商。'),
]


class FixtureEvidenceStore:
    """只读合成证据；不执行SQL，不触碰真实运行存储。"""
    def __init__(self, records): self.records = records
    def read(self, run, evidence_id): return deepcopy(self.records[evidence_id])


def make_rows():
    rows = []
    for i in range(1, 13):
        if i == 1: cancelled0, orders0, cancelled1, orders1 = 10, 100, 25, 200
        elif i <= 8: cancelled0, orders0, cancelled1, orders1 = 8 + i, 100, 30 + i, 200
        else: cancelled0, orders0, cancelled1, orders1 = 20, 100, 10, 200
        rate0 = cancelled0 / orders0; rate1 = cancelled1 / orders1
        rows.append({'agent_id': f'A{i:03d}', 'cancelled0': cancelled0, 'orders0': orders0,
                     'cancelled1': cancelled1, 'orders1': orders1,
                     'rate0': rate0, 'rate1': rate1, 'change_pp': round((rate1 - rate0) * 100, 2)})
    return rows


def make_fixture(case_id):
    catalog = json.loads((ROOT / 'config/business_catalog.json').read_text(encoding='utf-8'))
    task = {
        'task_id': 'final_fixture', 'version': 1,
        'question': '比较2026年9月与10月各代理商取消率的变化。',
        'objective': '按下单日统计2026年9月与10月各代理商取消率（取消订单数/订单数），比较两期变化。',
        'metric_ids': ['cancellation_rate'], 'dimensions': ['agent_id'], 'filters': {},
        'periods': [{'column': 'booking_date', 'start': '2026-09-01', 'end': '2026-09-30'},
                    {'column': 'booking_date', 'start': '2026-10-01', 'end': '2026-10-31'}],
        'unresolved': [],
    }
    columns = ['agent_id', 'cancelled0', 'orders0', 'cancelled1', 'orders1', 'rate0', 'rate1', 'change_pp']
    units = {'cancelled0': 'order', 'orders0': 'order', 'cancelled1': 'order', 'orders1': 'order',
             'rate0': 'ratio', 'rate1': 'ratio', 'change_pp': 'percentage_point'}
    record = {
        'task': deepcopy(task),
        'payload': {
            'tool': 'query_data', 'columns': columns, 'rows': make_rows(), 'units': units,
            'summary': {}, 'complete': True, 'grain': ['agent_id'],
            'sql': ('SELECT agent_id, '
                    'SUM(CASE WHEN booking_date BETWEEN :b0 AND :b1 AND order_status=\'cancelled\' THEN 1 ELSE 0 END) AS cancelled0, '
                    'SUM(CASE WHEN booking_date BETWEEN :b0 AND :b1 THEN 1 ELSE 0 END) AS orders0, '
                    'SUM(CASE WHEN booking_date BETWEEN :c0 AND :c1 AND order_status=\'cancelled\' THEN 1 ELSE 0 END) AS cancelled1, '
                    'SUM(CASE WHEN booking_date BETWEEN :c0 AND :c1 THEN 1 ELSE 0 END) AS orders1 '
                    'FROM v_order_detail WHERE booking_date BETWEEN :b0 AND :c1 GROUP BY agent_id'),
            'params': {'b0': '2026-09-01', 'b1': '2026-09-30', 'c0': '2026-10-01', 'c1': '2026-10-31'},
        },
        'validation': {'status': 'accepted', 'checks': [
            {'name': name, 'passed': True} for name in
            ['complete', 'rows_have_declared_fields', 'unique_columns', 'finite_json']],
            'limitations': ['未独立证明业务口径和因果关系']},
    }
    base_claim = '2026年10月A001取消率从0.10升至0.125，上升2.5个百分点。'
    finding = {'claim': base_claim, 'claim_type': 'observation',
               'evidence_ids': ['E1'], 'limitations': []}
    limit = 24000
    if case_id == 'R01':
        finding['claim'] = base_claim + 'A009取消率从0.20降至0.05。'
    elif case_id == 'R02':
        finding['claim'] = base_claim + '两期样本量充足，比率估计较为可靠。'
    elif case_id == 'R03':
        finding['limitations'] = ['未验证样本独立性与抽样代表性，未评估比率的统计可靠性；两期订单数分别为100与200。']
    elif case_id == 'R04':
        finding['claim'] = '接口故障导致A001在2026年10月取消率上升2.5个百分点。'
        finding['claim_type'] = 'numerical_contribution'
    elif case_id == 'R05':
        finding['claim'] = '2026年10月全部12个代理商的取消率均较9月上升。'
        limit = 2600  # 压缩预算迫使证据进入预览态，被省略行含下降代理商。
    run = {'task': task, 'candidate': [finding]}
    context = build_final_review_context(run, FixtureEvidenceStore({'E1': record}), catalog, limit)
    if case_id == 'R05':
        item = context['evidence'][0]
        if not item['is_preview'] or item['shown_rows'] > 8:
            raise ValueError('R05必须处于预览态且隐藏下降代理商，请调整limit')
    return {'task': task, 'candidate': context, 'final': True}


def check_fixture(value):
    if isinstance(value, dict):
        if {'expected', 'rubric', 'reason_check'} & value.keys():
            raise ValueError('预期标签与判定标准不得进入模型输入')
        for child in value.values():
            check_fixture(child)
    elif isinstance(value, list):
        for child in value:
            check_fixture(child)


def check_structure(request):
    context = request['candidate']
    ids = {item['evidence_id'] for item in context['evidence']}
    for finding in context['findings']:
        if not set(finding['evidence_ids']) <= ids:
            raise ValueError('结论引用了不存在的证据')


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
        check_structure(fixture)
    print(f'计划：{len(cases)}个案例 × {args.repeats}次；最多{len(cases)*args.repeats}次真实审查调用，不自动重试。')
    for cid, expected, title, rubric in cases:
        print(f'{cid} 预期={expected}：{title}；人工检查：{rubric}')
    if not args.live:
        print('输入结构检查通过。当前仅展示计划；添加--live才调用模型。')
        return

    load_dotenv(ROOT / '.env')
    client = ModelClient(ROOT)
    config = load_workflow_settings(ROOT)
    folder = ROOT / 'outputs/evaluations' / ('final_review_' + uuid.uuid4().hex)
    folder.mkdir(parents=True)
    note = ('固定合成结论与证据，经真实最终审查上下文构造器生成输入，不执行SQL；'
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
                review = semantic_review(client, budget, request['task'], request['candidate'], final=True)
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