"""给定当前 run、可用工具、历史证据、指标目录，调用模型输出下一步结构化决策。"""
import json
from stayinsight.workflow.contracts import decision_adapter,delegating_decision_adapter,ChartSpec
from stayinsight.workflow.context.context_builder import build_context
from stayinsight.workflow.tools.registry import Registry


class AnalystAgent:
    def __init__(self, client, evidence, catalog, config, entities=None):
        self.client=client; self.evidence=evidence; self.catalog=catalog; self.config=config
        self.entities=entities or {}

    def decide(self, run, budget, tools):
        single_mode = run.get("strategy", "dual") == "single"

        adapter = (
            decision_adapter
            if single_mode
            else delegating_decision_adapter
        )

        # 单Agent需要具体工具参数；双Agent分析者只需要知道能力范围。
        capabilities = [
            "按业务口径查询数据",
            "比较可加总指标的两个周期",
            "对比率变化进行组内与结构贡献分解",
            "读取已有证据",
            "根据证据生成图表；展示要求用expected_output.chart声明，支持范围见chart_capability",
        ]

        # 绘图能力与执行者的render_chart参数同源（ChartArgs继承ChartSpec），不另维护自然语言描述。
        extra = (
            {"tools": tools}
            if single_mode
            else {"execution_capabilities": capabilities,
                  "chart_capability": ChartSpec.model_json_schema()}
        )
        # 维表名称/ID真值，供结论与委派表述使用；筛选归一化由程序完成。
        extra["entity_mappings"] = self.entities
        extra["tool_output_contracts"] = Registry.output_contracts

        available = (
                self.config.max_context_chars
                - len(json.dumps(extra, ensure_ascii=False))
        )

        payload = build_context(
            run,
            self.evidence,
            self.catalog,
            available,
        )
        payload.update(extra)

        value = self.client.invoke(
            "analyst",
            payload,
            adapter.json_schema(),
            budget,
        )

        return adapter.validate_json(
            json.dumps(value)
        ).model_dump(mode="json")
