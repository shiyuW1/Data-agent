"""图表标签转义边界：特殊字符以原文传给Plotly，不得预转义成HTML实体；离线渲染真实Plotly HTML。"""
from pathlib import Path
import tempfile
import unittest

from stayinsight.workflow.tools.charts import render_chart
from stayinsight.workflow.tools.registry import ChartArgs


class FakeStore:
    def __init__(self, root): self.root = Path(root)
    def artifact(self, relative): return self.root / relative


class ChartLabelTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = FakeStore(temp.name)
        self.source = {
            'columns': ['name', 'value'],
            'rows': [{'name': 'A&B 代理', 'value': 1.5}, {'name': 'C&D', 'value': 2.0}],
            'units': {'value': 'CNY'}, 'summary': {},
        }
        self.args = ChartArgs(evidence_id='E1', chart_type='bar', x='name', y='value',
                              title='净利润 & 成本')

    def render(self):
        payload = render_chart(self.source, self.args, self.store, 'run_label', 'act_label')
        html = (self.store.root / payload['chart']).read_text(encoding='utf-8')
        return payload, html

    def test_special_characters_kept_raw_in_chart_data(self):
        _, html = self.render()
        # 预转义会把标签画成 A&amp;B；修复后数据中必须是原文。
        self.assertIn('A&B 代理', html)
        self.assertIn('净利润 & 成本', html)
        self.assertNotIn('A&amp;B', html)
        self.assertNotIn('净利润 &amp; 成本', html)

    def test_evidence_rows_and_spec_not_mutated(self):
        payload, _ = self.render()
        self.assertEqual(payload['rows'], self.source['rows'])
        self.assertEqual(payload['chart_spec']['title'], '净利润 & 成本')
        self.assertTrue(payload['complete'])

    def test_line_chart_also_keeps_raw_labels(self):
        self.args = ChartArgs(evidence_id='E1', chart_type='line', x='name', y='value',
                              title='趋势 & 对比')
        _, html = self.render()
        self.assertIn('A&B 代理', html)
        self.assertIn('趋势 & 对比', html)
        self.assertNotIn('趋势 &amp; 对比', html)


if __name__ == '__main__':
    unittest.main()