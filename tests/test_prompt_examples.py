"""直接校验提示词中的示例，避免协议更新后示例悄悄过期；不调用模型。"""
import json
from pathlib import Path
import re
import unittest

from pydantic import ValidationError
from stayinsight.workflow.contracts import delegating_decision_adapter, decision_adapter

ROOT = Path(__file__).resolve().parents[1]


class PromptExampleTests(unittest.TestCase):
    def setUp(self):
        prompt = (ROOT / 'prompts/investigation/analyst.md').read_text(encoding='utf-8')
        self.examples = [json.loads(text) for text in re.findall(r'```json\s*\n(.*?)\n```', prompt, re.S)]

    def test_all_examples_match_live_contract(self):
        self.assertEqual([x['kind'] for x in self.examples], ['request_action', 'request_action', 'propose_finish'])
        for example in self.examples:
            with self.subTest(kind=example['kind']):
                delegating_decision_adapter.validate_json(json.dumps(example))
                decision_adapter.validate_json(json.dumps(example))
                self.assertIn('plan', example)
                self.assertIn('hypotheses', example)

    def test_observed_nested_fields_remain_rejected(self):
        for field in ('plan', 'hypotheses'):
            example = json.loads(json.dumps(self.examples[0]))
            example['action'][field] = example.pop(field)
            with self.subTest(field=field), self.assertRaises(ValidationError):
                delegating_decision_adapter.validate_json(json.dumps(example))
