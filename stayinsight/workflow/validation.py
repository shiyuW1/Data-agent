"""Structural checks plus explicit model semantic review; not a proof of causality."""
from typing import Literal
from pydantic import Field
from stayinsight.workflow.contracts import Contract, Text
import json
import re


class Review(Contract):
    verdict: Literal['accept','revise']
    issues: list[Text] = Field(default_factory=list)
    limitations: list[Text] = Field(default_factory=list)


def validate_payload(payload):
    checks=[]
    def check(name,passed): checks.append({'name':name,'passed':bool(passed)})
    check('complete',payload.get('complete'))
    rows=payload.get('rows',[]); columns=payload.get('columns',[])
    check('rows_have_declared_fields',isinstance(rows,list) and all(set(columns)<=set(r) for r in rows))
    check('unique_columns',len(columns)==len(set(columns)))
    try: json.dumps(payload,allow_nan=False);valid=True
    except (TypeError,ValueError):valid=False
    check('finite_json',valid)
    return {'status':'accepted' if all(c['passed'] for c in checks) else 'rejected',
            'checks':checks,'limitations':['未独立证明业务口径和因果关系']}


def semantic_review(client,budget,task,payload,final=False):
    value=client.invoke('reviewer',{'task':task,'candidate':payload,'final':final},Review.model_json_schema(),budget)
    review=Review.model_validate(value)
    if review.verdict=='revise' and not review.issues: raise ValueError('拒绝必须说明问题')
    return review.model_dump()


def validate_findings(findings, run, evidence):
    """检查结论的证据引用；数字与业务含义交给最终语义审查。"""
    for finding in findings:
        evidence_ids = finding.get("evidence_ids", [])

        if (
            finding["claim_type"] != "hypothesis"
            and not evidence_ids
        ):
            raise ValueError("事实与数值贡献结论必须引用证据")

        if len(evidence_ids) != len(set(evidence_ids)):
            raise ValueError("结论存在重复的证据引用")

        for evidence_id in evidence_ids:
            record = evidence.read(run, evidence_id)

            if record["validation"]["status"] != "accepted":
                raise ValueError("结论引用了未通过校验的证据")

            if not record["payload"].get("complete"):
                raise ValueError("结论不能使用不完整的查询结果")

    return True
