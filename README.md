# StayInsight

**面向住宿分销业务的对话式数据查询与分析 Agent。**

StayInsight 将自然语言问题转化为可追溯的数据分析任务：检索业务口径与数据库知识，生成并执行 SQL，根据查询结果进行周期比较、贡献分解和下钻，最终交付带证据引用的报告与交互式图表。

项目以住宿分销中的订单、渠道、代理商、酒店和房态采样为业务背景，采用 **LangGraph + DeepSeek + SQLite + Milvus + BGE-M3**，提供 **React + TypeScript + FastAPI** Web 界面及 CLI 入口。默认由分析 Agent 与执行 Agent 分工协作，程序负责流程编排、工具校验、证据管理及运行预算。

> 本仓库使用脚本生成的合成业务数据，不包含真实企业数据。当前版本面向本地运行、项目展示与开发验收，尚不具备生产环境的完整部署和安全能力。

## 目录

- [业务场景与能力](#业务场景与能力)
- [架构与执行流程](#架构与执行流程)
- [业务数据与指标口径](#业务数据与指标口径)
- [快速开始](#快速开始)
- [Web 界面](#web-界面)
- [使用方式](#使用方式)
- [配置说明](#配置说明)
- [报告、证据与日志](#报告证据与日志)
- [会话与经验复用](#会话与经验复用)
- [测试与效果评估](#测试与效果评估)
- [项目结构](#项目结构)
- [已知边界](#已知边界)
- [常见问题](#常见问题)

## 业务场景与能力

住宿分销分析通常需要反复切换指标、日期和维度，并确认每一次查询使用相同的业务口径。StayInsight 将这些步骤放在一个可追踪的任务中。

| 场景 | 示例问题 | 处理方式 |
|---|---|---|
| 经营查询 | 2026 年 9 月各渠道的净 GMV 是多少？ | 检索指标口径，生成 SQL，返回数据与来源 |
| 分组排名 | 2026 年 9 月每个城市净 GMV 最高的酒店是哪家？ | 生成分组、窗口函数等 SQLite 查询 |
| 周期比较 | 比较 10 月 1～7 日与 8～14 日各渠道净 GMV，定位主要下降渠道 | 取数后调用确定性计算工具，比较变化与贡献 |
| 比率分解 | 渠道 A 的房态 lose 率变化主要来自哪些代理商？ | 取分子、分母，分解组内变化与结构变化 |
| 会话追问 | 只看渠道 A，日期改成 10 月 1～7 日 | 继承仍适用的条件，更新查询范围 |
| 图表交付 | 按净 GMV 降序绘制柱状图，使用中文渠道名并标注数值 | 按结构化图表约定生成 Plotly HTML |
| 信息不足 | 计算各渠道净利润 | 缺少成本等必要数据时说明无法计算 |

核心工程能力：

- **RAG 增强 Text-to-SQL**：检索表结构、指标说明和问答 SQL 示例，为模型提供查询依据。
- **分析与执行分工**：分析 Agent 决定需要什么证据；执行 Agent 选择查询、计算或绘图工具。
- **三层检查**：工具调用做程序校验，子任务结束做方法审查，最终报告前做结论审查。
- **证据追溯**：保留查询结果、计算依赖、图表产物、审查状态和执行轨迹。
- **可恢复运行**：使用 LangGraph 检查点、行动账本和工具回执，支持澄清续接及受约束的恢复。
- **上下文管理**：区分同会话追问与跨会话经验；经验需要人工审核后才能参与复用。
- **Web 交互**：在浏览器管理会话、提交问题和澄清回答，通过 SSE 查看任务阶段，并浏览报告、证据表格和交互图表。

## 架构与执行流程

```mermaid
flowchart TD
    U[用户问题 / 追问] --> C[对话解析与任务范围确认]
    C --> A[分析 Agent：计划、假设、证据需求]
    A -->|委派子任务| E[执行 Agent：选择工具及参数]
    E --> T[工具执行与程序校验]
    T --> Q[查询服务：RAG + Text-to-SQL]
    T --> S[统计工具：周期比较 / 比率分解]
    T --> V[绘图工具：Plotly]
    T --> D[证据读取]
    Q --> K[(Milvus：业务知识向量)]
    Q --> DB[(SQLite：合成业务数据)]
    Q --> R[工具结果与证据登记]
    S --> R
    V --> R
    D --> R
    R --> E
    E -->|finish_subtask| M[子任务方法审查]
    M -->|接受，交付证据| A
    M -->|需要修正| E
    A -->|提出结束| F[最终结论审查]
    F -->|需要修正| A
    F -->|通过| O[Markdown / HTML 报告]
```

以上流程由 **LangGraph 状态图**驱动。Agent 不自行互相调用，下一步路由由运行时根据类型化协议、审查结果及预算决定。图中展示正常执行与修正循环，澄清、预算耗尽和异常等分支由运行时另行处理。

### 角色职责

| 组件 | 职责 |
|---|---|
| 对话解析 | 将问题与历史上下文整理成任务，识别需要澄清的条件 |
| 分析 Agent | 根据任务和已接受证据规划子任务，判断是否继续调查或提交结论 |
| 执行 Agent | 在子任务范围内调用工具，读取结果，提交完成声明与证据 ID |
| 方法审查 | 检查子任务使用的方法、口径和证据是否符合目标 |
| 最终结论审查 | 检查报告结论是否得到证据支持、是否存在越界推断 |
| 程序编排 | 执行校验、路由、预算控制、持久化、恢复及报告生成 |

默认双 Agent 模式中，分析者通过委派交付取数、计算与绘图需求，执行者使用工具完成任务。`--single-agent` 是对照实验模式。

### 查询、计算与审查

查询服务负责将问题转成 SQL，并通过只读执行器访问 SQLite。统计工具负责周期变化、贡献和比率分解，避免仅依赖模型口算。

Milvus 存储的是**查询所需的知识向量**，包括表结构、业务口径和 SQL 示例；订单及房态明细保存在 SQLite 中。BGE-M3 在本地生成向量，DeepSeek 负责语言理解、SQL 生成及 Agent 决策。

每次工具调用均经过程序检查。中间方法审查以**子任务**为单位，部分纯读取或绘图子任务在满足程序条件时可以免于模型审查；最终结论仍需单独审查。审查能发现部分错误，但不构成正确性的绝对保证。

## 业务数据与指标口径

| 类别 | 内容 |
|---|---|
| 维度表 | 日期、代理商、渠道、酒店、供给路径 |
| 事实表 | 订单 `fact_order`、每日房态采样 `fact_availability_daily` |
| 查询视图 | 订单明细 `v_order_detail`、房态明细 `v_availability_detail` |
| 常用维度 | 渠道、代理商、一手/二手、直连/预付、城市、酒店、酒店档次 |
| 指标 | 订单数、完成订单数、下单 GMV、净 GMV、取消率、间夜数、房态 lose 率等 |

当前合成数据的下单日/房态统计日范围为 **2026-08-01 至 2026-10-29**。具体日期含义、可用字段与公式以 [业务指标目录](config/business_catalog.json) 和 [数据模型说明](docs/architecture/business_data_model.md) 为准。

关键口径：

- 金额原始字段以分保存；查询展示为元时需要除以 `100.0`。
- 净 GMV 是扣除退款后的交易金额，**不等于收入或利润**。
- 房态 lose 率按 `SUM(lose_count) / SUM(sample_count)` 计算，不能直接平均各分组比率。
- 比率从 10% 变为 12%，变化为 **+2 个百分点**，相对增幅为 **20%**。
- 比率分解展示数值变化由哪些分组、组内变化和结构变化贡献，不证明合同、接口或运营动作造成了变化。

## 快速开始

以下命令在**项目根目录的 PowerShell**中执行。本地验证环境为 Windows + Python 3.11。其他系统需调整路径及命令语法，未在此声明已完成跨平台验证。

### 1. 创建环境并安装依赖

克隆或下载本仓库，进入项目根目录。已安装 Anaconda 或 Miniconda 时执行：

```powershell
conda create --prefix .\.conda python=3.11 -y
& '.\.conda\python.exe' -m pip install -r requirements-text2sql.txt
```

已有环境可以跳过创建步骤。在 IDE 中也应选择项目的 `.conda/python.exe`，避免安装和运行使用不同解释器。

| 技术 | 用途 |
|---|---|
| LangGraph / SQLite checkpointer | 状态图、检查点与恢复 |
| Pydantic | Agent 通信及工具参数的类型约束 |
| OpenAI Python SDK | 调用兼容接口的 DeepSeek 服务 |
| PyMilvus | Milvus 知识检索 |
| Sentence Transformers / BGE-M3 | 本地语义向量编码 |
| SQLite | 业务数据及运行状态存储 |
| Plotly | 交互式 HTML 图表 |

核心依赖见 [requirements-text2sql.txt](requirements-text2sql.txt)，文件保留历史名称。Web 后端另需安装 [requirements-web.txt](requirements-web.txt)，前端依赖见 [web/package.json](web/package.json)。仅使用 CLI 时不需要安装前端依赖。

### 2. 生成合成业务库

```powershell
& '.\.conda\python.exe' -m scripts.generate_business_data
```

默认生成 `data/stayinsight_business_v1.sqlite`。脚本拒绝覆盖已经存在的数据库，避免不经意替换实验数据；已有数据库时跳过这一步。即使运行离线演示，也需要先准备业务库。

### 3. 先运行离线演示（可选）

```powershell
# 固定 Text-to-SQL 示例
& '.\.conda\python.exe' main.py --query-only --offline

# 固定双 Agent 分析与绘图示例
& '.\.conda\python.exe' main.py --offline --session offline-demo-01
```

离线模式使用真实 SQLite 和程序工作流，但以脚本化对象代替模型及向量检索；不需要 DeepSeek API 或运行中的 Milvus。它只验证固定链路，不支持任意自然语言问题，也不能证明真实模型效果。

### 4. 准备 Milvus 与模型配置

真实运行需要可访问的 Milvus 服务。可按 [Milvus 2.5 官方 Docker Compose 部署说明](https://milvus.io/docs/v2.5.x/install_standalone-docker-compose.md) 启动本地 standalone 实例，也可以连接已有服务。本仓库不内置 Milvus 部署文件。

默认连接地址为 `http://localhost:19530`。安装 Docker 本身不等于 Milvus 服务已经启动。

在项目根目录新建 `.env`，填写：

```dotenv
DEEPSEEK_API_KEY=replace_with_your_api_key
DEEPSEEK_MODEL=replace_with_your_available_model_id
DEEPSEEK_BASE_URL=https://api.deepseek.com

MILVUS_URI=http://localhost:19530
# 服务启用认证时再填写
# MILVUS_TOKEN=replace_with_your_token

# 可选：使用已经完整下载的本地 BGE-M3 模型目录
# BGE_M3_MODEL_PATH=D:/models/bge-m3

# 可选：首次下载前指定 Hugging Face 缓存位置
# HF_HOME=D:/model_cache/huggingface
```

`DEEPSEEK_MODEL` 必须替换为当前账户可用、支持工具调用的模型 ID。不要将示例占位符当作实际值。`.env` 已被 Git 忽略，请勿提交真实密钥。

默认嵌入模型为 `BAAI/bge-m3`，使用 CPU。首次加载会下载模型，需预留数 GB 磁盘空间和下载时间；完整本地模型可通过 `BGE_M3_MODEL_PATH` 指定。修改缓存路径不会自动迁移旧缓存。

### 5. 检查配置并构建知识库

```powershell
& '.\.conda\python.exe' -m scripts.build_text2sql_kb --check
& '.\.conda\python.exe' -m scripts.build_text2sql_kb
```

请查看检查输出中的数据库、依赖、Milvus TCP 连通性及模型配置字段。`--check` 是基础诊断：端口可达不代表认证和检索成功，目录存在不代表模型权重完整。

构建过程将表结构、业务说明与 SQL 示例编码后写入 Milvus，并输出 collection、文档数、向量维度与版本指纹。不需要每次启动都重建；修改知识内容或相关嵌入配置后应重新构建。

仅导出知识文档、不构建向量索引：

```powershell
& '.\.conda\python.exe' -m scripts.build_text2sql_kb --export-only
```

### 6. 发起真实分析

```powershell
& '.\.conda\python.exe' main.py --session demo-01 --no-memory --question '查询2026年9月各渠道净GMV，按净GMV降序排列，并绘制柱状图。'
```

终端打印任务状态、报告路径和调用统计。根据报告路径打开 `report.md` 或同目录中的 `report.html`。真实运行会调用模型 API 并产生费用。

## Web 界面

Web 层复用已有分析工作流，不另建一套 Text-to-SQL 或统计逻辑。先完成上面的 Python 环境与业务库准备；真实模型模式还需要配置 `.env`、启动 Milvus 并构建知识索引。

### 安装与构建

前端需要 Node.js 和 npm。版本需满足仓库锁定的 Vite 5 依赖要求；可先用 `node --version`、`npm --version` 确认命令可用。

在项目根目录执行：

```powershell
# Web 后端依赖（在核心依赖之外安装）
& '.\.conda\python.exe' -m pip install -r requirements-web.txt

# 按锁文件安装前端依赖并构建
npm --prefix web ci
npm --prefix web run build
```

构建包含 TypeScript 检查，输出到 `web/dist/`。FastAPI 会自动托管该目录，浏览器与 API 使用同一地址。

### 启动离线演示

```powershell
& '.\.conda\python.exe' -m stayinsight.web --offline
```

浏览器打开 [http://127.0.0.1:8000](http://127.0.0.1:8000)，新建会话后使用页面提供的演示问题，例如“比较演示周期各渠道净GMV并生成图表”。离线模式使用固定模型脚本，只用于展示流程，不代表可以回答任意问题，也不调用付费模型。

### 启动真实模型模式

先停止已有离线服务，再执行：

```powershell
& '.\.conda\python.exe' -m stayinsight.web
```

默认监听 `127.0.0.1:8000`。可通过 `--port 8001` 修改端口。启动时检查 DeepSeek 必填配置，Milvus 连接及嵌入模型加载在真实任务执行时初始化，因此首个任务可能更慢。真实任务会产生 API 费用。

### 在浏览器中使用

1. 新建会话并输入业务问题，系统创建后台任务。
2. 查看排队、运行状态和分析者决策、工具调用、证据登记等阶段事件；这不是模型逐 token 输出。
3. 若需要澄清，直接在当前会话补充条件；若想换一个无关问题，建议新建会话。
4. 任务完成后查看结论、报告、SQL 与证据数据，以及图表；可下载报告和结果等产物。
5. 同一会话追问会复用适用的上下文。排队或运行期间不能向同一会话重复提交。

浏览器断开不会主动取消后台任务，只要服务进程仍运行，任务可以继续。SSE 重连只读取事件，不重新发起分析。服务重启后，遗留活跃任务标记为中断，不自动重跑付费请求；可尝试“恢复中断任务”，但是否能恢复取决于是否存在可用检查点及行动状态。

### 前端开发模式

保持后端在 `127.0.0.1:8000` 运行，另开终端执行：

```powershell
npm --prefix web run dev
```

通常访问 `http://localhost:5173`，实际端口以 Vite 输出为准。`/api` 请求代理到后端 8000 端口；修改后端端口时需同步调整 [web/vite.config.ts](web/vite.config.ts)。开发模式不要求先生成 `web/dist/`。

### Web 执行方式与边界

```text
React 页面 → HTTP 提交 → WebStore 保存任务 → 单 worker 队列
                                                ↓
                                        原有 LangGraph 工作流
                                                ↓
React 页面 ← SSE 阶段事件 / 结果 API ← 状态、证据和报告
```

当前是单进程、单 worker 串行执行的本地服务。Web 会话、消息和任务关系保存在 `outputs/web/web.sqlite`，核心检查点与证据仍保存在 `outputs/investigations/`。请勿直接增加多个 Uvicorn worker：内存队列和进程内锁尚不支持分布式任务调度。

产物 API 检查运行与会话的关联及路径范围，但目前没有真实身份认证，`owner=web` 只是本地命名空间。默认仅监听本机；开放公网前还需补齐身份认证、授权、持久化任务调度、限流与用户级成本控制。

## 使用方式

以下为 CLI 使用方式；浏览器中的交互见上面的 Web 界面说明。

### 单次查询

```powershell
& '.\.conda\python.exe' main.py --query-only --question '查询2026年9月各城市净GMV排名前三的酒店，同时展示净GMV和城市内排名。'
```

`--query-only` 直接调用查询能力，不进入双 Agent 调查循环，也不提供分析模式的会话追问。

### 多步骤分析

```powershell
& '.\.conda\python.exe' main.py --session analysis-01 --no-memory --question '比较2026年10月1日至7日与10月8日至14日各渠道的净GMV，找出对整体下降贡献最大的渠道，并给出证据。'
```

或者不传 `--question`，在终端提示后输入问题：

```powershell
& '.\.conda\python.exe' main.py --session analysis-02
```

### 同会话追问

当前 CLI **每次执行接收一个问题**，不是持续输入的聊天窗口。保持 `--session` 与 `--owner` 一致即可衔接后续问题：

```powershell
& '.\.conda\python.exe' main.py --session followup-01 --no-memory --question '查询2026年9月各渠道净GMV。'
& '.\.conda\python.exe' main.py --session followup-01 --no-memory --question '只看渠道A，其他条件不变。'
& '.\.conda\python.exe' main.py --session followup-01 --no-memory --question '日期改为2026年10月1日至7日，其他条件不变。'
```

若任务状态为 `awaiting_user`，按终端提示使用 `--resume` 补充条件：

```powershell
& '.\.conda\python.exe' main.py --session followup-01 --no-memory --resume --question '按下单日期统计。'
```

普通已完成任务的追问不加 `--resume`。测试新问题时建议使用新的 session 名称，避免继承旧条件。

### 可核对的结果示例

使用当前默认合成库，按 2026 年 9 月下单日统计各渠道净 GMV，可得到以下参考结果：

| 渠道 | 净 GMV（元） |
|---|---:|
| 渠道 D（CH04） | 2,669,318.64 |
| 渠道 C（CH03） | 2,647,639.84 |
| 渠道 A（CH01） | 2,623,464.30 |
| 渠道 B（CH02） | 2,512,512.38 |

这组数值用于理解展示形式和核对当前数据，不能作为任意数据版本的固定答案。更换生成参数或数据后，应从数据库重新生成参考答案。

## 配置说明

| 文件 | 内容 |
|---|---|
| `.env` | API 凭据、模型 ID、服务地址、本地模型路径 |
| [config/settings.json](config/settings.json) | 检索参数、SQL 执行限制、工作流预算与上下文大小 |
| [config/business_catalog.json](config/business_catalog.json) | 数据库路径、指标公式、维度与日期范围 |

当前主要默认值：

| 参数 | 默认值 | 含义 |
|---|---:|---|
| `text2sql.top_k_per_type` | 3 | 每种知识类型的检索数量 |
| `text2sql.max_attempts` | 5 | 查询服务的最大尝试次数 |
| `text2sql.max_result_rows` | 100 | 单次查询模式的结果行上限 |
| `text2sql.sql_timeout_seconds` | 5 | SQL 执行时间限制 |
| `workflow.max_model_calls` | 20 | 工作流模型调用预算 |
| `workflow.max_tool_calls` | 15 | 工作流工具调用预算 |
| `workflow.max_action_repairs` | 5 | 行动修复预算 |
| `workflow.max_analysis_rows` | 1000 | 分析模式查询结果行上限 |
| `workflow.max_context_chars` | 24000 | 上下文字符预算 |
| `workflow.max_elapsed_seconds` | 300 | 工作流耗时预算 |

行数上限与报告展示行数不是同一个概念。扩大预算只能允许更长的运行，不代表模型决策或结论质量提高。

## 报告、证据与日志

```text
outputs/
├── text2sql/                    # 单次查询的 SQL、结果与报告
├── web/web.sqlite              # Web 会话、消息和任务关联
├── investigations/
│   ├── sessions.sqlite          # 会话、事件、行动及回执
│   ├── checkpoints.sqlite       # LangGraph 检查点
│   ├── experience.sqlite        # 启用经验功能后使用
│   ├── diagnostics.jsonl        # 结构化诊断日志
│   └── runs/<run_id>/
│       ├── request.json         # 任务输入
│       ├── budget.json          # 预算与调用记录
│       ├── actions/             # 工具行动记录
│       ├── evidence/            # 查询、计算及产物证据
│       ├── charts/              # 图表 HTML
│       ├── trace.json           # 工作流轨迹
│       ├── result.json          # 结构化最终结果
│       ├── report.md            # Markdown 报告
│       └── report.html          # 浏览器报告
└── evaluations/                 # 评估参考、各试次结果及汇总
```

具体文件随任务状态和工具使用情况生成。报告可能只预览部分数据；检查完整结果应查看其引用的证据文件。图表 HTML 可在浏览器打开，程序会检查产物存在及配置符合交付约定，视觉效果仍需人工确认。

查看最近的诊断日志：

```powershell
Get-Content '.\outputs\investigations\diagnostics.jsonl' -Tail 50
```

排查顺序建议为：任务状态 → `trace.json` → 对应证据与行动记录 → 诊断日志。不要只凭最终报告判断中间取数是否正确。

会话库、检查点与运行目录存在引用关系，不能把删除某个 `runs` 文件夹等同于完整清理会话。`outputs/` 是本地产物，已在 `.gitignore` 中排除。

## 会话与经验复用

- **会话上下文**：用于同一会话继承日期、渠道、问题和已接受的证据。对话解析仍需判断哪些条件应当保留。
- **跨会话经验**：保存可复用的方法经验。任务结束后产生的候选经验不会自动用于检索，需要人工审核并建立索引。

经验管理示例：

```powershell
# 查看候选与已审核经验
& '.\.conda\python.exe' -m scripts.manage_experiences list

# 替换为实际经验 ID；审核前先核对内容和来源
& '.\.conda\python.exe' -m scripts.manage_experiences approve --id '实际经验ID' --note '已核对方法和适用条件'
& '.\.conda\python.exe' -m scripts.manage_experiences index

# 撤回不再适用的经验
& '.\.conda\python.exe' -m scripts.manage_experiences retire --id '实际经验ID' --note '口径已变化，不再复用'
```

`--no-memory` 关闭跨会话经验使用，不关闭同会话追问。进行独立验收时建议禁用经验，避免历史运行影响结果。`--owner` 仅用于本地命名空间区分，不是用户认证或生产级权限系统。

## 测试与效果评估

### 离线工程回归

```powershell
& '.\.conda\python.exe' -B -m unittest discover -s tests -v
```

回归覆盖协议、工具校验、上下文、审查、证据读取、图表交付、预算、恢复与经验撤回等路径。核心版本开发记录中的完整离线回归为 **148 项通过**；该历史数字不包含后续新增 Web 测试，不是自然语言任务准确率。当前测试数量与结果以实际执行输出为准。

Web 离线接口测试与前端构建检查：

```powershell
# TestClient 所需依赖；仅运行 Web 服务时不需要此测试依赖
& '.\.conda\python.exe' -m pip install httpx
& '.\.conda\python.exe' -B -m unittest discover -s tests -p 'test_web_api.py' -v
npm --prefix web run build
```

接口测试使用固定模型脚本，不证明真实模型效果，也不能代替浏览器视觉验收。

### 固定业务评估

评估集包含 **18 个场景**：8 个独立查询、5 个追问、2 个澄清、2 个分析和 1 个信息不足场景。参考答案由独立 SQL 和公式计算，不交给 Agent，也不写入知识库。

```powershell
# 查看计划，不调用真实模型
& '.\.conda\python.exe' -B -m evaluations.evaluate_business

# 从当前业务库生成参考答案
& '.\.conda\python.exe' -B -m evaluations.evaluate_business --prepare

# 真实模型验证：需要服务可用，会产生 API 费用
& '.\.conda\python.exe' -B -m evaluations.evaluate_business --live --case Q01 A02 --strategies dual --repeats 1
```

支持 `text2sql`、`single`、`dual` 对照策略；纯 Text-to-SQL 仅适用于独立查询类任务。追问场景会自动纳入必要的前置问题。

自动检查包括行集、数值、证据及完成状态，人工复核负责检查完整回答、因果措辞、拒答理由和图表效果。具体操作见 [固定业务验收指南](docs/guides/business_evaluation.md)。

当前版本已完成人工交互的七类场景验收，过程中包含修复与重测；**不代表七类问题首次运行全部通过，也不代表通用准确率达到 100%**。目前没有完整的冻结版本多轮盲测结论，也未证明双 Agent 一定优于单 Agent。开发过程与已知失败见 [开发记录](docs/development/status.md)。

## 项目结构

```text
StayInsight/
├── main.py                      # 统一命令入口
├── requirements-text2sql.txt     # 项目依赖
├── requirements-web.txt         # FastAPI / Uvicorn 依赖
├── web/                         # React / TypeScript / Vite 前端
│   ├── src/                     # 会话、任务状态、报告与证据界面
│   ├── package.json             # 前端依赖及构建命令
│   ├── package-lock.json        # 前端依赖锁文件
│   └── vite.config.ts           # 开发服务器与 API 代理
├── config/                      # 运行参数与业务指标目录
├── sql/                         # 表结构和业务查询示例
├── data/                        # 生成的业务库与导出的知识文档
├── scripts/                     # 数据生成、知识构建、经验管理
├── prompts/investigation/       # 对话解析、分析、执行、审查提示词
├── stayinsight/
│   ├── cli.py                   # 分析/查询模式路由
│   ├── settings.py              # 统一配置读取
│   ├── diagnostics.py           # 结构化诊断日志
│   ├── commands/                # 参数解析与依赖初始化
│   ├── web/                     # Web 后端接入层
│   │   ├── __main__.py          # Web 启动入口
│   │   ├── app.py              # HTTP、SSE 与产物读取接口
│   │   ├── service.py          # 后台队列与核心工作流调用
│   │   └── store.py            # Web 会话、消息与任务持久化
│   ├── text2sql/                # 可复用的查询能力
│   │   ├── corpus.py            # 知识文档构建
│   │   ├── knowledge_base.py    # BGE-M3 编码与 Milvus 检索
│   │   ├── sql_generator.py     # 模型 SQL 生成
│   │   ├── response_validation.py # 查询响应协议校验
│   │   ├── sqlite_executor.py   # 受限只读执行
│   │   ├── query_service.py     # 检索、生成、执行与修复
│   │   └── query_runner.py      # 单次查询展示与落盘
│   └── workflow/
│       ├── runtime.py           # LangGraph 编排与任务生命周期
│       ├── contracts.py         # Agent、工具及交付协议
│       ├── budget.py            # 运行预算
│       ├── validation.py        # 数据和审查相关校验
│       ├── reporting.py         # 报告生成
│       ├── agents/              # 分析者、执行者与模型客户端
│       ├── context/             # 对话解析、实体与上下文组装
│       ├── persistence/         # 会话、证据、记忆存储
│       └── tools/               # 查询注册、质量检查、统计与绘图
├── tests/                       # 离线回归测试
├── evaluations/                 # 固定场景及真实模型评估
├── docs/                        # 架构、使用、数据模型与开发记录
└── outputs/                     # 本地运行与评估产物，不提交
```

阅读建议：先看 [架构说明](docs/architecture/overview.md)，再按 `main.py → commands/investigate.py → workflow/runtime.py` 理解主流程；取数链路从 `text2sql/query_service.py` 开始；角色交互结合 [提示词目录](prompts/investigation) 与 `contracts.py` 阅读。

## 已知边界

- **数据范围有限**：当前只有合成的住宿分销数据，不具备真实成本、利润或外部运营事件等全部分析依据。
- **模型仍可能出错**：协议字段、任务理解、SQL 口径、自然语言结论可能出现错误；审查与修复也会消耗预算。
- **预算不是硬实时隔离**：耗时控制及恢复机制存在本地运行约束，不承诺跨数据库、文件和外部 API 的分布式 exactly-once。
- **统计分解不等于因果归因**：不能从代理商贡献直接推出接口故障、合同变更等原因；没有显著性检验时也不能声称统计显著。
- **数据校验有适用前提**：房态覆盖规则面向当前合成数据；合计行检测采用启发式，真实分组巧合满足条件时可能误拦。
- **产物检查不等于视觉验收**：图表存在、参数匹配后仍可能需要改进布局与可读性。
- **本地应用，不是企业平台**：已有 Web 聊天界面，但尚无生产级身份认证、多租户隔离、分布式队列和完整公网部署方案。SQLite 执行限制不等同于通用代码沙箱。

## 常见问题

**打开 Web 地址只看到“前端尚未构建”？**

在项目根目录执行 `npm --prefix web ci` 和 `npm --prefix web run build`，再重启后端。前端开发模式则访问 Vite 输出的地址。

**前端提示 API 请求失败？**

确认后端正在运行。开发模式默认代理到 8000 端口，后端端口变化后应调整 Vite 配置；构建模式直接访问 FastAPI 地址，不需要另开 Vite 服务。

**Milvus 连接失败，提示 `localhost:19530` 不可用？**

确认 Milvus 服务已启动，端口映射与 `MILVUS_URI` 一致。如果使用容器，先查看容器状态及服务日志；重新构建知识库不能修复未启动的数据库服务。

**BGE-M3 下载很慢，或者提示找不到权重？**

首次下载可能耗时较长。检查网络及模型文件完整性，也可先完整下载模型，再设置 `BGE_M3_MODEL_PATH`。不要因为下载失败就把模型强行改为 TensorFlow 加载模式。

**模型为什么下载到系统盘？**

Hugging Face 默认使用用户缓存目录。可在首次加载前通过 `.env` 中的 `HF_HOME` 指定其他磁盘；已有缓存需要自行确认后迁移，单纯改变量不会移动旧文件。

**任务状态为 `partial`、`failed` 或修复预算耗尽？**

先查看该次任务的 `trace.json` 和诊断日志，区分协议错误、服务问题、数据不满足要求及工具调用循环。不要把已有部分结果当作完整成功报告，也不要只靠增加预算掩盖原因。

**可以删除历史输出后重新测试吗？**

新测试优先使用新 session，保留失败轨迹便于复盘。需要清理时应考虑会话、检查点和证据的引用关系，先备份，不只删除某一类文件。

## 更多文档与许可证

- [配置与使用](docs/guides/text2sql.md)
- [架构说明](docs/architecture/overview.md)
- [业务数据模型](docs/architecture/business_data_model.md)
- [固定业务评估](docs/guides/business_evaluation.md)
- [开发记录与问题修复](docs/development/status.md)

本仓库当前未附开源许可证。公开仓库不等同于授予任意使用、修改或再分发权限；如需按开源项目发布，需由作者选择并添加 `LICENSE`。
