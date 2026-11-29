# 项目恢复记录（2026-11-16）

## 2026-11-24：合计行防护与读取乒乓循环修复（P0+P1）

- 问题：实例运行bfa9756de18f4f67be6461f7625f8502（acceptance-05，渠道A两期房态lose率分解）failed，工具预算15次耗尽。trace显示decompose_ratio成功后执行者在两份证据间交替read_evidence共11次，从未finish_subtask；usage中prompt_tokens精确交替7069/6758证实确定性循环。另有潜伏数值错误：query_data把整体汇总UNION成agent_id='ALL'行混入分组宽表，decompose_ratio把ALL当普通分组，权重与贡献全部稀释一半，最大正向“分组”变成伪分组ALL（1.243pp）而非A002（真实2.357pp）；因ALL行恰等于其余各行之和，分子分母同翻倍、整体比率不变，分解恒等式校验无法识破。历史运行未触发循环是因为要么单证据子任务，要么交付契约指向最后一份证据（如acceptance-04）；本次首次出现“交付契约指向中间证据+多交付物捆绑”形态。
- P0（合计行防护）：statistics.py新增reject_total_row，compare_periods与decompose_ratio在数值校验后检测“某行各期数值等于其余分组之和”（math.isclose容差，至少3行且非全零才判），命中即拒绝并指明行名与修正路径（剔除该行或单独查询整体汇总）；不静默剔除，避免擅自改数据语义。executor.md/analyst.md同步：宽表只含互斥分组明细行，不混入ALL/总计行；整体汇总用统计工具summary，需要整体明细分列时单独查询。
- P1（循环修复，三层）：①executor.py上下文新增subtask_reads（本子任务各证据最近一次读取页，多份内容同时可见）与subtask_action_history（已发出调用及关键参数，上限30条）；超24000字符时先丢弃较早读取页并记录subtask_reads_omitted，再超限才报错。②runtime规则A硬拦截：请求页内容已在subtask_reads完整可见（同证据同offset同limit且未被省略）时重读是可证明的冗余，拒绝并列出当前可提交ID清单、指引finish_subtask；内容因换页或超限省略而不可见时不拦截，保留合法重读路径（每份证据只缓存最近一页，分页0→2→0仍可重读旧页）。③规则B软提示：同页读取≥2次时反馈追加次数与可提交清单，不拦截；读取反馈改为随实际可见状态生成（本页见last_tool_result，其他已读页见subtask_reads）。新子任务初始化时重置缓存与历史；旧检查点无新字段时按默认值兼容。
- 行为变更：取代同日早前“内容失效后允许重读”的放行策略——读取缓存使非读取工具清场后内容仍可见，此时重读改为拦截（test_read_chart_read_in_same_subtask相应改为test_read_chart_reread_blocked_while_cached_visible）；真正不可见（换页/超限省略）的重读仍放行。拦截走现有_retry计入修复次数，不耗工具预算；预算仍是最终兜底。
- 验证：新增tests/test_total_row_guard.py六项（ALL行拒绝且反馈可操作、浮点舍入容差、两行/全零不误判、正常宽表贡献恒等式成立且A002为最大正向）；test_evidence_read.py新增交替重读拦截、执行者上下文携带历史与缓存、超限降级后重读放行三项；定向15项、全量148项离线回归全部通过（61.515秒）。本轮未调用真实模型；请用新session重测acceptance-05原问题，验收标准：正常finish、A002贡献约2.36pp且为最大正向代理商、无ALL伪分组；原失败产物保留。
- 边界：合计行检测是启发式，真实分组恰好等于其余之和的极端情形会被误拦，反馈以“疑似”措辞并给出确认路径；未处理本次运行中分析者action_note协议幻觉（已自愈，仅多耗一次调用）；未提高预算或放宽审查。

## 2026-11-24：finish_subtask允许提交指定输入证据，拒绝反馈列出可提交清单

- 问题：重测运行958660f12d99493eb1ab5a73e2fc6d99中，新绘图链路前半段已生效：分析者用expected_output.chart声明完整约定，执行者一次render_chart参数逐项匹配，artifact/applied_spec正常登记，无重复绘图。但执行者随后三次finish_subtask均被协议校验拒绝（“子任务结束必须引用本次产生或成功读取的证据”），修复次数耗尽后partial，图表证据停在pending。被拒参数不落盘，但合法集合当时只有图表ID，上下文唯一其他真实ID是上游查询证据，推断为提交了[图表,输入证据]。
- 根因：提交合法集合只含本子任务subtask_results与subtask_read_ids；本次执行者未先read_evidence直接绘图（更高效路径），分析者声明的输入证据虽accepted且可见，却不在可提交范围；上轮executor.md“可一并提交数据证据”未说明此限制。拒绝反馈不指出非法ID也不列可提交清单，模型无从修正，与重复绘图拦截旧缺陷同类。上次运行09b1…恰好先读了输入证据，掩盖了该缝隙。
- 修复：agents/executor.py与runtime._submitted_records的合法集合同步加入subtask_input_evidence_ids（分析者委派时已验证accepted），输入证据可直接随产物交付，不必先read_evidence；方法审查仍递归追溯依赖链，pending/superseded规则不变。两处拒绝反馈拆分为结构错误/重复ID/非法ID三类，非法时列出具体非法ID与当前可提交ID清单。
- executor.md同步：明确finish_subtask可引用的三类证据（本子任务新产生/成功读取/分析者指定输入），绘图子任务“一并提交数据证据”补充同样的范围限制；未改预算、审查标准或重试次数。
- 验证：test_chart_delivery.py新增3项（复现958660f1路径：未读直接绘图后图表+指定输入一并提交放行且免模型审查；提交非指定输入的上游证据仍拒绝但反馈含非法ID与可提交清单；_submitted_records同范围拒绝与重复ID拦截）；定向31项、全量139项离线回归全部通过（77.434秒）。本轮未调用真实模型；请用新session重测，原失败产物保留。

