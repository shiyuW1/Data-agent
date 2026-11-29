from pathlib import Path
from pydantic import Field
from stayinsight.workflow.contracts import Contract
import json
import os


def load_deepseek_settings() -> dict:
    """读取入口已加载的环境变量；错误仅列变量名，不输出凭据。"""
    values={name:os.getenv(name, '').strip()
            for name in ('DEEPSEEK_API_KEY','DEEPSEEK_MODEL')}
    missing=[name for name,value in values.items() if not value]
    if missing:
        raise ValueError('DeepSeek配置缺失或为空：'+', '.join(missing)+
                         '。请在项目.env或环境变量中设置，并确认入口已加载.env。')
    return {'api_key':values['DEEPSEEK_API_KEY'], 'model':values['DEEPSEEK_MODEL'],
            'base_url':os.getenv('DEEPSEEK_BASE_URL','').strip() or 'https://api.deepseek.com'}

class InvestigationConfig(Contract):
    schema_version: int = Field(default=1, ge=1, le=1)
    max_model_calls: int = Field(default=20, ge=1, le=100)
    max_tool_calls: int = Field(default=15, ge=1, le=100)
    max_action_repairs: int = Field(default=2, ge=0, le=5)
    max_elapsed_seconds: int = Field(default=300, ge=1, le=3600)
    max_analysis_rows: int = Field(default=1000, ge=1, le=10000)
    max_context_chars: int = Field(default=24000, ge=1000, le=100000)


class ApplicationSettings(Contract):
    text2sql: dict
    workflow: InvestigationConfig


def load_settings(root: Path) -> ApplicationSettings:
    path = Path(root) / "config" / "settings.json"

    return ApplicationSettings.model_validate_json(
        path.read_text(encoding="utf-8-sig")
    )


def load_query_settings(root: Path) -> dict:
    return load_settings(root).text2sql


def load_workflow_settings(root: Path) -> InvestigationConfig:
    return load_settings(root).workflow
