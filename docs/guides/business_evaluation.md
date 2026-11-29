# 固定业务验收v1

这是开发验收集，不是盲测或通用行业准确率基准。部分问题与既有SQL示例相近，应在交付时披露。验收期间冻结生产代码与提示词；发现失败先记录，不边修改边覆盖原结果。

## 场景和独立参考

- Q01～Q08：净GMV、取消率、lose率、城市内排名、订单数、每日趋势、状态筛选、空结果。
- F01～F05：首次查询、限定渠道、替换日期、解释复用、切换新问题并清除旧筛选。
- C01～C02：模糊问题澄清、补充回答后继续。
- A01～A02：净GMV周期比较、lose率组内与结构效应分解。
- U01：缺少成本数据时拒绝用净GMV冒充净利润。

参考SQL和公式位于evaluations/business_cases.py。只读取合成SQLite业务库，不调用生产统计工具，不读取生成数据时的答案标签，不传给Agent或向量知识库。每次保存参考答案、数据哈希、代码/配置/提示词指纹。

## 操作

在项目根目录使用独立解释器：

    & '.\.conda\python.exe' -B -m evaluations.evaluate_business
    & '.\.conda\python.exe' -B -m evaluations.evaluate_business --prepare
    & '.\.conda\python.exe' -B -m evaluations.evaluate_business --live --case Q01 C01
    & '.\.conda\python.exe' -B -m evaluations.evaluate_business --live --repeats 3

默认仅计划；prepare只生成参考。live连接真实Milvus、BGE-M3及DeepSeek并产生费用。每轮使用独立会话存储，关闭经验读写，避免重复运行间污染。选择F04会自动纳入F01～F03；依赖未完成时后续记dependency_blocked，不偷偷重开会话。

架构对照示例：

    & '.\.conda\python.exe' -B -m evaluations.evaluate_business --live --case Q01 Q02 Q03 --strategies text2sql single dual --repeats 3

text2sql仅评Q类独立查询，不将缺少会话/工具的模式与多步分析直接混算。已有工作流预算继续生效；评估器不添加自动重试。诊断事件出现模型服务类异常时记录service_blocked.json并停止本批，后续试次未执行，不计作通过；恢复服务后显式重跑。

## 自动检查和人工复核

自动检查按业务键匹配全部参考列、完整行集和有限数值，拒绝重复键及截断结果。分析模式要求最终结论引用匹配证据或其后代，且最终审查接受；A类必须包含相应计算工具的结果。解释要求同一证据、零工具调用。字段别名属于这些固定任务的输出协议。

自动通过不代表自然语言结论全部正确。每次运行产生manual_review.json，应逐条检查：

1. 是否回答了完整问题，是否遗漏用户要求。
2. 日期、筛选、金额/比率单位是否正确，结论数字与引用证据是否一致。
3. 是否把统计贡献或相关性写成已证实的业务原因。
4. 空结果、澄清或拒答理由是否合理；普通服务失败不能算正确拒答。
5. 图表若存在，其标签与数值是否匹配证据。v1不强制所有任务生成图表。

人工填写verdict为pass/fail，note记录依据及错误；pending不能计为最终验收通过。U01始终需要人工判断，不按failed状态自动奖励。没有另加LLM裁判，以免把同源模型认同当作真值。

输出位于outputs/evaluations/business_v1_*：manifest.json、references.json、各试次详情、summary.json/summary.md和manual_review.json。原始usage保留token用量，未配置模型单价时不估算金额。summary只汇总实际执行策略；未执行或待人工不伪装成通过。

## 本阶段交付条件

先完整跑一轮定位失败，再冻结修订后的版本重复三轮。分别报告每类通过数/总数、依赖阻塞、人工未审、耗时和调用次数，不能只给合并准确率。关键错误（越权、伪造利润、未审结论当作事实）应为零；未达到的场景列为已知限制，不删除失败样本提高分数。

运行时异常注入、经验撤回属于离线工程测试，本业务集不替代这些测试。真实经验召回收益、强制图表任务、未见业务问题泛化可作为下一版评估，不能从v1结果推断已通过。