## 2026-11-24：图表交付统一结构化约定（能力Schema、产物反馈、程序对照）

- 问题：真实任务09b1a22ee8374569840f7872f26293d3中render_chart首次已成功生成图表证据，但执行者上下文只有不含产物信息的精简元数据（method_status=pending），重复调用拦截反馈也不给证据ID；执行者反复重发相同绘图请求，修复次数耗尽后partial。分析者的“中文渠道名、柱顶数值”要求只在objective自由文本里，工具只有x/y/title，三者脱节。
- 第一步（工具能力）：contracts.py新增ChartSpec（chart_type/x/y及可选title、x_label、y_label、label_mapping、show_values、value_format、sort_by、sort_descending，含字段描述与value_format格式校验）；registry.ChartArgs改为继承ChartSpec，只补充evidence_id与必填title。charts.py真实实现全部新参数：标签映射、轴标题、数值标注（柱状图textposition=auto，折线/散点+text）、Python数值格式、按列排序（数值列数值序，否则字符串序）；排序字段不存在时报错并列出可用列。保留原有标签不预转义策略。未开放Plotly全部配置。
- 能力单一来源：analyst.py双 Agent模式不再维护“柱状图或折线图”自然语言描述，改为下发chart_capability=ChartSpec.model_json_schema()；执行者的render_chart参数Schema由ChartArgs继承同一类型生成，两侧不会各自过期。
- 第二步（交付约定）：ExpectedOutput新增可选chart字段，类型复用ChartSpec；查询子任务不带chart，绘图子任务必须交付图表证据。analyst.md说明展示要求落在expected_output.chart并新增绘图委派示例（test_prompt_examples同步校验三个示例）；只声明用户要求或合理默认的配置。
- 第三步（产物反馈）：evidence.register的元数据新增程序生成的execution_status=succeeded；图表证据额外带artifact（type/path/exists，exists按真实文件检查）与applied_spec（来自工具返回的chart_spec），随现有subtask_results进入执行者上下文，不新建状态系统。executor.md明确pending只表示待审查不是执行失败，产物满足约定时提交finish_subtask。context_builder为分析者证据项补充artifact/applied_spec。
- 第四步（程序对照）：charts.py新增check_chart_delivery，runtime._finish_subtask在字段检查后、方法审查前对声明了chart的子任务校验：提交中必须有render_chart证据（数据表不能冒充）；图表文件存在且非空；实际chart_spec符合约定；图表依赖链包含分析者指定的输入证据。只检查约定中非默认的展示要求（未声明的功能不成为必须条件）；label_mapping允许执行者补充额外映射但约定项必须原样满足。不符时返回具体差异（如“要求show_values=true，实际为false”）并指明无需重新查询；不自动替模型结束。纯绘图子任务仍免模型方法审查（program_only）。
- 重复绘图拦截：runtime._tool成功去重分支按EvidenceStore.register的ID规则算出已有证据ID；render_chart重复时反馈“相同配置已生成图表，证据ID为E_xxx…提交finish_subtask”，其他工具的成功去重反馈也附带证据ID；失败请求拦截与read_evidence重读规则不变。
- 边界：程序检查证明产物与配置符合约定，不证明视觉效果清晰；交付验收仍应打开图表检查。旧证据无artifact/applied_spec字段时向后兼容；未提高预算或放宽审查。本轮未调用真实模型，不据此宣称模型必然选对参数；请用新session重测原问题，原失败产物保留。
- 验证：新增tests/test_chart_delivery.py共14项离线测试（真实Plotly渲染验证映射/标注/格式/排序/轴标题、Schema同源、交付检查放行与四类拒绝、未声明选项不强制、重复绘图反馈带证据ID）；修正ChartArgs.title重声明丢失描述、输入证据测试误用祖先链两处后，专项14项通过；全量136项离线回归全部通过（81.545秒）。

## 2026-11-24：同子任务阅读内容失效后允许重读

