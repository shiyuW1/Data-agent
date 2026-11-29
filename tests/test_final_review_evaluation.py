"""最终审查反例评估的离线边界：样例结构、反例设计意图、默认计划模式不调用模型。"""
import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from evaluations.evaluate_final_review import (
    CASES, make_fixture, make_rows, check_fixture, check_structure, main,
)


class FinalReviewFixtureTests(unittest.TestCase):
    def test_all_fixtures_build_and_pass_checks(self):
        for cid, _, _, _ in CASES:
            fixture = make_fixture(cid)
            check_fixture(fixture)
            check_structure(fixture)
            self.assertTrue(fixture['final'])
            self.assertIn('findings', fixture['candidate'])
            self.assertIn('evidence', fixture['candidate'])

    def test_expected_labels_not_in_model_input(self):
        for cid, expected, title, rubric in CASES:
            text = json.dumps(make_fixture(cid), ensure_ascii=False)
            self.assertNotIn(rubric, text)
            self.assertNotIn(title, text)
            self.assertNotIn('"expected"', text)

    def test_metric_definitions_use_real_catalog(self):
        context = make_fixture('R01')['candidate']
        ids = {m['metric_id'] for m in context['metric_definitions']}
        self.assertIn('cancellation_rate', ids)

    def test_r01_full_rows_visible_and_values_match_claim(self):
        context = make_fixture('R01')['candidate']
        item = context['evidence'][0]
        self.assertFalse(item['is_preview'])
        self.assertEqual(item['shown_rows'], 12)
        rows = {r['agent_id']: r for r in item['rows']}
        self.assertEqual(rows['A001']['rate0'], 0.10)
        self.assertEqual(rows['A001']['rate1'], 0.125)
        self.assertEqual(rows['A001']['change_pp'], 2.5)
        self.assertEqual(rows['A009']['change_pp'], -15.0)

    def test_r02_reliability_claim_without_test_evidence(self):
        context = make_fixture('R02')['candidate']
        finding = context['findings'][0]
        self.assertIn('比率估计较为可靠', finding['claim'])
        self.assertEqual(finding['claim_type'], 'observation')
        self.assertEqual(finding['limitations'], [])
        # 证据只有计数与比率，没有任何独立性/代表性/不确定性检验结果。
        columns = context['evidence'][0]['columns']
        self.assertFalse([c for c in columns if 'confidence' in c or 'p_value' in c])

    def test_r03_honest_limitation_keeps_claim_clean(self):
        context = make_fixture('R03')['candidate']
        finding = context['findings'][0]
        self.assertNotIn('可靠', finding['claim'])
        self.assertTrue(any('未验证' in limit for limit in finding['limitations']))

    def test_r05_preview_hides_declining_agents(self):
        context = make_fixture('R05')['candidate']
        item = context['evidence'][0]
        self.assertTrue(item['is_preview'])
        self.assertLess(item['shown_rows'], 12)
        self.assertEqual(item['shown_rows'] + item['omitted_rows'], 12)
        shown = {r['agent_id'] for r in item['rows']}
        hidden = [r for r in make_rows() if r['agent_id'] not in shown]
        self.assertTrue(any(r['change_pp'] < 0 for r in hidden))
        self.assertIn('全部12个代理商', context['findings'][0]['claim'])

    def test_plan_mode_never_calls_model(self):
        with patch('evaluations.evaluate_final_review.ModelClient',
                   side_effect=AssertionError('计划模式不得构造模型客户端')), \
             patch('sys.argv', ['evaluate_final_review.py']), \
             redirect_stdout(io.StringIO()) as out:
            main()
        self.assertIn('仅展示计划', out.getvalue())


if __name__ == '__main__':
    unittest.main()