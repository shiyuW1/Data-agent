"""分析上下文预算与可见性测试；无需模型或数据库。"""
from copy import deepcopy
import json
import unittest

from stayinsight.workflow.context.context_builder import build_context


class EvidenceFixture:
    def __init__(self, records):
        self.records = records
        self.read_ids = []

    def read(self, run, eid):
        self.read_ids.append(eid)
        return self.records[eid]


def record(value='small', summary=None):
    return {'task': {}, 'validation': {'status': 'accepted'}, 'payload': {
        'tool': 'query_data', 'columns': ['value'], 'units': {},
        'rows': [{'value': value}], 'summary': summary or {}, 'complete': True}}


class ContextVisibilityTests(unittest.TestCase):
    def make_run(self, ids):
        return {'task': {}, 'evidence': {eid: {'method_status': 'accepted'} for eid in ids}}

    def check_partition(self, context, limit):
        shown = {e['id'] for e in context['evidence']}
        if context['last_tool_result']:
            shown.add(context['last_tool_result']['evidence_id'])
        omitted = set(context['omitted_evidence_ids'])
        self.assertFalse(shown & omitted)
        self.assertEqual(shown | omitted, set(context['available_evidence_ids']))
        self.assertLessEqual(len(json.dumps(context, ensure_ascii=False)), limit)

    def test_large_newest_does_not_hide_smaller_older(self):
        run = self.make_run(['old', 'new'])
        store = EvidenceFixture({'old':record(), 'new':record(summary={'text':'x'*5000})})
        context = build_context(run, store, {}, 1500)
        self.assertEqual([e['id'] for e in context['evidence']], ['old'])
        self.assertEqual(context['omitted_evidence_ids'], ['new'])
        self.check_partition(context, 1500)

    def test_recently_read_older_evidence_has_priority(self):
        run = self.make_run(['old', 'new'])
        store = EvidenceFixture({eid:record('x'*500) for eid in run['evidence']})
        normal = build_context(run, store, {}, 1500)
        self.assertEqual([e['id'] for e in normal['evidence']], ['new'])
        run['subtask_read_ids'] = ['old']
        priority = build_context(run, store, {}, 1500)
        self.assertEqual([e['id'] for e in priority['evidence']], ['old'])
        self.check_partition(priority, 1500)

    def test_actual_read_page_preserved_without_mutation(self):
        run = self.make_run(['old', 'new'])
        run['last_tool_result'] = {'evidence_id':'old', 'offset':8, 'rows':[{'value':999}],
            'shown_rows':1, 'total_rows':20, 'is_preview':True, 'next_offset':9}
        original = deepcopy(run)
        store = EvidenceFixture({'old':record(), 'new':record()})
        context = build_context(run, store, {}, 1500)
        self.assertEqual(context['last_tool_result'], run['last_tool_result'])
        self.assertNotIn('old', context['omitted_evidence_ids'])
        self.assertEqual(run, original)
        self.check_partition(context, 1500)

    def test_oversized_page_explicitly_marked(self):
        run = self.make_run(['old'])
        run['last_tool_result'] = {'evidence_id':'old', 'offset':8, 'rows':[{'value':'x'*5000}]}
        context = build_context(run, EvidenceFixture({'old':record()}), {}, 1500)
        self.assertIsNone(context['last_tool_result'])
        self.assertEqual(context['omitted_read_result_id'], 'old')
        self.assertEqual(context['evidence'][0]['id'], 'old')
        self.check_partition(context, 1500)

    def test_pending_and_rejected_never_exposed(self):
        run = self.make_run(['accepted', 'pending', 'rejected'])
        run['evidence']['pending']['method_status'] = 'pending'
        run['evidence']['rejected']['method_status'] = 'rejected'
        run['subtask_read_ids'] = ['pending', 'rejected']
        run['last_tool_result'] = {'evidence_id':'pending', 'rows':[{'secret':'hidden'}]}
        store = EvidenceFixture({eid:record() for eid in run['evidence']})
        context = build_context(run, store, {}, 1500)
        self.assertEqual(context['available_evidence_ids'], ['accepted'])
        self.assertIsNone(context['last_tool_result'])
        self.assertEqual(store.read_ids, ['accepted'])
        self.check_partition(context, 1500)

    def test_directory_reserved_before_content(self):
        ids = ['E_' + str(i).zfill(4) for i in range(60)]
        run = self.make_run(ids)
        store = EvidenceFixture({eid:record() for eid in ids})
        context = build_context(run, store, {}, 2200)
        self.assertEqual(context['available_evidence_ids'], ids)
        self.assertTrue(context['omitted_evidence_ids'])
        self.check_partition(context, 2200)
        store.read_ids.clear()
        with self.assertRaisesRegex(ValueError, '证据目录'):
            build_context(run, store, {}, 500)
        self.assertEqual(store.read_ids, [])

    def test_optional_experience_yields_to_read_page(self):
        run = self.make_run(['old'])
        run['experiences'] = ['x'*700]
        run['last_tool_result'] = {'evidence_id':'old', 'offset':8, 'rows':[{'value':'y'*600}]}
        context = build_context(run, EvidenceFixture({'old':record()}), {}, 1500)
        self.assertEqual(context['experiences'], [])
        self.assertIsNotNone(context['last_tool_result'])
        self.check_partition(context, 1500)


if __name__ == '__main__':
    unittest.main()