- 任务5c7d284b8afb40749d698ef58499b4fa先出现两次非法hypotheses_note字段，随后正确取数并生成图表；非读取工具清除了last_tool_result，同子任务再次读取被seen拦截，第三次错误触发修复耗尽。上轮跨子任务修复未覆盖此路径。
- runtime._tool仅调整已有成功请求去重分支：read_evidence历史payload与当前last_tool_result一致时仍拒绝重复；当前内容为空或已换成其他页时，允许走正常读取流程。其他工具的成功去重及失败请求拦截不变。不新增字段、缓存体系、重试次数或针对绘图的特例，保留原有注释。
- 重新读取仍经过正常证据权限/完整性读取检查，记录读取事件并消耗一次工具预算，不登记新证据；同一action回执重放仍直接复用且不重复计预算。不同页反复切换仍受全局工具调用预算约束。
- 在现有test_evidence_read.py新增同子任务真实读取→绘图→重读及分页0→2→0测试；保留内容可见时重复拦截、跨子任务重读、权限与回执恢复测试。完整122项离线回归全部通过（100.590秒）；本轮未调用真实模型。
- 本轮不处理hypotheses_note协议错误、不拆分错误计数、不修改多余澄清问题。请用新session重测完整问题，原失败产物保留。

## 2026-11-23：跨子任务读取证据去重范围修复

- 真实任务112655733cce4104a411b3177c666d51已正确查询四项渠道指标，但进入绘图子任务后last_tool_result被清空；相同read_evidence仍被全任务seen拦截，三次拒绝后partial，尚未调用绘图工具。
- runtime._tool仅对有子任务的read_evidence在去重签名中加入subtask_id。新子任务可重读，同子任务相同请求仍拒绝；其他工具和单Agent模式沿用原去重范围。保持action_id、回执重放、权限检查、工具预算及模型修复额度不变；每次合法的新读取正常计一次工具调用。
- 生产代码只增加3行（含注释），不加缓存恢复分支、异常重试或新配置，不修改既有注释。未处理第一个问题中的多余澄清和局部回答导致任务范围缩小。
- 在现有test_evidence_read.py补充两项测试：完整图流程跨子任务重读同一证据后实际生成图表；同子任务重复拦截及同一行动回执重放不重复计预算。4项阅读专项测试通过（3.333秒），完整120项离线回归全部通过（37.819秒）；未调用真实模型，不据此宣称模型必然选择正确工具。
- 新测试请使用新session，保留历史partial结果；本次不迁移旧运行的去重签名。

## 2026-11-23：通信格式示例先行（未修改重试机制）

- 按用户批准的轻量方案，仅在analyst/executor系统提示词追加通信示例。analyst提供符合当前协议的完整request_action与propose_finish对象，明确plan/hypotheses位于顶层、单轮只输出一个JSON；示例任务和证据不得照抄。executor用原生tool_calls的分轮顺序示意，明确计算返回后才能结束，不要求每个任务都计算。
- 新增tests/test_prompt_examples.py，直接提取提示词JSON并用现有协议校验；复现action.plan/action.hypotheses错误嵌套并确认仍拒绝。没有新增Agent、异常体系或重试函数；未改运行时代码、预算、协议、审查标准及用户原有注释。
- 2项示例测试通过；完整118项离线测试在获准沙箱外运行后全部通过（35.586秒）。沙箱内首次测试因临时目录SQLite/清理权限失败，不能计为代码回归失败或测试通过。
- 真实评估business_v1_9a1aa88ffe8140b39043486cf1cc26d3在沙箱内无法连接Milvus，未进入模型评估。获准沙箱外运行business_v1_cc5ce2f02798416486e7ba910f09d74a，F01/F02/F03/A02各计划两次：原始机器结果5/8通过；第一轮F01保存预算文件时PermissionError导致partial，F02/F03依赖阻塞；第二轮追问链全部通过，A02两轮都通过。
- 本批12次分析者、23次执行者调用均未观察到JSON/schema/多工具协议错误，未触发action_retry。模型输出改善仅是本批观察：样本小，历史失败版本还包含后续已完成的主路径精简差异，不能当作严格同代码A/B实验或泛化准确率。
- 为补齐F03第二次实际验证，显式补跑business_v1_e73cea096b1b4858b431a1ddbfdb5ba5；F01在analyst调用前保存预算时再次PermissionError，F02/F03未执行。未修改文件写入逻辑或无限重跑；F03重复验证仍待文件替换问题排查后补齐。原始失败全部保留。
- 人工复核：F03继承渠道A及channel_id/value字段、CNY单位并正确切换10月1～7日，净GMV831713.39元；A02两次分解与参考一致，最大正向贡献A002且未宣称接口/合同因果。第二次A02的limitations出现“比率为比率之和口径”不准确，应为分子总和/分母总和；另有占比表述需区分模型衍生计算与工具产物。机器PASS不等于文字完全正确，本次未扩大提示词修复范围。
- 详细评估说明见该批次review_notes.md。下一步优先排查budget.json临时文件replace的PermissionError并补齐F03；不凭这次结果直接提高预算或增加协议重试。

## 2026-11-23：主路径局部精简

