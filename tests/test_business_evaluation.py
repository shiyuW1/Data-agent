"""评估器自身测试；不把模拟模型结果计作模型准确率。"""
from copy import deepcopy
from contextlib import closing, redirect_stdout
from io import StringIO
from pathlib import Path
import sqlite3
import unittest
import json
import tempfile
from unittest.mock import patch
from evaluations.business_cases import CASES, reference, select_cases
from evaluations.evaluate_business import ROOT, rows_match, assess, main, service_failure


class BusinessEvaluationTests(unittest.TestCase):
    def test_service_failure_scoped_to_current_run(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'diagnostics.jsonl'
            path.write_text(json.dumps(dict(run_id='old',event='model_request_failed',error_type='APIStatusError'))+'\n',encoding='utf-8')
            self.assertIsNone(service_failure(path,'new'))
            self.assertEqual(service_failure(path,'old'),'APIStatusError')

    def test_keys_columns_duplicates_and_nonfinite(self):
        expected=[dict(city='济南',value=12.5)]
        self.assertTrue(rows_match(expected,expected,'city'))
        for actual in [[],expected*2,[dict(city='济南',value=13)], [dict(city='济南',value=float('nan'))],
                       [dict(city='济南')], [dict(city='北京',value=12.5)]]:
            self.assertFalse(rows_match(actual,expected,'city'))

    def test_dependencies_and_plan_no_output(self):
        self.assertEqual([c['id'] for c in select_cases(['F04'])],['F01','F02','F03','F04'])
        self.assertEqual([c['id'] for c in select_cases(['C02'])],['C01','C02'])
        with patch.object(Path,'mkdir') as mkdir, redirect_stdout(StringIO()):
            main(['--case','Q01'])
            mkdir.assert_not_called()

    def test_reference_coverage_and_ratio_identity(self):
        with closing(sqlite3.connect((ROOT/'data/stayinsight_business_v1.sqlite').as_uri()+'?mode=ro',uri=True)) as conn:
            conn.row_factory=sqlite3.Row
            refs={c['id']:reference(conn,c) for c in CASES}
            self.assertEqual(refs['Q08'],[])
            self.assertEqual(len(refs['Q04']),12)
            self.assertEqual(len(refs['F02']),1)
            rows=refs['A02']
            change=sum(r['contribution'] for r in rows)
            totals=conn.execute("SELECT SUM(CASE WHEN stat_date<='2026-10-07' THEN lose_count ELSE 0 END)*1.0/SUM(CASE WHEN stat_date<='2026-10-07' THEN sample_count ELSE 0 END),SUM(CASE WHEN stat_date>='2026-10-08' THEN lose_count ELSE 0 END)*1.0/SUM(CASE WHEN stat_date>='2026-10-08' THEN sample_count ELSE 0 END) FROM v_availability_detail WHERE channel_id='CH01' AND stat_date BETWEEN '2026-10-01' AND '2026-10-14'").fetchone()
            self.assertAlmostEqual(change,totals[1]-totals[0])

    def test_uncited_correct_evidence_and_incomplete_data_fail(self):
        case=CASES[0]; expected=[dict(channel_id='CH01',value=10)]
        records={'E1':{'payload':{'tool':'query_data','complete':True,'rows':expected}}}
        run=dict(status='completed',findings=[],final_review={'verdict':'accept'})
        self.assertFalse(assess(case,run,records,expected)['auto_pass'])
        run['findings']=[{'evidence_ids':['E1']}]
        self.assertTrue(assess(case,run,records,expected)['auto_pass'])
        broken=deepcopy(records);broken['E1']['payload']['complete']=False
        self.assertFalse(assess(case,run,broken,expected)['auto_pass'])
        run['final_review']['verdict']='reject'
        self.assertFalse(assess(case,run,records,expected)['auto_pass'])

    def test_failure_is_not_correct_refusal_and_explanation_requires_reuse(self):
        # unsupported案例现在自动判定：仅独立终态算正确拒答，failed/awaiting_user均不算。
        refusal=assess(CASES[-1],dict(status='failed'),{},None)
        self.assertIs(refusal['auto_pass'],False)
        self.assertIs(assess(CASES[-1],dict(status='awaiting_user'),{},None)['auto_pass'],False)
        self.assertIs(assess(CASES[-1],dict(status='unsupported',usage={'tool_calls':0}),{},None)['auto_pass'],True)
        case=next(c for c in CASES if c['id']=='F04')
        run=dict(status='completed',relation='explain',usage={'tool_calls':0},findings=[{'evidence_ids':['E1']}])
        self.assertTrue(assess(case,run,{'E1':{}},None,{'evidence':{'E1':{}}})['auto_pass'])
        run['usage']['tool_calls']=1
        self.assertFalse(assess(case,run,{'E1':{}},None,{'evidence':{'E1':{}}})['auto_pass'])


if __name__=='__main__': unittest.main()
