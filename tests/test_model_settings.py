"""模型配置校验：隔离环境变量，SDK使用替身，不读取真实.env或调用网络。"""
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from stayinsight.settings import load_deepseek_settings
from stayinsight.text2sql.sql_generator import SimpleSQLGenerator
from stayinsight.workflow.agents.model_client import ModelClient


class ModelSettingsTests(unittest.TestCase):
    def test_both_clients_report_same_missing_variables_before_sdk(self):
        for env, missing in [({}, ['DEEPSEEK_API_KEY','DEEPSEEK_MODEL']),
                             ({'DEEPSEEK_API_KEY':'fake-test-key'}, ['DEEPSEEK_MODEL']),
                             ({'DEEPSEEK_MODEL':'test-model'}, ['DEEPSEEK_API_KEY']),
                             ({'DEEPSEEK_API_KEY':'  ', 'DEEPSEEK_MODEL':'\t'},
                              ['DEEPSEEK_API_KEY','DEEPSEEK_MODEL'])]:
            with self.subTest(missing=missing), patch.dict(os.environ,env,clear=True), patch('openai.OpenAI') as sdk:
                errors=[]
                for factory in (lambda: ModelClient(Path('.')), SimpleSQLGenerator):
                    with self.assertRaises(ValueError) as caught:
                        factory()
                    errors.append(str(caught.exception))
                self.assertEqual(errors[0],errors[1])
                for name in missing:self.assertIn(name,errors[0])
                self.assertIn('.env',errors[0])
                self.assertNotIn('fake-test-key',errors[0])
                sdk.assert_not_called()

    def test_both_clients_share_clean_settings_and_sdk_options(self):
        env={'DEEPSEEK_API_KEY':' fake-test-key ', 'DEEPSEEK_MODEL':' test-model ',
             'DEEPSEEK_BASE_URL':' https://gateway.example/v1 '}
        with patch.dict(os.environ,env,clear=True), patch('openai.OpenAI') as sdk:
            agent=ModelClient(Path('.'))
            sql=SimpleSQLGenerator()
            self.assertEqual(agent.model, 'test-model')
            self.assertEqual(sql.model, agent.model)
            self.assertEqual(sdk.call_count,2)
            for call in sdk.call_args_list:
                self.assertEqual(call.kwargs, {'api_key':'fake-test-key',
                    'base_url':'https://gateway.example/v1','timeout':45,'max_retries':0})
            self.assertEqual(os.environ['DEEPSEEK_API_KEY'],' fake-test-key ')

    def test_optional_base_url_defaults_for_missing_or_blank(self):
        for base in (None, '', ' \t '):
            env={'DEEPSEEK_API_KEY':'fake-test-key','DEEPSEEK_MODEL':'test-model'}
            if base is not None:env['DEEPSEEK_BASE_URL']=base
            with self.subTest(base=base), patch.dict(os.environ,env,clear=True):
                self.assertEqual(load_deepseek_settings()['base_url'],'https://api.deepseek.com')


if __name__=='__main__':unittest.main()
