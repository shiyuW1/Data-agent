# 当前架构

main.py → cli.py → commands/investigate.py或commands/query.py。


## 分析流程

会话解析 → 分析Agent提出子任务 → 执行Agent提出工具调用 → 程序执行并校验 → 保存待审查证据 → 执行者提交证据ID → 独立subtask_review节点审查交付及依赖 → 分析者继续调查或提出结论 → 最终审查与报告。

证据文件保持不可变，方法状态存在运行状态的证据元数据中。pending/rejected仅能在所属子任务内读取；accepted可供分析、结论引用及会话复用；superseded表示未交付的旧分支。报告只展示accepted，其余元数据保留在result.json的withheld_evidence中用于排查。无方法状态的旧证据不自动视为已通过。

子任务审查从提交的证据ID递归读取parents，核对行动账本中的真实工具参数和结果；不审查不再被依赖的废弃分支。只提交下游图表不能隐藏未通过的查询上游。延续当前策略：新的查询/比较/比率方法触发模型审查；仅读取已接受证据或基于已接受来源绘图时按程序策略放行，记录program_only，不宣称模型审查过图表。新增工具需明确该策略。

finish_subtask的提交先由LangGraph保存，再进入subtask_review。节点恢复复用审查结果及回执，不重新调用执行Agent；未知结果保守停止。子任务审查缓存包含任务、提交及依赖哈希、工具参数、版本和提示词指纹。

dual模式限制分析者只委派子任务；single对照模式允许直接工具请求。模型不直接执行数据库或系统操作。

## 模块职责

- workflow/contracts.py：Pydantic通信协议。
- workflow/agents：分析者、执行者、模型客户端。
- workflow/context：会话解析、上下文选择。
- workflow/tools：查询分发、比较、比率分解、数据覆盖检查、绘图。
- workflow/persistence：本地会话与事件、证据、经验。
- workflow/validation.py：程序检查与模型审查。
- workflow/reporting.py：Markdown与HTML报告。
- text2sql/query_service.py：检索、SQL生成和只读执行的可复用服务。
- text2sql/query_runner.py：独立查询模式的保存与报告适配器。

Milvus主要存放表结构、指标与SQL示例；业务数字来自SQLite。业务知识构建读取docs/architecture/business_data_model.md，文档内容也是运行依赖。

会话上下文用于继承本次任务条件，经验库用于复用经审核的方法；二者不等同。解释模式允许同会话且数据、指标版本一致时复用旧证据。
