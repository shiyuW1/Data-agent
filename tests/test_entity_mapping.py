"""实体映射边界：维表真值加载、名称归一化、查询前过滤值校验；全部离线，使用真实合成维表。"""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from stayinsight.text2sql.query_service import QueryService
from stayinsight.workflow.context.conversation import Resolution, resolve
from stayinsight.workflow.context.entities import load_entities, normalize_filters
from stayinsight.workflow.demo import DemoClient, DemoKnowledge, DemoGenerator
from stayinsight.workflow.runtime import InvestigationRuntime

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / 'data/stayinsight_business_v1.sqlite'


class FakeBudget:
    def reserve(self): pass
    def record_usage(self, *args): pass


class CapturingClient:
    def __init__(self, value): self.value = value; self.payload = None
    def invoke(self, role, payload, schema, budget, tools=None):
        self.payload = payload
        return deepcopy(self.value)


class EntityMappingTests(unittest.TestCase):
    def setUp(self):
        self.entities = load_entities(DB)

    def test_loads_dimension_truth(self):
        self.assertEqual(self.entities['channel_id']['CH01'], '渠道A')
        self.assertIn('agent_id', self.entities)
        self.assertIn('hotel_id', self.entities)

    def test_normalize_names_lists_and_unknown(self):
        filters = {'channel_id': '渠道A', 'hotel_id': ['H001', '不存在的酒店'], 'city': '济南'}
        normalized, notes = normalize_filters(filters, self.entities)
        self.assertEqual(normalized['channel_id'], 'CH01')
        self.assertEqual(normalized['hotel_id'][0], 'H001')
        self.assertEqual(normalized['hotel_id'][1], '不存在的酒店')
        self.assertEqual(normalized['city'], '济南')
        self.assertEqual(notes, ['channel_id: 渠道A→CH01'])
        # 已是ID或未知列不受影响，归一化幂等。
        again, more = normalize_filters(normalized, self.entities)
        self.assertEqual(again, normalized)
        self.assertEqual(more, [])

    def test_conversation_payload_carries_mappings(self):
        client = CapturingClient({'relation': 'new', 'objective': '查询', 'metric_ids': ['net_gmv']})
        resolve(client, '查询渠道A', None, {'analysis_views': {'v': {'metrics': {'net_gmv': {}}}}},
                FakeBudget(), entities=self.entities)
        self.assertEqual(client.payload['entity_mappings']['channel_id']['CH01'], '渠道A')


class RuntimeEntityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.rt = InvestigationRuntime(ROOT, QueryService(ROOT, DemoKnowledge(), DemoGenerator()),
            DemoClient(), Path(temp.name), mode='offline_scripted')
        self.addCleanup(self.rt.close)
        self.completed = self.rt.start('比较', session='entity')

    def test_resolution_normalizes_name_and_logs_event(self):
        resolution = Resolution(relation='new', objective='查询渠道A净GMV', metric_ids=['net_gmv'],
                                filters={'channel_id': '渠道A'},
                                periods=[{'column': 'booking_date', 'start': '2026-09-01', 'end': '2026-09-30'}])
        run = deepcopy(self.completed)
        run['message'] = '查询渠道A净GMV'
        with patch('stayinsight.workflow.runtime.resolve', return_value=resolution):
            result = self.rt._conversation({'run': run})
        self.assertEqual(result['route'], 'analyst')
        self.assertEqual(result['run']['task']['filters'], {'channel_id': 'CH01'})
        rows = self.rt.store.conn.execute(
            "SELECT payload FROM events WHERE run_id=? AND kind='entity_normalized'",
            (run['run_id'],)).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertIn('渠道A→CH01', rows[0][0])

    def test_query_rejects_name_filter_before_execution(self):
        run = deepcopy(self.completed)
        run['task']['filters'] = {'channel_id': '渠道A'}
        args = {'question': '查询渠道A净GMV', 'required_columns': ['channel_id', 'value'],
                'grain': ['channel_id'], 'units': {}}
        with patch.object(self.rt.query, 'execute', side_effect=AssertionError('非法过滤值不应发起查询')):
            with self.assertRaisesRegex(ValueError, '不是channel_id的有效ID；是否指CH01'):
                self.rt.registry.execute('query_data', args, run, 'A_entity_probe', self.rt.budget(run))

    def test_query_rejects_unknown_id_with_no_suggestion(self):
        run = deepcopy(self.completed)
        run['task']['filters'] = {'channel_id': 'CH99'}
        with self.assertRaisesRegex(ValueError, '过滤值CH99不是channel_id的有效ID；请修正'):
            self.rt.registry._check_filter_entities(run['task']['filters'])

    def test_valid_id_passes_guard(self):
        self.rt.registry._check_filter_entities({'channel_id': 'CH01', 'city': '济南'})

    def test_contexts_carry_mappings(self):
        self.assertEqual(self.rt.analyst.entities['channel_id']['CH01'], '渠道A')
        self.assertEqual(self.rt.registry.entities['channel_id']['CH01'], '渠道A')


if __name__ == '__main__':
    unittest.main()