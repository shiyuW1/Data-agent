# 配置与使用

从项目根目录运行所有命令，使用已有独立环境。

## 配置

- config/settings.json：text2sql和workflow两部分，由stayinsight/settings.py读取。
- config/business_catalog.json：数据库位置、指标公式、日期和维度。
- .env：DEEPSEEK_API_KEY、DEEPSEEK_MODEL，可选DEEPSEEK_BASE_URL。
- MILVUS_URI、MILVUS_TOKEN和BGE_M3_MODEL_PATH是可选环境设置；URI及模型路径按现有实现覆盖文件默认值。
- prompts/investigation：角色提示词，目录名保留，不能随意删除。

依赖安装与服务检查：

```powershell
& '.\.conda\python.exe' -m pip install -r requirements-text2sql.txt
& '.\.conda\python.exe' -m scripts.build_text2sql_kb --check
& '.\.conda\python.exe' -m scripts.build_text2sql_kb
```

构建索引需要Milvus可用与BGE模型可加载；不是每次启动都要重新构建。业务知识或相关模型参数变更可能改变知识指纹。

## 查询与追问

```powershell
& '.\.conda\python.exe' main.py --query-only --question '查询2026年9月各城市净GMV排名前三的酒店'
& '.\.conda\python.exe' main.py --session lodging --question '比较渠道A两个明确周期的房态lose率'
& '.\.conda\python.exe' main.py --session lodging --question '只看二手代理商'
& '.\.conda\python.exe' main.py --session lodging --resume --question '补充缺失的日期条件'
```

只有任务等待澄清时才带回答使用--resume。会话追问须保持session和owner一致。--no-memory关闭经验使用，--single-agent为实验对照模式。

## 维护与评估

```powershell
& '.\.conda\python.exe' -m scripts.inspect_business_data --query Q01
& '.\.conda\python.exe' -m scripts.manage_experiences --help
& '.\.conda\python.exe' -m evaluations.evaluate_investigation --help
```

evaluate_live_followups默认仅展示场景计划，支持--help和--dry-run；只有显式传入--live才会连接模型并执行真实评估。

## 产物

分析写入outputs/investigations，查询写入outputs/text2sql，评估写入outputs/evaluations。会话数据库、检查点与runs之间有引用，不应只删除runs。experience.sqlite保存经验候选与审核状态。
