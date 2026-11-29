"""Explicit scripted demo only. Not a fallback for failed model calls."""
from copy import deepcopy


class DemoClient:
    def invoke(self,role,payload,schema,budget,tools=None):
        budget.reserve();budget.record_usage(role,None)
        if role=='conversation':
            if '澄清演示' in payload['message']:
                return {'relation':'new','objective':'比较净GMV','needs_clarification':True,'clarification':'请指定日期'}
            return {'relation':'clarify' if payload['previous'] else 'new','objective':'比较渠道净GMV',
                    'metric_ids':['net_gmv'],'periods':[{'column':'booking_date','start':'2026-09-01','end':'2026-09-30'},
                    {'column':'booking_date','start':'2026-10-01','end':'2026-10-29'}]}
        if role=='reviewer':return {'verdict':'accept','issues':[],'limitations':['离线脚本审查，不代表LLM正确性']}
        if role=='analyst':
            evidence=payload['evidence'];by_tool={e['tool']:e for e in evidence}
            if 'compare_periods' not in by_tool:
                return {'kind':'request_action','action':{'purpose':'比较渠道两期净GMV',
                    'request':{'kind':'subtask','objective':'查询渠道两期净GMV并计算变化',
                    'expected_output':{'required_fields':['group','baseline','current','change'],'grain':['group'],'units':{},'require_complete':True}}}}
            if 'render_chart' not in by_tool:
                eid = by_tool["compare_periods"]["id"]
                return {
                    "kind": "request_action",
                    "action": {
                        "purpose": "展示各渠道净GMV变化",
                        "input_evidence_ids": [eid],
                        "request": {
                            "kind": "subtask",
                            "objective": (
                                "根据指定的周期比较证据生成柱状图，"
                                "横轴为group，纵轴为change，"
                                "标题为：渠道净GMV变化（比较周期长度不同，仅演示）"
                            ),
                            "expected_output": {
                                "required_fields": [],
                                "grain": [],
                                "units": {},
                                "require_complete": True,
                            },
                        },
                    },
                }
            return {'kind':'propose_finish','findings':[{'claim':'已完成各渠道净GMV周期比较，具体数值见证据表。',
                    'claim_type':'observation','evidence_ids':[by_tool['compare_periods']['id']],
                    'limitations':['两期天数不同，不能直接解释为经营效率变化；仅为合成数据演示。']}]}
        if role == "executor":
            items = payload["subtask_results"]
            objective = payload["subtask"]["objective"]

            # 固定演示：绘图子任务。
            if "柱状图" in objective:
                if not items:
                    input_ids = payload.get("input_evidence_ids", [])

                    if len(input_ids) != 1:
                        raise ValueError("演示绘图子任务需要一份输入证据")

                    return {
                        "name": "render_chart",
                        "arguments": {
                            "evidence_id": input_ids[0],
                            "chart_type": "bar",
                            "x": "group",
                            "y": "change",
                            "title": "渠道净GMV变化（比较周期长度不同，仅演示）",
                        },
                    }

                return {
                    "name": "finish_subtask",
                    "arguments": {
                        "evidence_ids": [items[-1]["id"]],
                    },
                }

            # 固定演示：查询并比较子任务。
            if not items:
                return {
                    "name": "query_data",
                    "arguments": {
                        "question": (
                            "按渠道返回9月与10月1日至29日净GMV，"
                            "列为channel_id,baseline,current"
                        ),
                        "required_columns": [
                            "channel_id",
                            "baseline",
                            "current",
                        ],
                        "grain": ["channel_id"],
                        "units": {
                            "baseline": "CNY",
                            "current": "CNY",
                        },
                    },
                }

            if len(items) == 1:
                return {
                    "name": "compare_periods",
                    "arguments": {
                        "evidence_id": items[0]["id"],
                        "group": "channel_id",
                        "baseline": "baseline",
                        "current": "current",
                        "metric_id": "net_gmv",
                    },
                }

            return {
                "name": "finish_subtask",
                "arguments": {
                    "evidence_ids": [items[-1]["id"]],
                },
            }
        raise ValueError('未知演示角色')


class DemoKnowledge:
    collection_name='offline_scripted_not_milvus'
    def search(self,q):return [{'id':'demo','content':'模拟知识','source':'demo','type':'qsql'}]


class DemoGenerator:
    def __init__(self):self.usage=[]
    def generate(self,q,c,r,p=None):
        return {'status':'query','message':'固定离线查询，不是模型生成',
        'sql':'''SELECT channel_id,
        SUM(CASE WHEN booking_date BETWEEN :b0 AND :b1 THEN net_amount_cents ELSE 0 END)/100.0 AS baseline,
        SUM(CASE WHEN booking_date BETWEEN :c0 AND :c1 THEN net_amount_cents ELSE 0 END)/100.0 AS current
        FROM v_order_detail WHERE booking_date BETWEEN :b0 AND :c1 GROUP BY channel_id ORDER BY channel_id''',
        'params':{'b0':'2026-09-01','b1':'2026-09-30','c0':'2026-10-01','c1':'2026-10-29'},
        'date_ranges':[{'column':'booking_date','start':'2026-09-01','end':'2026-09-30'},
                       {'column':'booking_date','start':'2026-10-01','end':'2026-10-29'}], 'knowledge_ids':['demo']}
