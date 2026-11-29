import unittest
from stayinsight.workflow.tools.statistics import compare_periods, decompose_ratio


def ratio_rows(with_total):
    # 复现bfa9756d运行：分组宽表尾部被UNION进ALL合计行。
    rows = [
        {'agent_id': 'A001', 'n0': 249, 'd0': 4372, 'n1': 201, 'd1': 4237},
        {'agent_id': 'A002', 'n0': 448, 'd0': 4659, 'n1': 1764, 'd1': 4800},
        {'agent_id': 'A003', 'n0': 399, 'd0': 4407, 'n1': 378, 'd1': 4303},
    ]
    if with_total:
        rows.append({'agent_id': 'ALL',
                     'n0': sum(r['n0'] for r in rows), 'd0': sum(r['d0'] for r in rows),
                     'n1': sum(r['n1'] for r in rows), 'd1': sum(r['d1'] for r in rows)})
    return rows


class TotalRowGuardTests(unittest.TestCase):
    def test_decompose_rejects_total_row_with_actionable_message(self):
        with self.assertRaises(ValueError) as ctx:
            decompose_ratio(ratio_rows(True), 'agent_id', 'n0', 'd0', 'n1', 'd1')
        message = str(ctx.exception)
        self.assertIn('ALL', message)
        self.assertIn('剔除', message)
        self.assertIn('合计行', message)

    def test_compare_rejects_total_row(self):
        rows = [{'g': 'a', 'v0': 10, 'v1': 20}, {'g': 'b', 'v0': 30, 'v1': 40},
                {'g': 'ALL', 'v0': 40, 'v1': 60}]
        with self.assertRaises(ValueError) as ctx:
            compare_periods(rows, 'g', 'v0', 'v1')
        self.assertIn('ALL', str(ctx.exception))

    def test_clean_wide_table_passes_and_contributions_hold(self):
        rows = ratio_rows(False)
        result = decompose_ratio(rows, 'agent_id', 'n0', 'd0', 'n1', 'd1')
        self.assertEqual(len(result['rows']), 3)
        top = max(result['rows'], key=lambda r: r['contribution'])
        self.assertEqual(top['group'], 'A002')
        self.assertAlmostEqual(sum(r['contribution'] for r in result['rows']),
                               result['summary']['change'], places=10)
        compared = compare_periods(
            [{'g': r['agent_id'], 'v0': r['n0'], 'v1': r['n1']} for r in rows], 'g', 'v0', 'v1')
        self.assertEqual(compared['summary']['current'], 2343)

    def test_total_row_detected_with_float_rounding(self):
        rows = ratio_rows(False)
        rows.append({'agent_id': 'ALL',
                     'n0': sum(r['n0'] for r in rows) + 1e-12, 'd0': sum(r['d0'] for r in rows),
                     'n1': sum(r['n1'] for r in rows), 'd1': sum(r['d1'] for r in rows)})
        with self.assertRaises(ValueError):
            decompose_ratio(rows, 'agent_id', 'n0', 'd0', 'n1', 'd1')

    def test_two_rows_and_zero_rows_not_flagged(self):
        # 两行互为对方之和属歧义情形，不拦截；全零行没有合计语义，不拦截。
        two = [{'g': 'a', 'n0': 5, 'd0': 10, 'n1': 6, 'd1': 12},
               {'g': 'b', 'n0': 5, 'd0': 10, 'n1': 6, 'd1': 12}]
        self.assertEqual(len(decompose_ratio(two, 'g', 'n0', 'd0', 'n1', 'd1')['rows']), 2)
        zeros = [{'g': str(i), 'n0': 0, 'd0': 10, 'n1': 0, 'd1': 12} for i in range(3)]
        self.assertEqual(len(decompose_ratio(zeros, 'g', 'n0', 'd0', 'n1', 'd1')['rows']), 3)

    def test_legitimate_group_not_flagged(self):
        rows = ratio_rows(False)
        rows[0]['n0'] += 1  # 破坏恰好相等关系，其余行不受影响
        result = decompose_ratio(rows, 'agent_id', 'n0', 'd0', 'n1', 'd1')
        self.assertEqual(len(result['rows']), 3)


if __name__ == '__main__':
    unittest.main()