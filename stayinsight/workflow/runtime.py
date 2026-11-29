"""使用LangGraph编排器: LLM负责决定下一步动向，其余动作如工具调用，预算控制，证据登记都由确定性代码控制"""
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import time
from typing import TypedDict
import uuid
import logging
import sys
from stayinsight.diagnostics import DiagnosticLog, diagnostic_scope, emit

from langgraph.graph import StateGraph, START, END
from langgraph.types import interrupt, Command
from langgraph.errors import GraphInterrupt
from langgraph.checkpoint.sqlite import SqliteSaver
from stayinsight.workflow.agents.analyst import AnalystAgent
from stayinsight.workflow.agents.executor import ExecutorAgent
from stayinsight.workflow.budget import Budget, BudgetExceeded
from stayinsight.settings import load_workflow_settings
from stayinsight.workflow.context.conversation import resolve, task_from_resolution
from stayinsight.workflow.context.entities import load_entities, normalize_filters
from stayinsight.workflow.context.context_builder import build_final_review_context
from stayinsight.workflow.persistence.evidence import EvidenceStore
from stayinsight.workflow.persistence.storage import Store, digest, file_hash, write_json
from stayinsight.workflow.tools.registry import Registry
from stayinsight.workflow.tools.charts import check_chart_delivery
from stayinsight.workflow.validation import validate_payload, semantic_review, validate_findings
from stayinsight.workflow.reporting import report
from stayinsight.workflow.contracts import ActionRequest, ActionProposal, ToolRequest


class GraphState(TypedDict):
    run: dict
    route: str