- 保留现有图节点、行动账本、回执、恢复顺序和持久化格式；不合并去重机制，不删除磁盘读取边界校验、追问继承或实体归一化。
- QueryService信任入口已构造的QueryRequest；EvidenceStore.register信任调用方已通过的validate_payload；报告可见性只由runtime._report筛选，渲染阶段复用本次读取的图表信息。
- runtime移除双Agent协议已保证的重复分支、重复赋值和无用导入，部分必需状态直接索引。将单工具方法审查材料组装抽为私有函数，工具结果不合格时提前返回，减少正常路径嵌套。
- 节点的KeyError/TypeError不再转为模型重试或用户澄清；工具非ValueError异常走失败收尾。现有ValueError业务/协议处理保留，本轮未引入新的异常分类体系，也未修改QueryService内部SQL修复策略。
- 新增内部错误及工具I/O失败回归。首轮测试因沙箱临时目录权限失败；获准在沙箱外重跑后116项离线测试全部通过（35.141秒），未调用真实模型，不据此宣称模型效果改善。

## 2026-11-23：补齐交付契约三个边界

- conversation.resolve使用Pydantic的model_fields_set区分未提供与显式空值：省略才继承，空列表/字典清除旧要求。解析提示词说明此语义及标准单位；不改变TaskSpec持久化格式。
- runtime._check_delivery_contract沿已接受证据parents追溯工具使用，拒绝循环或不可读依赖；仅直接交付证据的列用于字段与单位检查，避免上游有字段就算最终交付。
- 单位检查对output_units单独生效，要求所有直接交付且含该列的证据声明符合要求；缺失或矛盾均拒绝。仅核对声明，不冒充对SQL换算的数学证明。
- 在现有test_delivery_contract.py增加显式清除、单位匹配/不匹配、图表祖先工具、上游字段不能充当交付和循环边界测试。保留原有用户注释及其他业务逻辑。
- 第一步验证：113项离线测试通过。首轮定向真实评估business_v1_d7962ac6c06c41a39659c2461b7f6dfe暴露解析契约误用：output_units键写指标ID而非value；普通“比较”被误提取为compare_periods，且自创未要求的输出字段。原始失败保留，未放宽单位校验。
- 第二步：Resolution字段schema与conversation提示词明确单位绑定实际输出列、没有指定列名时单位要求留在objective、不从比较动词推导必用工具。business_v1_598d3386ce39417aa17c605d96ae452d中Q03通过，A01/A02仍因工具输出格式与子任务列名不一致及模型协议错误未完成。
- 第三步：Registry集中声明compare_periods/decompose_ratio实际输出列和summary，Analyst/Executor共享tool_output_contracts；提示词只说明如何使用该元数据，不按具体业务指标写特例。ModelClient的多工具调用错误反馈带数量/名称及分轮指引，仍拒绝批量执行，不悄悄取首个调用。
- 新增工具输出元数据与真实结果格式一致性测试；最终114项离线测试通过（37.752秒）。
- 第三步两项真实探测business_v1_87c34548675d41aeb070c04bde4a32c8：A01通过，A02已正确取宽表并调用分解，但随后工具参数JSON Extra data与重复读取导致失败，不能宣称稳定完成。
- Hugging Face联网检查曾拖慢模型加载；后续命令仅在当前子进程设置HF_HUB_OFFLINE=1和TRANSFORMERS_OFFLINE=1，读取已有BGE缓存。DeepSeek和Milvus仍真实调用，不改用户.env或系统环境。
- 最终审查正反例目录final_review_5ae1e7ca5d0c4337973bccf878c572f8：5例各3次，15/15标签匹配；阅读理由核心均识别对应问题，但部分额外意见较冗余（如可靠性负例附带任务完整性意见），不称为通用审查准确率。reviewer提示词在后续修订中未改变。
- 当前修订版完整定向评估business_v1_64c0676036ff4dbc9c08a0cdfb69e6af：12场景8通过、F03失败、A02 partial、F04/F05依赖阻塞。Q03/Q06、字段交付、渠道映射、C02恢复、A01必用工具和U01终态已在本轮验证。
- A02完整分解证据与参考匹配，但候选报告遗漏部分代理商贡献，最终审查正确拦截；此前JSON错误消耗共用修复次数，无法继续修正。F03为JSON Extra data与plan错误嵌套。没有提高预算或放松通过条件掩盖失败。
- 本轮Codex复核与后续建议写入该目录review_notes.md。未运行全量三轮与架构对照，当前重点转为结构化输出恢复和分阶段修复预算。所有失败及不同版本manifest均保留；首轮停跑请求执行时进程已自然完成，未实际终止其他进程。

## 2026-11-22：批次2额度恢复后补测

