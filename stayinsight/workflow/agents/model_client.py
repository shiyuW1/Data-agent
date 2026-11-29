"""DeepSeek JSON roles and native executor tool calls. No implicit retries."""
import json
import time
import logging
from stayinsight.diagnostics import emit
from stayinsight.settings import load_deepseek_settings


class ModelClient:
    def __init__(self, root):
        settings=load_deepseek_settings()
        from openai import OpenAI
        self.root=root; self.model=settings['model']
        self.client=OpenAI(api_key=settings['api_key'],
            base_url=settings['base_url'], timeout=45, max_retries=0)

    def invoke(self, role, payload, schema, budget, tools=None):
        prompt=(self.root/'prompts/investigation'/f'{role}.md').read_text(encoding='utf-8')
        budget.reserve(); started=time.perf_counter()
        emit(logging.INFO,'model_started',role=role)
        status='failed'
        try:
            kwargs={'model':self.model,'temperature':0,'max_tokens':4096,
                'messages':[{'role':'system','content':prompt+'\n输出协议：'+json.dumps(schema,ensure_ascii=False)},
                            {'role':'user','content':json.dumps(payload,ensure_ascii=False)}],
                'extra_body':{'thinking':{'type':'disabled'}}}
            if tools:
                kwargs.update(tools=tools,tool_choice='required')
            else: kwargs['response_format']={'type':'json_object'}
            response=self.client.chat.completions.create(**kwargs)
            budget.record_usage(role,response.usage.model_dump() if response.usage else None)
            choice=response.choices[0]
            if tools:
                calls=choice.message.tool_calls
                if not calls or len(calls)!=1:
                    names=[c.function.name for c in calls or []]
                    raise ValueError('每轮必须恰好一个工具调用，本轮收到'+str(len(names))+'个：'+','.join(names)+
                                     '；只选择当前下一步，等待执行结果后再决定后续步骤；不得同时计算和finish_subtask')
                result={'name':calls[0].function.name,'arguments':json.loads(calls[0].function.arguments)}
                status='completed'
                return result
            if choice.finish_reason!='stop': raise ValueError('模型输出被截断')
            result=json.loads(choice.message.content)
            status='completed'
            return result
        except ValueError as exc:
            emit(logging.WARNING,'model_response_invalid',exc=exc,role=role)
            raise
        except Exception as exc:
            emit(logging.ERROR,'model_request_failed',exc=exc,role=role)
            raise RuntimeError('模型调用失败：'+type(exc).__name__) from None
        finally:
            budget.elapsed(time.perf_counter()-started)
            emit(logging.INFO,'model_finished',role=role,status=status,elapsed_seconds=round(time.perf_counter()-started,3))
