import json
import unittest
from copy import deepcopy

from stayinsight.workflow.context.context_builder import (
    build_final_review_context,
)
from stayinsight.workflow.validation import validate_findings


class FakeEvidenceStore:
    """仅模拟证据读取，真实证据权限由已有测试覆盖。"""

    def __init__(self, records):
        self.records = records

    def read(self, run, evidence_id):
        if evidence_id not in self.records:
            raise ValueError("证据不存在")
        return deepcopy(self.records[evidence_id])


def make_record(rows, complete=True):
    return {
        "task": {
            "metric_ids": ["net_gmv"],
            "periods": [
                {
                    "column": "booking_date",
                    "start": "2026-09-01",
                    "end": "2026-09-30",
                }
            ],
        },
        "payload": {
            "tool": "query_data",
            "columns": ["agent_id", "value"],
            "rows": rows,
            "units": {"value": "CNY"},
            "summary": {},
            "complete": complete,
        },
        "validation": {
            "status": "accepted",
            "limitations": [],
        },
    }


class FinalReviewTests(unittest.TestCase):
    def setUp(self):
        self.catalog = {
            "analysis_views": {
                "v_order_detail": {
                    "grain": "one order",
                    "default_time_column": "booking_date",
                    "metrics": {
                        "net_gmv": {
                            "expression": "SUM(net_amount_cents)/100.0",
                            "unit": "CNY",
                        }
                    },
                }
            }
        }

        self.run = {
            "task": {"metric_ids": ["net_gmv"]},
            "candidate": [
                {
                    "claim": "2026年9月，A001净GMV约为12.35万元。",
                    "claim_type": "observation",
                    "evidence_ids": ["E1"],
                    "limitations": [],
                }
            ],
        }

        self.records = {
            "E1": make_record([
                {"agent_id": "A001", "value": 123456.0}
            ])
        }

    def build(self, limit=24000):
        return build_final_review_context(
            self.run,
            FakeEvidenceStore(self.records),
            self.catalog,
            limit,
        )

    def test_dates_and_rounded_values_not_rejected_by_structure_check(self):
        # 这里只验证不再误拦文字数字，不证明这句话语义正确。
        result = validate_findings(
            self.run["candidate"],
            self.run,
            FakeEvidenceStore(self.records),
        )
        self.assertTrue(result)

    def test_missing_evidence_rejected(self):
        self.run["candidate"][0]["evidence_ids"] = ["missing"]

        with self.assertRaises(ValueError):
            validate_findings(
                self.run["candidate"],
                self.run,
                FakeEvidenceStore(self.records),
            )

    def test_duplicate_evidence_rejected(self):
        self.run["candidate"][0]["evidence_ids"] = ["E1", "E1"]

        with self.assertRaises(ValueError):
            validate_findings(
                self.run["candidate"],
                self.run,
                FakeEvidenceStore(self.records),
            )

    def test_incomplete_evidence_rejected(self):
        self.records["E1"]["payload"]["complete"] = False

        with self.assertRaises(ValueError):
            validate_findings(
                self.run["candidate"],
                self.run,
                FakeEvidenceStore(self.records),
            )

    def test_small_result_is_fully_visible(self):
        context = self.build()
        item = context["evidence"][0]

        self.assertEqual(item["total_rows"], 1)
        self.assertEqual(item["shown_rows"], 1)
        self.assertEqual(item["omitted_rows"], 0)
        self.assertFalse(item["is_preview"])
        self.assertEqual(item["rows"][0]["value"], 123456.0)

    def test_only_referenced_evidence_is_included(self):
        self.records["E2"] = make_record([
            {"agent_id": "A002", "value": 999.0}
        ])

        context = self.build()

        self.assertEqual(
            [item["evidence_id"] for item in context["evidence"]],
            ["E1"],
        )

    def test_large_result_is_marked_as_preview(self):
        self.records["E1"]["payload"]["rows"] = [
            {
                "agent_id": f"A{i:04d}" + "x" * 100,
                "value": float(i),
            }
            for i in range(1000)
        ]

        context = self.build(limit=3000)
        item = context["evidence"][0]

        self.assertTrue(item["is_preview"])
        self.assertLess(item["shown_rows"], item["total_rows"])
        self.assertEqual(
            item["shown_rows"] + item["omitted_rows"],
            item["total_rows"],
        )
        self.assertEqual(len(item["rows"]), item["shown_rows"])
        self.assertLessEqual(
            len(json.dumps(context, ensure_ascii=False)),
            3000,
        )

    def test_all_referenced_evidence_keeps_an_entry(self):
        self.records["E2"] = make_record([
            {"agent_id": "A002", "value": 200.0}
        ])
        self.run["candidate"][0]["evidence_ids"] = ["E1", "E2"]

        context = self.build()

        self.assertEqual(
            {item["evidence_id"] for item in context["evidence"]},
            {"E1", "E2"},
        )

    def test_metadata_over_budget_fails_explicitly(self):
        with self.assertRaises(ValueError):
            self.build(limit=10)


if __name__ == "__main__":
    unittest.main()