- 用户恢复API额度后，对Q08、F01～F05、C01～C02、A01～A02、U01共11场景各补测一次；生产代码、提示词、配置与业务数据哈希均与首轮一致，未发生服务异常。
- 输出目录outputs/evaluations/business_v1_94ee5fcaf36b482db567e650393c122a。严格自动检查4/10通过，6项不通过，U01单独阅读复核；不将此比例直接表述为数值正确率。
- F01/F02/F03/C02数值、日期与渠道正确，但用户要求的value被改为net_gmv，原始FAIL保留。A01数值正确却未调用明确要求的compare_periods，仍不满足任务契约。F04零工具解释复用、F05切题清筛选、C01澄清、Q08空结果通过。
- U01明确说明缺少成本/利润数据，不以GMV冒充利润；阅读复核认为拒答边界合理，但终态为awaiting_user。人工清单仍pending，Codex诊断另存review_notes.md。
- A02首次因渠道名称/ID映射暂停。额外提供CH01后继续，结果另存A02_after_clarification.json：长表24行被直接传入要求group唯一的比率分解工具，且两期映射同列；程序拦截“分组重复”，模型重复相同请求，最终失败。未把额外澄清后的结果覆盖原始场景快照或通过率。
- 下一优先项为工具输入数据结构契约及错误后修正、端到端输出/工具要求传递、统一实体映射和首轮发现的报告过度解读。未改生产代码，不重复跑离线测试；三轮验收仍未完成。

## 2026-11-22：批次2固定业务验收首轮（未最终通过）

- 新增evaluations/business_cases.py：18个固定场景，覆盖查询、排名、空结果、会话条件修改/解释/切题、澄清恢复、加总比较、比率分解及利润拒答。参考仅来自独立只读SQL和数学公式，不调用生产统计工具、不进入RAG。
- 新增evaluations/evaluate_business.py：默认计划，--prepare生成参考，--live执行；支持选择场景、1～5次重复及dual/single/text2sql对照。追问自动纳入依赖；独立查询模式只评Q类。记录指纹、参考、逐次结果、usage、汇总和人工复核清单。
- 自动通过要求完整数值匹配、最终结论引用匹配证据及最终审查接受；解释还要求零工具和原证据复用。U01拒答不自动判为通过，避免奖励服务错误。自然语言语义和因果边界仍须阅读复核。
- 真实冒烟Q01/C01通过。随后完整首轮目录outputs/evaluations/business_v1_edc670dec690425fbe79ee3d673d67a6：6个自动通过、Q06业务失败、6个APIStatusError、5个依赖阻塞。事后最小诊断请求HTTP 402，停止真实调用；不把混合服务失败的6/17作为模型准确率。
- 发现Q06渠道名称被当作channel_id及空结果重试循环；Q03虽数值通过，正文由样本次数推断估计可靠，证据不足。详细Codex复核见该目录review_notes.md；未将其伪装为独立人工标签。
- 本轮结束后评估器新增服务错误停跑逻辑和专项测试，不改写原始结果。生产代码/提示词未改；三轮重复、架构对照、追问及复杂分析最终验收仍待恢复API并处理已发现问题。
- 新增tests/test_business_evaluation.py验证参考、比对器、引用/完整性、依赖、安全默认及服务错误作用域；使用指南见docs/guides/business_evaluation.md。
- 全量离线回归：64项全部通过（22.558秒）。这不抵消真实评估中的业务失败、报告质量问题及服务阻塞。

## 2026-11-22：批次1工程收尾

- C1：evaluate_live_followups.main(argv=None)加入argparse和互斥的--live/--dry-run。默认、--dry-run及--help均在读取.env、创建产物目录、初始化模型和向量服务之前退出。场景内容及真实评估顺序不变。
- C3：移除commands/investigate.py未使用的uuid导入；registry.py改为使用已存在的模块级json导入；business_catalog.json的documentation修正为实际docs/architecture/business_data_model.md。
- 版本影响：documentation属于完整指标目录摘要，因此metric_version会变化，旧证据/旧经验不能自动用于新版本。建议使用新session；不迁移旧中断任务，不改历史结果。知识库文档构建不使用该metadata字段，本次修改不会改变Milvus知识集合指纹，不需要为此重建向量库。
- 将tests/tests/test_final_review_context.py移到tests/test_final_review_context.py，保留文件内容；统一python -B -m unittest discover -s tests -v即可包含9项最终审查测试。未递归删除旧目录或缓存。
- 新增tests/test_engineering_boundaries.py六项测试：安全评估入口、预算计数持久化和拒绝边界、模型预算耗尽失败报告、最终审查预算耗尽保留证据而不发布结论、SDK超时无隐式重试及失败收尾、经验审批/撤回/所有者与版本过滤。向量客户端故意返回已撤回及越权ID，验证SQLite真值过滤仍生效。
- 预算耗尽和超时测试验证现有收尾行为，本轮未新增预算预留机制或修改分析业务逻辑。跨会话经验测试使用模拟向量服务，不证明真实语义召回质量。
- 更新README及使用指南，统一测试与评估命令。验证：python -B -m unittest discover -s tests -v一次发现并通过58项测试（20.115秒）；其中新增6项、迁入9项。未调用真实模型或Milvus，未改业务数据和历史产物。

## 当前交付边界（以上述最新修复记录为准）

