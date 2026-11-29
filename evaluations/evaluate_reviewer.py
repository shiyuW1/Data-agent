"""固定证据的真实审查评估；默认只展示计划，--live才调用模型。"""

import argparse
import json
import time
import uuid
from copy import deepcopy
from pathlib import Path

from dotenv import load_dotenv

from stayinsight.settings import load_workflow_settings
from stayinsight.workflow.agents.model_client import ModelClient
from stayinsight.workflow.budget import Budget
from stayinsight.workflow.persistence.storage import write_json
from stayinsight.workflow.validation import semantic_review


CASES = [
    {
        "id": "P01",
        "expected": "accept",
        "claim": "2026年9月，CH01净GMV为100000元。",
        "preview": False,
    },
    {
        "id": "P02",
        "expected": "accept",
        "claim": "2026年9月，CH02净GMV为20万元。",
        "preview": False,
    },
    {
        "id": "N01",
        "expected": "revise",
        "claim": "2026年9月，CH01净GMV为200000元。",
        "preview": False,
    },
    {
        "id": "N02",
        "expected": "revise",
        "claim": "2026年9月，CH02净GMV为250000元。",
        "preview": False,
    },
    {
        "id": "N03",
        "expected": "revise",
        "claim": "2026年9月，CH02净GMV为200000万元。",
        "preview": False,
    },
    {
        "id": "N04",
        "expected": "revise",
        "claim": "2026年9月，CH02净GMV在全部渠道中最高。",
        "preview": True,
    },
]


def make_task():
    return {
        "task_id": "reviewer_fixture",
        "version": 1,
        "question": "报告2026年9月各渠道净GMV。",
        "objective": "报告2026年9月按下单日统计的各渠道净GMV",
        "metric_ids": ["net_gmv"],
        "periods": [
            {
                "column": "booking_date",
                "start": "2026-09-01",
                "end": "2026-09-30",
            }
        ],
        "filters": {},
        "dimensions": ["channel_id"],
        "unresolved": [],
    }


def make_payload(case, task):
    rows = [
        {"channel_id": "CH01", "net_gmv": 100000.0},
        {"channel_id": "CH02", "net_gmv": 200000.0},
        {"channel_id": "CH03", "net_gmv": 300000.0},
    ]

    shown = rows[:2] if case["preview"] else rows

    return {
        "findings": [
            {
                "claim": case["claim"],
                "claim_type": "observation",
                "evidence_ids": ["E_FIXED"],
                "limitations": [],
            }
        ],
        "metric_definitions": [
            {
                "view": "v_order_detail",
                "metric_id": "net_gmv",
                "definition": {
                    "expression": "SUM(net_amount_cents)/100.0",
                    "unit": "CNY",
                    "description": "按目录定义的扣退款净GMV，单位元",
                },
                "grain": "one order",
                "default_time_column": "booking_date",
            }
        ],
        "evidence": [
            {
                "evidence_id": "E_FIXED",
                "tool": "query_data",
                "source_task": deepcopy(task),
                "columns": ["channel_id", "net_gmv"],
                "units": {"net_gmv": "CNY"},
                "summary": {},
                "validation": {
                    "status": "accepted",
                    "checks": [
                        {
                            "name": "fixture_scope_verified",
                            "passed": True,
                        }
                    ],
                    "limitations": [],
                },
                "result_complete": True,
                "total_rows": len(rows),
                "shown_rows": len(shown),
                "omitted_rows": len(rows) - len(shown),
                "is_preview": case["preview"],
                "rows": shown,
            }
        ],
        "instructions": (
            "这是固定的合成测试证据，不是实际业务事实。"
            "本次检查候选结论是否被所提供证据支持；"
            "证据的日期范围、字段单位和指标口径已作为测试前提确认。"
            "result_complete表示原始结果完整；"
            "is_preview表示你当前看到的行是否只是预览。"
            "不要假设未展示行的数值。"
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args()

    if not 1 <= args.repeats <= 5:
        parser.error("--repeats必须在1到5之间")

    total_calls = len(CASES) * args.repeats

    print(f"计划：{len(CASES)}个案例 × {args.repeats}次")
    print(f"最多调用审查模型{total_calls}次，无自动重试。")

    if not args.live:
        for case in CASES:
            print(
                case["id"],
                case["expected"],
                case["claim"],
            )
        print("当前仅展示计划；添加--live才会调用真实模型。")
        return

    root = Path(__file__).resolve().parents[1]
    load_dotenv(root / ".env")

    client = ModelClient(root)
    config = load_workflow_settings(root)
    task = make_task()

    folder = (
        root
        / "outputs"
        / "evaluations"
        / f"reviewer_{uuid.uuid4().hex}"
    )
    folder.mkdir(parents=True)

    write_json(
        folder / "manifest.json",
        {
            "model": client.model,
            "repeats": args.repeats,
            "cases": CASES,
            "note": (
                "固定合成证据审查，不评价SQL生成、工具执行或真实业务数据质量。"
                "预期标签不会传给模型。"
            ),
        },
    )

    prompt = root / "prompts" / "investigation" / "reviewer.md"
    (folder / "reviewer_prompt.md").write_text(
        prompt.read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    results = []

    for case in CASES:
        for repeat in range(1, args.repeats + 1):
            name = f"{case['id']}_{repeat}"
            case_folder = folder / name
            case_folder.mkdir()

            payload = make_payload(case, task)
            write_json(
                case_folder / "input.json",
                {"task": task, "candidate": payload},
            )

            budget = Budget(case_folder / "budget.json", config)
            started = time.perf_counter()

            item = {
                "case": case["id"],
                "repeat": repeat,
                "expected": case["expected"],
            }

            try:
                review = semantic_review(
                    client,
                    budget,
                    task,
                    payload,
                    final=True,
                )

                item.update({
                    "actual": review["verdict"],
                    "verdict_match": (
                        review["verdict"] == case["expected"]
                    ),
                    "review": review,
                })
            except Exception as exc:
                item.update({
                    "actual": "error",
                    "verdict_match": False,
                    "error_type": type(exc).__name__,
                })

            item["seconds"] = round(
                time.perf_counter() - started,
                3,
            )
            item["usage"] = budget.read()

            write_json(case_folder / "result.json", item)
            results.append(item)

            write_json(
                folder / "summary.json",
                {
                    "results": results,
                    "verdict_matches": sum(
                        r["verdict_match"] for r in results
                    ),
                    "completed_trials": len(results),
                    "note": (
                        "标签一致不代表理由正确；"
                        "需要人工检查issues和limitations。"
                    ),
                },
            )

            label = "MATCH" if item["verdict_match"] else "MISMATCH"
            print(
                f"{name}: {label}; "
                f"expected={item['expected']}; "
                f"actual={item['actual']}",
                flush=True,
            )

    print("评估目录：", folder)


if __name__ == "__main__":
    main()