"""Persist attempted calls before execution; interrupted calls conservatively consume budget."""
import json
from stayinsight.workflow.persistence.storage import write_json


class BudgetExceeded(RuntimeError): pass


class Budget:
    def __init__(self, path, config):
        self.path=path; self.config=config
        if not path.exists(): write_json(path, {'model_calls':0,'tool_calls':0,'elapsed':0.0,'usage':[]})

    def read(self): return json.loads(self.path.read_text(encoding='utf-8'))
    def remaining(self): return max(0, self.config.max_model_calls-self.read()['model_calls'])
    def check(self):
        if self.read()['elapsed'] >= self.config.max_elapsed_seconds: raise BudgetExceeded('执行时间预算耗尽')
    def reserve(self,n=1):
        self.check(); data=self.read()
        if n <= 0 or data['model_calls']+n > self.config.max_model_calls: raise BudgetExceeded('模型调用预算耗尽')
        data['model_calls']+=n;write_json(self.path,data)
    def refund(self,n):
        data=self.read();data['model_calls']-=max(0,n);write_json(self.path,data)
    def tool(self):
        self.check();data=self.read()
        if data['tool_calls']>=self.config.max_tool_calls: raise BudgetExceeded('工具调用预算耗尽')
        data['tool_calls']+=1;write_json(self.path,data)
    def elapsed(self,seconds):
        data=self.read();data['elapsed']+=seconds;write_json(self.path,data)
    def record_usage(self,role,usage):
        data=self.read();data['usage'].append({'role':role,'usage':usage});write_json(self.path,data)