- 本地单进程；owner是命名空间，不是生产认证。执行结果未知时保守停止；不提供跨外部API和多存储的exactly-once保证。
- 超时测试验证SDK超时后的处理；软时间预算不等于进程强制终止。尚未预留最终审查调用预算，耗尽时输出partial/failed，不能视为完整分析。
- 合成数据覆盖检查未推广到真实稀疏业务数据；真实模型效果需在批次2扩大固定评估集验证。
- 工程测试不等于模型准确率；经验审批撤回边界已离线覆盖，真实Milvus召回和经验收益尚需效果评估。

## 2026-11-22：C2结构化诊断日志

- 新增stayinsight/diagnostics.py，使用Python标准logging输出JSON Lines；每行包含UTC时间、级别、事件及运行上下文。ContextVar隔离run_id/session_id/node；invocation_id区分同一次任务的启动与恢复。独立logger不改全局root logger，不收集第三方SDK原始日志。
- workflow/runtime.py统一包装节点，记录开始、结束、耗时、路由、暂停与异常；记录工具执行/回执复用、子任务方法审查、最终审查、重试及停止。澄清interrupt记为正常等待；原有路由、工具预算和业务回执规则不变。
- workflow/agents/model_client.py记录模型角色、调用开始/结束/失败与耗时；text2sql/query_service.py记录SQL生成尝试、校验拒绝、查询阶段、完成状态和结果行数。原SDK重试策略不变。
- text2sql/query_runner.py给独立查询入口绑定自己的任务上下文，并在查询后关闭日志handler。直接调用QueryService但未绑定诊断上下文时不自动创建日志文件。
- 默认主流程日志为outputs/investigations/diagnostics.jsonl；独立查询为outputs/text2sql/diagnostics.jsonl。传入自定义output_root时跟随该目录，例如评估runtime目录。每个文件达到约2 MiB轮转，最多保留2个备份；目前面向本地单进程使用，不保证多进程共享同一文件的轮转安全。
- 日志只记录代码指定的字段，不写密钥、提示词、用户问题、SQL正文、绑定参数或结果单元格。异常只记录类型和栈位置（文件名、行号、函数名），不写异常正文、源代码行或局部变量。该约束针对新增诊断日志，不改变原有业务审计产物内容。
- trace.json/SQLite events继续承担业务审计和证据追溯；diagnostics.jsonl承担排障，重放可能产生重复执行尝试日志，不作为幂等回执。CLI的print仍用于展示报告，不需要全部替换成logging。旧运行不补写历史日志。
- 新增tests/test_diagnostics.py共6项离线测试：上下文恢复与重复handler、异常正文过滤、成功工作流关联、失败重试、暂停恢复、模型异常及独立查询入口（部分测试同时覆盖多个边界）。未调用真实API。
- 验证：首次完整顶层回归41项通过；随后补充的2项测试随日志专项6项全部通过；嵌套最终审查9项通过，合计覆盖52个不同测试。未调用真实模型，不代表真实模型准确率验证。

## 2026-11-19：B4统一DeepSeek配置读取

- settings.py新增load_deepseek_settings，统一读取DEEPSEEK_API_KEY、DEEPSEEK_MODEL及可选DEEPSEEK_BASE_URL。必填变量缺失、空字符串、纯空格均抛出带设置说明的ValueError，错误只列缺失变量名，不输出凭据。
- workflow/agents/model_client.py和text2sql/sql_generator.py均使用该函数，先校验再创建SDK客户端；消除原有裸KeyError及两套校验口径。保留45秒超时与SDK禁用自动重试的设置。
- BASE_URL缺失或空白时使用原默认地址https://api.deepseek.com；显式配置的非空地址及模型名继续使用调用方设置，去除首尾空白。不默认猜测模型名称。
- scripts/build_text2sql_kb.py的配置存在性检查复用同一规则，避免空格被错误标为已配置；不因知识库构建不需要的模型凭据而增加强制失败条件。
- tests/test_model_settings.py新增3项离线测试（含缺失、空白、默认地址、定制地址及客户端一致性子案例）。替换SDK构造器和进程环境，未读取实际.env、未修改真实密钥、未发送网络请求。
- .env仍由原有CLI/评估入口加载，共享函数仅校验当前环境；不把密钥写入settings.json或审计产物。该校验不证明密钥有效或远端模型可用。
- 验证：3项配置专项测试通过，随后顶层37项完整离线回归全部通过；本轮未调用真实模型。

## 2026-11-19：B3分析上下文可见性与预算修复