class InvestigationRuntime:
    # 含方法/口径语义、需要LLM审查的工具；纯绘图与读取不在此列。
    METHOD_TOOLS={'query_data','compare_periods','decompose_ratio'}
    # 方法审查只送元数据，不送数据行与数值汇总。
    METHOD_FIELDS=("tool","columns","units","grain","sql","params","date_ranges","method_conditions","chart_spec")

    def __init__(self,root,query_service,client,output_root=None,review=True,mode='live',strategy='dual',memory=None):
        self.root=Path(root);self.client=client;self.mode=mode;self.strategy=strategy
        self.config=load_workflow_settings(self.root);self.catalog=query_service.catalog;self.review=review;self.memory=memory
        # Separate configured analysis row limit from the legacy CLI display limit.
        self.query = query_service
        self.entities = load_entities(self.query.database)
        if mode=='live' and not review: raise ValueError('真实运行不能关闭语义审查')
        self.store=Store(output_root or self.root/'outputs/investigations')
        self.evidence=EvidenceStore(self.store)
        self.registry=Registry(self.query,self.evidence,self.catalog,self.store,max_result_rows=self.config.max_analysis_rows,entities=self.entities)
        self.analyst=AnalystAgent(client,self.evidence,self.catalog,self.config,entities=self.entities)
        self.executor=ExecutorAgent(client,self.registry)
        self.checkpoint_connection=sqlite3.connect(self.store.root/'checkpoints.sqlite',check_same_thread=False)
        saver=SqliteSaver(self.checkpoint_connection)
        graph=StateGraph(GraphState)
        # 注册7个流程节点
        for name in ['conversation','analyst','executor','tool','subtask_review','review','ask','report']:
            graph.add_node(name,self._logged_node(name))
        graph.add_edge(START,'conversation')
        # 前 6 个节点都走条件边按 route 分流
        for name in ['conversation','analyst','executor','tool','subtask_review','review','ask']:
            graph.add_conditional_edges(name,lambda s:s['route'],
                {n:n for n in ['conversation','analyst','executor','tool','subtask_review','review','ask','report']})
        graph.add_edge('report',END)
        self.graph=graph.compile(checkpointer=saver)
        self.diagnostics=DiagnosticLog(self.store.root/'diagnostics.jsonl')

    def close(self): self.checkpoint_connection.close();self.store.close();self.diagnostics.close()
    def budget(self,run): return Budget(self.store.artifact(f"runs/{run['run_id']}/budget.json"),self.config)
    def config_for(self,session,owner): return {'configurable':{'thread_id':digest([owner,session])},'recursion_limit':200}

    def start(self,message,session='default',owner='local'):
        if not isinstance(message,str) or not message.strip() or len(message)>8000:raise ValueError('问题长度必须1至8000')
        previous=self.store.session(session,owner)
        if previous:
            previous=deepcopy(previous)
            previous['evidence']=self.evidence.accepted(previous)
            previous['findings']=[f for f in previous.get('findings',[])
                                  if set(f.get('evidence_ids',[])) <= set(previous['evidence'])]
        config=self.config_for(session,owner)
        # 查 LangGraph 快照
        snapshot=self.graph.get_state(config)
        if snapshot.next:
            raise ValueError('会话有未结束任务；使用--resume继续，或换一个session')
        # 先占住会话命名空间再写第一个检查点（包括首轮就中断的情况）
        self.store.save_session(session,owner,previous or {})
        run_id=uuid.uuid4().hex
        run={'run_id':run_id,'session_id':session,'owner':owner,'turn_id':uuid.uuid4().hex,
             'message':message,'original_question':message,'previous':previous,'task':{},
             'dataset_version':file_hash(self.query.database),
             'metric_version':digest(self.catalog),'evidence':{},'findings':[], 'hypotheses':[],
             'failures':[],'unresolved':[],'experiences':[],'feedback':'','status':'running',
             'step':0,'errors':0,'seen':{},'subtask':None,'subtask_results':[],
             'mode':self.mode,'strategy':self.strategy}
        if previous and previous.get('dataset_version')==run['dataset_version'] and previous.get('metric_version')==run['metric_version']:
            view={**run,'evidence':previous.get('evidence',{})}
            run['previous']['result_previews']=[]
            for eid in list(view['evidence'])[-3:]:
                payload=self.evidence.read(view,eid)['payload']
                run['previous']['result_previews'].append({'id':eid,'columns':payload.get('columns',[]),
                    'rows':payload.get('rows',[])[:8],'total_rows':len(payload.get('rows',[]))})
        write_json(self.store.artifact(f'runs/{run_id}/request.json'),{'message':message,'session':session,'owner':owner})
        return self._drive({'run':run,'route':'conversation'},config)

    def resume(self,message=None,session='default',owner='local'):
        """恢复中断任务"""
        self.store.session(session,owner)
        config=self.config_for(session,owner);snapshot=self.graph.get_state(config)
        if not snapshot.next:raise ValueError('没有待恢复任务')
        if snapshot.values['run']['owner']!=owner:raise PermissionError('会话所有者不符')
        if snapshot.next==('ask',):
            if not message or len(message)>8000:raise ValueError('请提供澄清回答')
            return self._drive(Command(resume=message),config)
        if message:raise ValueError('中断执行恢复不接受新问题，请不带question恢复')
        return self._drive(None,config)

    def _drive(self,value,config):
        """真正调用 graph.invoke"""
        run=value['run'] if isinstance(value,dict) else self.graph.get_state(config).values['run']
        with self.diagnostics.bind(run_id=run['run_id'],session_id=run['session_id'],
                                   invocation_id=uuid.uuid4().hex):
            emit(logging.INFO,'run_started' if isinstance(value,dict) else 'run_resumed')
            try:
                result=self.graph.invoke(value,config)
            except BaseException as exc:
                emit(logging.ERROR,'run_interrupted',exc=exc)
                raise
            emit(logging.INFO,'run_finished',status='awaiting_user' if result.get('__interrupt__') else result['run']['status'])
        run=result['run']
        if result.get('__interrupt__'):
            return {**run,'status':'awaiting_user','clarification':result['__interrupt__'][0].value}
        return run

    def _logged_node(self,name):
        """统一记录节点生命周期；日志不影响路由、预算或业务审计回执。"""
        def execute(state):
            run=state['run'];started=time.perf_counter()
            with diagnostic_scope(run_id=run['run_id'],session_id=run['session_id'],node=name):
                emit(logging.INFO,'node_started')
                try:
                    result=getattr(self,'_'+name)(state)
                except GraphInterrupt:
                    emit(logging.INFO,'node_waiting_user',elapsed_seconds=round(time.perf_counter()-started,3))
                    raise
                except BaseException as exc:
                    emit(logging.ERROR,'node_interrupted',exc=exc,elapsed_seconds=round(time.perf_counter()-started,3))
                    raise
                emit(logging.INFO,'node_finished',route=result['route'],status=result['run']['status'],
                     elapsed_seconds=round(time.perf_counter()-started,3))
                return result
        return execute

    def _finish_error(self,run,error):
        """
        统一错误收尾：已有证据则状态记 partial，否则 failed；错误信息塞进 unresolved，路由到 report。
        """
        run['status']='partial' if self.evidence.accepted(run) else 'failed'
        run['unresolved'].append(error)
        emit(logging.ERROR,'run_stopped',exc=sys.exc_info()[1],status=run['status'],
             error_code='budget_exhausted' if isinstance(sys.exc_info()[1],BudgetExceeded) else 'stopped')
        return {'run':run,'route':'report'}

    def _conversation(self,state):
        """意图解析节点"""
        run=deepcopy(state['run']);budget=self.budget(run)
        try:
            resolution=resolve(self.client,run['message'],run.get('previous'),self.catalog,budget,entities=self.entities)
            old=run.get('previous') or {};version=old.get('task',{}).get('version',0)+1
            run['task']=task_from_resolution(resolution,run['original_question'],'T_'+run['run_id'],version)
            # 实体名称确定性归一化为维表ID；未知值保留，由查询前校验拦截。
            run['task']['filters'],notes=normalize_filters(run['task']['filters'],self.entities)
            if notes:self.store.event(run['run_id'],'entity_normalized',{'notes':notes,'filters':run['task']['filters']})
            unknown=set(run['task']['required_tools'])-set(self.registry.schemas)
            if unknown:raise ValueError('未知工具要求：'+','.join(sorted(unknown)))
            run['relation']=resolution.relation
            # 目录明确不支持的指标：独立unsupported终态拒答，不挂起澄清、不用替代指标取数。
            if run['task']['unsupported_metrics']:
                run['status']='unsupported'
                run['unresolved'].append('数据目录不支持所请求的指标：'+','.join(run['task']['unsupported_metrics'])+'；无法计算，未使用替代指标。')
                self.store.event(run['run_id'],'unsupported_request',{'unsupported_metrics':run['task']['unsupported_metrics']})
                return {'run':run,'route':'report'}
            if resolution.needs_clarification:
                run['clarification']=resolution.clarification
                return {'run':run,'route':'ask'}
            if resolution.relation=='explain' and old.get('dataset_version')==run['dataset_version'] and old.get('metric_version')==run['metric_version']:
                run['evidence']=old.get('evidence',{})
            # Modified/new queries never automatically import stale query results.
            if self.memory:
                run['experiences']=self.memory.search(run['message'],run['owner'],run['metric_version'],run['task']['metric_ids'])
            self.store.event(run['run_id'],'task_resolved',run['task'])
            return {'run':run,'route':'analyst'}
        except BudgetExceeded as exc:return self._finish_error(run,str(exc))
        except ValueError as exc:
            run['errors']+=1
            if run['errors']<=self.config.max_action_repairs:
                run['clarification']='请明确指标、日期和筛选对象。解析未通过：'+str(exc)[:160]
                return {'run':run,'route':'ask'}
            return self._finish_error(run,'任务解析未通过')
        except Exception as exc:return self._finish_error(run,'任务解析失败：'+type(exc).__name__)

    def _ask(self,state):
        """澄清交互节点"""
        # No external side effects before interrupt: this node restarts on resume.
        answer=interrupt(state['run']['clarification'])
        run=deepcopy(state['run'])
        if not isinstance(answer,str) or not answer.strip() or len(answer)>8000:raise ValueError('无效澄清回答')
        run['previous']={'task':run['task'],'clarification':run['clarification']}
        run['message']=answer;run['original_question']+='\n补充：'+answer
        run['status']='running'
        return {'run':run,'route':'conversation'}

    def _analyst(self,state):
        """规划决策节点"""
        run=deepcopy(state['run']);budget=self.budget(run)
        try:
            budget.check()
            if file_hash(self.query.database)!=run['dataset_version']:return self._finish_error(run,'数据库已变化，需新任务重新分析')
            decision=self.analyst.decide(run,budget,self.registry.descriptions())
            if decision.get('plan'):run['plan']=decision['plan']
            if decision.get('hypotheses'):run['hypotheses']=decision['hypotheses']
            self.store.event(run['run_id'],'analyst_decision',decision)
            run['step']+=1
            if decision['kind']=='request_user':
                run['clarification']=decision['question'];return {'run':run,'route':'ask'}
            if decision['kind']=='insufficient_evidence':
                run['unresolved']+=decision['gaps'];run['candidate']=decision['findings'];run['status']='partial'
                return {'run':run,'route':'review'}
            if decision['kind']=='propose_finish':
                self._check_delivery_contract(run,decision['findings'])
                run['candidate']=decision['findings'];run['unresolved']+=decision['unresolved']
                return {'run':run,'route':'review'}
            action=decision['action']
            for eid in action['input_evidence_ids']:self.evidence.read(run,eid)
            request = action["request"]

            if self.strategy != "single":
                # AnalystAgent 的双Agent协议已保证这里只会收到子任务。
                run["subtask"] = request
                run['subtask_id']='ST_'+digest([run['run_id'],run['step'],request])[:16]
                run.pop('subtask_submission',None)
                run["subtask_input_evidence_ids"] = action["input_evidence_ids"]
                run["subtask_results"] = []
                run['subtask_read_ids'] = []
                run['subtask_reads'] = {}
                run['subtask_action_history'] = []
                run.pop('subtask_reads_omitted', None)
                run.pop('last_tool_result', None)
                return {"run": run, "route": "executor"}

            # 以下仅保留给单Agent对照模式。
            if request["kind"] != "tool":
                raise ValueError("单Agent模式下必须直接提出工具请求")
            args = request["arguments"]
            if (
                    "evidence_id" in args
                    and args["evidence_id"] not in action["input_evidence_ids"]
            ):
                raise ValueError("工具输入证据未列入input_evidence_ids")
            run["pending"] = {
                "name": request["tool_name"],
                "arguments": args,
            }
            run["subtask"] = None
            return {"run": run, "route": "tool"}
        except BudgetExceeded as exc:return self._finish_error(run,str(exc))
        except ValueError as exc:return self._retry(run,'analyst',str(exc))
        except Exception as exc:return self._finish_error(run,'分析模型失败：'+type(exc).__name__)

    def _retry(self,run,target,message):
        """统一重试机制"""
        run['errors']+=1;run['feedback']=message[:1000];run['failures'].append(message[:1000])
        emit(logging.WARNING,'action_retry',exc=sys.exc_info()[1],route=target,repair_count=run['errors'])
        if run['errors']>self.config.max_action_repairs:return self._finish_error(run,'修复次数耗尽：'+message[:100])
        return {'run':run,'route':target}

    def _check_delivery_contract(self,run,findings):
        """用户明确的输出字段与工具要求必须出现在结论引用的已接受证据中。"""
        fields=set(run['task'].get('output_fields',[]));tools=set(run['task'].get('required_tools',[]))
        units=run['task'].get('output_units',{})
        if not fields and not tools and not units:return
        columns=set();used=set();delivered=[];visited=set();visiting=set()
        def visit(eid):
            if eid in visiting:raise ValueError('交付证据依赖循环')
            if eid in visited:return
            visiting.add(eid)
            record=self.evidence.read(run,eid)
            used.add(record['payload']['tool'])
            for parent in record.get('parents',[]):visit(parent)
            visiting.remove(eid);visited.add(eid)
        for finding in findings:
            for eid in finding.get('evidence_ids',[]):
                payload=self.evidence.read(run,eid)['payload']
                columns.update(payload.get('columns',[]));delivered.append(payload)
                visit(eid)
        problems=[]
        missing_fields=fields-columns
        if missing_fields:problems.append('交付缺少用户要求的字段：'+','.join(sorted(missing_fields))+'；请委派子任务按这些列名产出完整证据后再结束')
        missing_tools=tools-used
        if missing_tools:problems.append('结论未引用用户明确要求的工具结果：'+','.join(sorted(missing_tools)))
        for column,expected in units.items():
            sources=[p for p in delivered if column in p.get('columns',[])]
            if not sources or any(p.get('units',{}).get(column)!=expected for p in sources):
                problems.append('交付单位不符合要求：'+column+'应为'+expected+'；请核对实际换算并声明正确单位，不能仅改标签')
        if problems:raise ValueError('；'.join(problems))

    def _executor(self,state):
        """子任务执行节点"""
        run=deepcopy(state['run']);budget=self.budget(run)
        try:
            call=self.executor.next_action(run,budget)
            self.store.event(run['run_id'],'executor_call',call)
            # 记录本子任务已发出的调用，让执行者看见自己的重复行为；只保留定位重复所需的关键参数。
            run.setdefault('subtask_action_history',[]).append({'name':call['name'],
                'arguments':{k:v for k,v in call['arguments'].items() if k in ('evidence_id','offset','limit')}})
            run['subtask_action_history']=run['subtask_action_history'][-30:]
            if call['name']=='finish_subtask':
                run['subtask_submission']=call['arguments']['evidence_ids']
                return {'run':run,'route':'subtask_review'}
            run['pending']=call;run['step']+=1
            return {'run':run,'route':'tool'}
        except BudgetExceeded as exc:return self._finish_error(run,str(exc))
        except ValueError as exc:return self._retry(run,'executor',str(exc))
        except Exception as exc:return self._finish_error(run,'执行模型失败：'+type(exc).__name__)

    def _subtask_review(self,state):
        """提交动作已有独立检查点；恢复直接进入此节点，不再询问执行Agent。"""
        run=deepcopy(state['run'])
        try:
            return self._finish_subtask(run,self.budget(run))
        except BudgetExceeded as exc:return self._finish_error(run,str(exc))
        except ValueError as exc:return self._retry(run,'executor',str(exc))
        except Exception as exc:return self._finish_error(run,'子任务审查失败：'+type(exc).__name__)

    def _submitted_records(self,run):
        """从提交结果递归追溯真实文件中的parents，不把废弃分支混入审查。"""
        ids=run.get('subtask_submission',[])
        # 与执行者校验同范围：本子任务产生/读取的证据，加上分析者声明的输入证据。
        allowed={m['id'] for m in run.get('subtask_results',[])} | set(run.get('subtask_read_ids',[])) \
            | set(run.get('subtask_input_evidence_ids',[]))
        if not isinstance(ids,list) or not ids or any(not isinstance(e,str) for e in ids):
            raise ValueError('提交证据必须是非空证据ID数组')
        if len(ids)!=len(set(ids)):
            raise ValueError('提交证据ID重复，请去重后重新提交')
        invalid=set(ids)-allowed
        if invalid:
            raise ValueError('证据'+','.join(sorted(invalid))+'不属于当前子任务；当前可提交：'
                             +(','.join(sorted(allowed)) or '无'))
        records={};visiting=set()
        def visit(eid):
            if eid in visiting:raise ValueError('证据依赖存在循环')
            if eid in records:return
            visiting.add(eid)
            record=self.evidence.read(run,eid,allow_pending=True)
            for parent in record.get('parents',[]):visit(parent)
            visiting.remove(eid);records[eid]=record
        for eid in sorted(ids):visit(eid)
        return records

    def _finish_subtask(self,run,budget):
        """子任务收尾：对本子任务产出的方法做一次统一审查（逐子任务粒度）。

        数据完整性已在_tool由程序检查；这里只审方法与口径。审查用行动账本保护，
        重放复用已存审查、中断保守停止，与_tool的崩溃语义一致。
        """
        records=self._submitted_records(run)
        required=run['subtask']['expected_output'].get('required_fields',[])
        if required:
            delivered=set()
            for eid in run['subtask_submission']:
                delivered.update(records[eid]['payload'].get('columns',[]))
            missing=set(required)-delivered
            if missing:raise ValueError('子任务交付缺少约定字段：'+','.join(sorted(missing))+'；请修正列名或补充计算后重新提交')
        # 声明了图表交付约定的子任务：程序对照要求与实际产物，通过后才进入方法审查。
        chart_requirement=run['subtask']['expected_output'].get('chart')
        if chart_requirement:check_chart_delivery(run,records,chart_requirement,self.store)
        candidate=self._subtask_method_candidate(run,records)
        pending=[eid for eid in records if run['evidence'][eid].get('method_status')!='accepted']
        # 延续纯读取/绘图免模型审查策略，但未通过的方法上游仍须审查。
        needs_review=self.review and any(records[eid]['payload']['tool'] in self.METHOD_TOOLS for eid in pending)
        review_key='S_'+digest([run['run_id'],run.get('subtask_id'),run['task'],
            run['dataset_version'],run['metric_version'],candidate,
            [(eid,run['evidence'][eid]['hash']) for eid in records],
            file_hash(self.root/'prompts/investigation/reviewer.md'),needs_review])[:24]
        receipt=self.store.receipt(review_key)
        if receipt:
            emit(logging.INFO,'subtask_receipt_reused',review_key=review_key,cached=True)
            return receipt
        progress=self.store.action(review_key)
        if progress and progress['stage']=='review_started':
            result=self._finish_error(run,'子任务方法审查 '+review_key+
                ' 中断，结果未确认；为避免重复调用，已停止自动执行。请核实后发起新任务。')
            return self.store.complete_action(review_key,result,
                (run['run_id'],'action_interrupted',{'action_id':review_key,'stage':'review_started'}))
        if progress and 'review' in progress:
            review=progress['review']
            emit(logging.INFO,'subtask_review_reused',review_key=review_key,cached=True)
        elif not needs_review:
            review={'verdict':'accept','issues':[],'limitations':[
                '仅程序检查及已通过的来源依赖；本次未调用方法审查模型']}
            self.store.save_action(review_key,{'stage':'review_saved','candidate':candidate,'review':review})
        else:
            self.store.save_action(review_key,{'stage':'review_started','candidate':candidate})
            review=semantic_review(self.client,budget,run['task'],candidate)
            self.store.save_action(review_key,{'stage':'review_saved','candidate':candidate,'review':review})
        emit(logging.INFO if review['verdict']=='accept' else logging.WARNING,'subtask_review_result',
             review_key=review_key,verdict=review['verdict'],issue_count=len(review['issues']),evidence_count=len(records))
        if review['verdict']!='accept':
            for eid in pending:
                run['evidence'][eid].update(method_status='rejected',method_review_key=review_key)
            # 拒绝结果复用缓存，但每次重新提交仍计入修复次数，防止无进展循环。
            return self._retry(run,'executor','子任务方法审查：'+'；'.join(review['issues']))
        for eid in pending:
            run['evidence'][eid].update(method_status='accepted',method_review_key=review_key,
                method_review_kind='llm' if needs_review else 'program_only')
        for eid,meta in run['evidence'].items():
            if meta.get('method_subtask_id')==run.get('subtask_id') and eid not in records and meta.get('method_status')!='accepted':
                meta['method_status']='superseded'
        run.setdefault('subtask_reviews',[]).append({'subtask':run['subtask'],'review':review,
            'review_key':review_key,'evidence_ids':list(records),'submitted_ids':run['subtask_submission']})
        run['subtask']=None;run['feedback']='子任务方法审查通过，检查证据是否足以回答问题。'
        last=run.get('last_tool_result')
        if last and last.get('evidence_id') not in self.evidence.accepted(run):
            run.pop('last_tool_result',None)
        result={'run':run,'route':'analyst'}
        return self.store.complete_action(review_key,result,
            (run['run_id'],'subtask_method_review',{'review_key':review_key,'verdict':review['verdict'],
                'evidence_ids':list(records),'model_review':needs_review}))

    def _subtask_method_candidate(self,run,records=None):
        """汇总本子任务各步骤的方法元数据、来源证据与指标口径，供一次性方法审查。"""
        fields=self.METHOD_FIELDS
        metric_ids=set(run['task'].get('metric_ids',[]))
        steps=[]
        records=self._submitted_records(run) if records is None else records
        for eid,record in records.items():
            payload=record['payload']
            action=self.store.action(record['action_id'])
            if not action or 'request' not in action or 'payload' not in action:
                raise ValueError('来源行动记录缺失，不能审查方法：'+eid)
            if digest(action['payload'])!=digest(payload):
                raise ValueError('来源行动结果与证据不一致：'+eid)
            request=action['request']['proposal']['request']
            if request['tool_name']!=payload['tool']:
                raise ValueError('来源工具名称不一致：'+eid)
            parent=request['arguments'].get('evidence_id')
            if record.get('parents',[]) != ([parent] if parent else []):
                raise ValueError('来源参数与证据依赖不一致：'+eid)
            metric_ids.update(record['task'].get('metric_ids',[]))
            if request['arguments'].get('metric_id'):metric_ids.add(request['arguments']['metric_id'])
            step={'evidence_id':eid,'tool':payload['tool'],
                  'tool_call':{'name':request['tool_name'],'arguments':request['arguments']},
                  'result_metadata':{k:payload[k] for k in fields if k in payload},
                  'program_validation':record['validation'],
                  'quality_checks':payload.get('quality_checks',[])}
            provenance=[]
            for parent in record.get('parents',[]):
                origin=records[parent]
                provenance.append({'evidence_id':parent,'source_task':origin['task'],
                    'metadata':{k:origin['payload'][k] for k in fields if k in origin['payload']}})
                metric_ids.update(origin['task'].get('metric_ids',[]))
            if provenance:step['input_provenance']=provenance
            steps.append(step)
        metric_definitions=[]
        for view_name,view in self.catalog['analysis_views'].items():
            for metric_id,definition in view['metrics'].items():
                if metric_id in metric_ids:
                    metric_definitions.append({'view':view_name,'metric_id':metric_id,'definition':definition,
                        'grain':view.get('grain'),'default_time_column':view.get('default_time_column')})
        candidate={'stage':'subtask_method_review','subtask':run['subtask'],
                'submitted_evidence_ids':run['subtask_submission'],
                'input_evidence_ids':run.get('subtask_input_evidence_ids',[]),
                'steps':steps,'metric_definitions':metric_definitions}
        if len(json.dumps({'task':run['task'],'candidate':candidate},ensure_ascii=False))>self.config.max_context_chars:
            raise ValueError('子任务方法上下文超过预算，请缩小提交范围；未截断步骤')
        return candidate

    def _tool_method_candidate(self, run, call, payload, validation):
        # 只传方法审查需要的元数据，不传数据行和数值汇总。
        method_fields = self.METHOD_FIELDS

        candidate = {
            "stage": "method_review",
            "tool": call["name"],
            "subtask": run.get("subtask"),
            "tool_call": call,
            "result_metadata": {
                key: payload[key]
                for key in method_fields
                if key in payload
            },
            "program_validation": validation,
            "quality_checks": payload.get("quality_checks", []),
            "metric_definitions": [],
        }

        metric_ids = set(run["task"].get("metric_ids", []))
        metric_id = call["arguments"].get("metric_id")
        if metric_id:
            metric_ids.add(metric_id)

        parent = call["arguments"].get("evidence_id")
        if parent:
            origin = self.evidence.read(run, parent)
            source = origin["payload"]

            candidate["input_provenance"] = {
                "evidence_id": parent,
                "source_task": origin["task"],
                "metadata": {
                    key: source[key]
                    for key in method_fields
                    if key in source
                },
            }

            metric_ids.update(
                origin["task"].get("metric_ids", [])
            )

        for view_name, view in self.catalog["analysis_views"].items():
            for metric_id, definition in view["metrics"].items():
                if metric_id in metric_ids:
                    candidate["metric_definitions"].append({
                        "view": view_name,
                        "metric_id": metric_id,
                        "definition": definition,
                        "grain": view.get("grain"),
                        "default_time_column": view.get(
                            "default_time_column"
                        ),
                    })
        return candidate

    def _tool(self,state):
        """执行工具节点"""
        run=deepcopy(state['run']);budget=self.budget(run);call=run['pending']
        target='executor' if run['subtask'] else 'analyst'
        action_id='A_'+digest([run['run_id'],run['step'],call])[:16]
        receipt=self.store.receipt(action_id)
        if receipt:
            # Receipt contains the post-action state, making replay after a graph checkpoint crash idempotent.
            emit(logging.INFO,'tool_receipt_reused',action_id=action_id,tool=call['name'],cached=True)
            return receipt
        # 根据进度记录本：action，来决定从哪里继续
        progress=self.store.action(action_id)
        identity=digest([call,run['dataset_version'],run['metric_version'],run['task'],run['owner'],run['session_id']])
        if progress and progress['identity'] != identity:
            return self._finish_error(run,'行动恢复信息与当前任务不一致，停止执行')
        if progress and progress['stage'] in ('started','review_started'):
            result=self._finish_error(run,'行动 '+action_id+' 在 '+progress['stage']+
                ' 阶段中断，结果未确认；为避免重复调用，已停止自动执行。请核实后发起新任务。')
            return self.store.complete_action(action_id,result,
                (run['run_id'],'action_interrupted',{'action_id':action_id,'stage':progress['stage']}))
        signature=digest([call,run['dataset_version']])
        # 新子任务会清空阅读上下文，因此读取去重只限当前子任务。
        if call['name']=='read_evidence' and run['subtask']:
            signature=digest([call,run['dataset_version'],run['subtask_id']])
        if signature in run['seen']:
            previous=self.store.action(run['seen'][signature])
            if previous and 'payload' in previous:
                # 已读不等于当前可见；内容被清除或换页后允许重新读取。
                if call['name']!='read_evidence' or run.get('last_tool_result')==previous['payload']:
                    # 与EvidenceStore.register的ID规则一致，反馈中指明可复用的证据。
                    eid='E_'+digest([run['run_id'],run['seen'][signature]])[:16]
                    known=eid in run['evidence']
                    if call['name']=='render_chart' and known:
                        return self._retry(run,target,'相同配置已生成图表，证据ID为'+eid+'。请核对该产物；满足要求时提交finish_subtask，不要重复绘图')
                    return self._retry(run,target,'该请求已成功执行，请复用已有证据'+('（'+eid+'）' if known else '')+'，不要重复取数')
            else:
                hint=run['failures'][-1] if run['failures'] else ''
                return self._retry(run,target,'相同请求已执行且未成功，原样重发无效；必须修改查询、数据结构或参数。上次反馈：'+hint[:300])
        # 规则A：请求页内容已在执行者上下文subtask_reads完整可见时，重读是可证明的冗余；
        # 内容因换页或超限省略而不可见时不拦截，保留合法重读路径。
        if call['name']=='read_evidence' and run.get('subtask'):
            args=call['arguments'];eid=args['evidence_id']
            cached=run.get('subtask_reads',{}).get(eid)
            if (cached and cached['offset']==args.get('offset',0) and cached['limit']==args.get('limit',50)
                    and eid not in run.get('subtask_reads_omitted',[])):
                allowed={m['id'] for m in run.get('subtask_results',[])} | set(run.get('subtask_read_ids',[])) \
                    | set(run.get('subtask_input_evidence_ids',[]))
                return self._retry(run,target,'证据'+eid+'该页内容已在上下文subtask_reads中可见，无需重复读取。当前可提交：'
                    +(','.join(sorted(allowed)) or '无')+'；满足子任务要求请调用finish_subtask，不要再读取已可见内容')
        run['seen'][signature]=action_id
        completion_event=None
        try:
            envelope=ActionRequest(action_id=action_id,task_id=run['task']['task_id'],task_version=run['task']['version'],
                proposal=ActionProposal(purpose=run['subtask']['objective'] if run['subtask'] else run['task']['objective'],
                    input_evidence_ids=[call['arguments']['evidence_id']] if 'evidence_id' in call['arguments'] else [],
                    request=ToolRequest(kind='tool',tool_name=call['name'],arguments=call['arguments'])))
            if progress is None:
                progress={'identity':identity,'stage':'started','request':envelope.model_dump(mode='json')}
                self.store.save_action(action_id,progress)
                budget.tool();started=time.perf_counter()
                emit(logging.INFO,'tool_started',action_id=action_id,tool=call['name'])
                try:
                    with diagnostic_scope(action_id=action_id,tool=call['name']):
                        payload=self.registry.execute(call['name'],call['arguments'],run,action_id,budget)
                finally:
                    # SQL/model time is conservatively included; soft budget, not process kill.
                    budget.elapsed(time.perf_counter()-started)
                progress.update(stage='result_saved',payload=payload)
                self.store.save_action(action_id,progress)
                emit(logging.INFO,'tool_result_saved',action_id=action_id,tool=call['name'],
                     complete=bool(payload.get('complete',payload.get('result_complete'))),
                     elapsed_seconds=round(time.perf_counter()-started,3))
            else:
                payload=progress['payload']
                emit(logging.INFO,'tool_result_reused',action_id=action_id,tool=call['name'],cached=True)
            write_json(self.store.artifact(f"runs/{run['run_id']}/actions/{action_id}.json"),{'request':envelope.model_dump(mode='json'),'result':payload})
            if call['name'] == 'read_evidence':
                run['last_tool_result'] = payload
                eid = payload['evidence_id']
                feedback = '已读取原证据：' + eid + '；本页内容见last_tool_result'
                if run['subtask']:
                    if eid not in run['subtask_read_ids']:
                        run['subtask_read_ids'].append(eid)
                    # 每份证据只缓存最近一次读取页；换页后旧页不可见，允许重新读取。
                    run.setdefault('subtask_reads',{})[eid]={'offset':call['arguments'].get('offset',0),
                        'limit':call['arguments'].get('limit',50),'payload':payload}
                    feedback += '，本子任务其他已读页见subtask_reads'
                    # 规则B：同页重复读取只升级提示不拦截，给出次数与可提交清单打破交替循环。
                    page_reads=sum(1 for h in run.get('subtask_action_history',[])
                        if h['name']=='read_evidence' and h['arguments'].get('evidence_id')==eid
                        and h['arguments'].get('offset',0)==payload['offset'])
                    if page_reads>=2:
                        allowed={m['id'] for m in run.get('subtask_results',[])} | set(run.get('subtask_read_ids',[])) \
                            | set(run.get('subtask_input_evidence_ids',[]))
                        feedback += '。该页已读取'+str(page_reads)+'次，当前可提交：'+(','.join(sorted(allowed)) or '无')
                run['feedback'] = feedback + '。满足子任务要求时请调用finish_subtask结束，不要重复读取已可见内容。'
                completion_event=(run['run_id'], 'evidence_read', {
                    'evidence_id': eid, 'shown_rows': payload['shown_rows'],
                    'offset': payload['offset'], 'is_preview': payload['is_preview']})
                result = {'run': run, 'route': target}
                return self.store.complete_action(action_id, result, completion_event)
            run.pop('last_tool_result', None)
            validation=validate_payload(payload)
            if validation['status']!='accepted':
                emit(logging.WARNING,'tool_validation_rejected',action_id=action_id,tool=call['name'])
                result=self._retry(run,target,'工具结果不可用于分析：'+payload.get('message','完整性/字段检查失败'))
                return self.store.complete_action(action_id, result)

            # 双Agent模式把方法审查推迟到子任务收尾（_finish_subtask），这里只做程序检查；
            # 单Agent对照模式没有子任务边界，仍保留逐工具审查。
            if self.review and not run.get('subtask'):
                candidate = self._tool_method_candidate(run, call, payload, validation)
                if 'review' in progress:
                    review=progress['review']
                else:
                    progress['stage']='review_started'
                    self.store.save_action(action_id,progress)
                    review=semantic_review(self.client,budget,run['task'],candidate)
                    progress.update(stage='review_saved',review=review)
                    self.store.save_action(action_id,progress)
                validation['semantic_review']=review
                if review['verdict']!='accept':raise ValueError('语义审查：'+'；'.join(review['issues']))
            parent=call['arguments'].get('evidence_id'); parents=[parent] if parent else []
            meta=self.evidence.register(run,action_id,payload,validation,parents)
            run['evidence'][meta['id']]=meta;run['feedback']='新增证据：'+meta['id']
            if run['subtask']:run['subtask_results'].append(meta)
            completion_event=(run['run_id'],'evidence_registered',meta)
            result={'run':run,'route':target}
        except BudgetExceeded as exc: result=self._finish_error(run,str(exc))
        except ValueError as exc:result=self._retry(run,target,str(exc))
        except Exception as exc:result=self._finish_error(run,'工具失败：'+type(exc).__name__)
        return self.store.complete_action(action_id,result,completion_event)

    def _review(self,state):
        """最终结论审查节点"""
        run=deepcopy(state['run']);budget=self.budget(run)
        try:
            validate_findings(run['candidate'],run,self.evidence)
            if self.review and run['candidate']:
                context=build_final_review_context(run,self.evidence,self.catalog,self.config.max_context_chars)
                
                reviewed=semantic_review(self.client,budget,run['task'],context,True)
                run['final_review']=reviewed
                emit(logging.INFO if reviewed['verdict']=='accept' else logging.WARNING,'final_review_result',
                     verdict=reviewed['verdict'],issue_count=len(reviewed['issues']))
                if reviewed['verdict']!='accept':return self._retry(run,'analyst','最终审查：'+'；'.join(reviewed['issues']))
            run['findings']=run['candidate']
            if run['status']!='partial':run['status']='completed' if run['findings'] else 'partial'
            return {'run':run,'route':'report'}
        except BudgetExceeded as exc:return self._finish_error(run,str(exc))
        except ValueError as exc:return self._retry(run,'analyst',str(exc))
        except Exception as exc:return self._finish_error(run,'审查失败：'+type(exc).__name__)

    def _report(self,state):
        """撰写报告与收尾节点"""
        run=deepcopy(state['run']);budget=self.budget(run)
        visible=self.evidence.accepted(run)
        run['withheld_evidence']={eid:meta for eid,meta in run['evidence'].items() if eid not in visible}
        run['evidence']=visible
        run['findings']=[f for f in run['findings'] if set(f.get('evidence_ids',[]))<=set(visible)]
        run['report_path']=report(run,self.evidence,self.store,budget)
        run['usage']=budget.read()
        write_json(self.store.artifact(f"runs/{run['run_id']}/result.json"),run)
        self.store.save_session(run['session_id'],run['owner'],{
            'task':run['task'],'findings':run['findings'],'evidence':run['evidence'],
            'dataset_version':run['dataset_version'],'metric_version':run['metric_version'],
            'run_id':run['run_id'],'report_path':run['report_path'],
            'history':((run.get('previous') or {}).get('history',[])+[
                {'question':run['original_question'],'status':run['status'],'findings':run['findings']}])[-6:]})
        self.store.event(run['run_id'],'finished',{'status':run['status'],'usage':run['usage']})
        events=[{'kind':kind,'payload':json.loads(payload)} for kind,payload in self.store.conn.execute(
            'SELECT kind,payload FROM events WHERE run_id=? ORDER BY id',(run['run_id'],))]
        write_json(self.store.artifact(f"runs/{run['run_id']}/trace.json"),events)
        return {'run':run,'route':'report'}