- context/context_builder.py：保留available_evidence_ids作为accepted证据的可访问目录，新增omitted_evidence_ids，明确本轮既无预览也无实际读取页的证据。目录在填充证据内容前计入预算；遇到放不下的单份证据继续尝试其他证据，不再直接break。
- 最近read_evidence的实际页优先保留，随后优先展示subtask_read_ids对应证据，再按新旧顺序填充其他预览。实际读取页保留offset/shown_rows/is_preview等信息，不以证据前8行替代后续页。
- 必要目录本身超预算时明确报错；可选经验先让出空间。最近读取页仍放不下时设置omitted_read_result_id，不伪装成已送达，即使同一证据的普通预览能够显示也保留该标记。
- runtime.py：子任务完成后仅清除未接受来源的last_tool_result；已接受来源的读取页交给下一轮分析上下文。开始新子任务时仍清空旧阅读状态。
- prompts/investigation/analyst.md：解释目录、内容省略、读取页和预览的区别，要求依据缺失情况委派读取/汇总，并禁止根据ID臆测内容或重复相同超大读取。
- 仍只允许accepted证据进入分析上下文，未审查/拒绝证据不会因读取优先级进入上下文；本轮不修改最终结论审查策略，也不提高模型预算。
- 新增tests/test_context_visibility.py七项纯离线测试；在test_subtask_review.py增加读取子任务结束后实际页送达分析者的集成测试。
- 验证：顶层34项测试、嵌套最终审查上下文9项测试全部通过，共43项；未调用真实模型。测试证明上下文构造、预算和传递边界，不代表模型一定遵循新增提示词。

## 2026-11-19：补齐子任务方法审查的四处边界

### 改动一：区分程序检查通过与方法可接受

- persistence/evidence.py：证据元数据增加method_status及method_subtask_id，状态为pending、rejected、accepted、superseded；原证据JSON及文件哈希不因方法审查而改写。原validation.status只证明原始程序/工具检查，不能单独作为公开引用许可。
- 默认read只接受accepted；工具通过allow_pending=True读取当前子任务内的pending/rejected进行计算或修正，禁止跨子任务使用未通过结果。
- agents/executor.py、tools/registry.py：执行者仅能看到及使用正式证据和当前子任务结果，保留多步计算能力。
- context/context_builder.py：分析者证据目录、预览及last_tool_result过滤未接受结果；最终引用通过默认read拒绝未接受证据。
- runtime.py、reporting.py：报告和会话只保留accepted，未接受结果移入结果文件的withheld_evidence作审计。预算耗尽或审查拒绝时不会将它们包装成可用证据。memory.py的经验候选也只统计accepted。
- 原因：原先子任务方法审查前已登记为accepted，失败收尾及后续追问会复用这些结果。新状态放在现有运行记录中，不增加临时/正式两套文件存储。

### 改动二：审查真实参数和完整依赖

- runtime.py新增_submitted_records，从finish_subtask明确提交的ID递归追溯不可变证据的parents，检查范围、重复ID和依赖循环。
- _subtask_method_candidate读取已有actions账本的request，核对工具名称、父证据参数和结果摘要哈希，再传入tool_call、质量检查、指标定义和方法元数据；不传rows/summary/audit。
- 上下文超限明确拒绝，不静默截断步骤。
- 原因：只有输出列不能识别baseline/current传反；仅查看最终图表也会遗漏错误查询上游。

### 改动三：拒绝后允许真正替换错误分支

- 审查范围为本次提交结果及必要依赖，不再遍历全部subtask_results。
- 拒绝结果标记rejected，允许当前执行者修正；新提交改变内容后有独立缓存键。通过后未交付的旧分支标记superseded，不进入分析、报告或会话。
- 相同被拒提交复用拒绝结论但继续消耗修复次数，避免无限提交。
- 原因：旧错误结果与修正结果一并审查，会造成修正后仍因旧错误反复失败。

### 改动四：审查成为独立检查点节点

- runtime.py注册subtask_review；_executor仅保存subtask_submission并路由，_subtask_review再执行收尾审查。
- review_key包含子任务身份、整体任务、提交上下文、证据哈希、数据/指标版本和提示词指纹。复用现有Store的actions/receipts；不新增数据库表。
- 原因：审查嵌在_executor中时，节点重放会先重新调用执行模型，可能更换动作或重复扣预算；现在恢复直接进入审查节点。
- 保留review_started未知结果停止、review_saved复用和完成事件/回执事务提交。

### 提示词、测试和运行边界

- prompts/investigation/executor.md补充实际交付ID、废弃分支及pending/rejected含义；reviewer.md补充子任务提交与依赖链规则。单Agent对照模式保持逐工具审查。
- tests/test_action_recovery.py改为验证独立节点恢复，执行者不再重新决策；新增tests/test_subtask_review.py七项测试，验证隔离、参数传递、拒绝后修正、报告/会话排除、图表上游、跨子任务限制及新Runtime恢复。
- 保留用户已有纯绘图/读取免模型审查策略；图表如依赖本次未接受的查询或计算仍触发审查。程序策略放行明确记method_review_kind=program_only。
- 已运行原19项回归、新增7项专项、嵌套目录9项最终审查上下文测试，均通过。全部模拟模型，无真实API调用。专项断言查询与比较共一次方法审查，另一次为最终结论审查。
- 历史无method_status的会话证据不自动复用，请使用新session重新取数；旧版中断检查点不保证迁移。现有固定方法评估是单工具输入，不能单独证明多步子任务LLM审查准确率，仍需用户运行新任务真实评估。
- 本轮未新增收尾预算预留，也不声称LLM判断必然正确。

## 2026-11-18：中间方法审查固定案例入口

- 新增evaluations/evaluate_method_review.py：5个固定正反例，覆盖无数据行的正常方法、合理中间步骤、错误月份、金额单位换算、基期/本期映射颠倒。
- 默认只展示计划并检查输入没有rows/summary/audit；--live显式调用当前reviewer提示词和semantic_review(final=False)，支持--case及--repeats 1至5，无自动重试。
- 每次评估保存模型、提示词快照、固定输入、判定结果和预算；预期标签与人工判定标准不传入模型。MATCH仅表示标签一致，需人工检查拒绝理由及是否越界声称已核实数据。
- 已验证默认计划及5个案例经过模拟客户端的实际semantic_review调用接口；未调用真实模型。该脚本测试固定方法输入，不执行SQL，不代替运行时上下文构造测试和端到端测试。

## 2026-11-18：A1阶段验收与A2工具恢复改进

- A1：用户反馈固定证据正反例及重复运行结果稳定，阶段性验收；不将其表述为全部业务问题的准确率保证。
- storage.py：在现有sessions.sqlite中新增actions表，保存行动请求、版本身份、工具返回结果及审查结果；complete_action将回执与对应完成事件放在同一事务中，重复提交不重复插入事件。
- runtime.py：以原有action_id读取执行进度。result_saved复用工具结果；review_saved复用审查结果；存在回执则直接返回。结果已保存的恢复不再调用工具、不重复扣工具预算。
- started/review_started表示请求可能执行但尚无已保存结果；恢复时停止自动执行并记录action_interrupted，保留已发生的预算计数。即使中断发生在请求真正发出之前，也保守停止，避免假定外部调用未发生。
- evidence.py：同一行动重复登记时校验已有文件内容，一致则复用，不一致拒绝覆盖。证据文件先保存，再提交引用它的回执；允许中断后留有尚未引用的文件。
- budget.py无需更改：恢复路径跳过已经完成的调用；不通过退款掩盖不确定调用。预算JSON、证据文件、LangGraph检查点不在同一SQLite事务中，本方案不声称跨存储或外部API的exactly-once。
- 新增tests/test_action_recovery.py，7项离线测试覆盖结果/审查断点、结果未知时停止、证据复用与冲突保护、回执事件事务回滚、重建Runtime后恢复真实LangGraph检查点。
- 验证：原12项加首批6项共18项通过；补充真实检查点恢复测试后，A2全部7项通过（当前顶层共19项）。未调用真实模型，未修改业务数据库及已有代码注释。
- 边界：限当前本地单进程串行执行；不提供并发worker抢占锁。旧版本中断任务没有actions进度，不承诺回溯修复；建议新任务验证。已知结果可以继续，未知结果需核实后重新发起任务。

以下为历史记录；涉及A1、A2当前状态时以上述记录为准。

## 2026-11-18：修复证据读取循环

- read_evidence返回独立阅读结果，保留原证据ID；支持offset/limit，单页最多100行并限制字符数，明确预览和下一页位置。
- runtime将阅读内容放入last_tool_result，供执行者及分析上下文读取；保存读取事件和回执，不登记新证据、不重复语义审查。
- 子任务可引用本次成功读取的原证据结束；每个新子任务清空阅读状态。
- 新增回归测试覆盖阅读后继续计算并完成、证据数量不变、分页、所有者隔离、回执重放不重复扣工具预算。
- 当前12项本地测试全部通过，模型为模拟。本次未重跑真实模型评估，不据此宣称A1真实审查已通过。
- 原有工具执行至回执落盘之间的崩溃窗口仍存在，本次不解决跨存储原子性。

用户删除README、历史文档、旧测试和旧状态/配置模块后，本次检查确认：

- runtime已经直接使用统一settings，不存在旧state/config的生产导入。
- 业务数据模型文档仍在，保留原文；它是知识构建输入。
- 重建README、配置使用指南、当前架构和本文件。
- 重建tests/test_current_project.py，测试实际查询服务、SQL边界、数值分解、角色分工、图流程、追问、澄清和证据访问。
- 不恢复仅测试旧InvestigationState的用例；本轮测试不等同于已删除的48项测试完整覆盖。

## 历史已知限制（2026-11-16快照，非当前待办）

此前真实模型评估存在年份被最终数字校验误拦截、中间结果审查目标不清、数据预览被误判完整性、JSON输出解析失败。这次恢复不修复上述行为，也不证明真实模型准确性。

当前是本地单进程实现，owner是隔离命名空间而非生产身份认证；软预算不等于硬超时；工具执行与回执之间仍可能存在崩溃窗口。

新测试尚未完全恢复旧集的超时、重试、预算耗尽、经验审核撤回等覆盖，应在后续改动中按风险补充，不能只以测试数量判断质量。

config/business_catalog.json中的documentation元数据仍指向旧路径docs/business_data_model.md，实际corpus读取新路径。为保持本轮业务知识和指纹不变，未修改目录内容；下一次知识版本更新时一并修正该元数据。

## 本轮验证结果

新建10项测试全部通过；覆盖真实SQLite与LangGraph，模型为模拟。生产源码、维护/评估脚本、业务目录和业务文档哈希均未变化。文档链接检查通过。本轮未调用真实模型。
