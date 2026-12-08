"""云模型提供商目录：供 CLI 交互式选择与配置写入使用。

目录只描述可选提供商及其模型，不持有任何密钥；密钥由 CLI 在运行时采集，
经 ``genesisai.model.settings`` 持久化。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from genesisai.model.capabilities import catalog_models, image_capability


@dataclass(frozen=True)
class ModelOption:
    """单个可选模型。"""

    id: str
    label: str
    description: str = ""


@dataclass(frozen=True)
class ProviderOption:
    """单个云模型提供商。"""

    id: str
    label: str
    description: str
    api_key_env: str
    base_url: str
    default_model: str
    base_url_env: str = ""
    key_hint: str = ""
    docs_url: str = ""


PROVIDERS: tuple[ProviderOption, ...] = (
    ProviderOption(
        id="deepseek",
        label="DeepSeek",
        description="DeepSeek 官方 API（OpenAI 兼容）",
        api_key_env="DEEPSEEK_API_KEY",
        base_url="https://api.deepseek.com",
        default_model="deepseek-v4-flash",
        key_hint="sk-...",
        docs_url="https://platform.deepseek.com/api_keys",
    ),
    ProviderOption(
        id="qwen",
        label="阿里云 Qwen · 按量 API",
        description="阿里云 DashScope（OpenAI 兼容）",
        api_key_env="DASHSCOPE_API_KEY",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        default_model="qwen-plus",
        base_url_env="QWEN_BASE_URL",
        key_hint="sk-...",
        docs_url="https://bailian.console.aliyun.com/",
    ),
    ProviderOption(
        id="qwen_token_plan",
        label="阿里云 Token Plan",
        description="千问订阅套餐 · 专属密钥与接口（OpenAI 兼容）",
        api_key_env="QWEN_TOKEN_PLAN",
        base_url="https://token-plan.maas.qianwenaiapi.com/compatible-mode/v1",
        default_model="qwen3.8-flash",
        base_url_env="QWEN_TOKEN_PLAN_BASE_URL",
        key_hint="sk-sp-...",
        docs_url="https://platform.qianwenai.com/docs/token-plan/personal/token-plan-personal-quickstart",
    ),
)

_BY_ID = {provider.id: provider for provider in PROVIDERS}


def get_provider(provider_id: str) -> ProviderOption | None:
    """按 id 返回提供商，未知返回 None。"""
    return _BY_ID.get((provider_id or "").strip())


def provider_ids() -> list[str]:
    """返回全部提供商 id，保持目录顺序。"""
    return [provider.id for provider in PROVIDERS]


def effective_base_url(provider, base_url=None):
    """按与模型客户端一致的优先级解析实际接口地址。"""
    return base_url or os.environ.get(provider.base_url_env, '').strip() or provider.base_url


def _selection_issue(entry):
    modalities = entry.get('modalities', {})
    for direction, label in (('input', '输入'), ('output', '输出')):
        if modalities.get(direction) and 'text' not in modalities[direction]:
            return f'该模型不支持文字{label}，无法用于 Genesis 对话任务'
    if entry.get('tool_call') is False:
        return '该模型不支持工具调用，无法用于 Genesis 任务'
    return None


def model_selection_issue(provider, model, base_url=None):
    entry = catalog_models(provider.id, effective_base_url(provider, base_url), model=model).get(model)
    return _selection_issue(entry) if entry else None


def get_model_options(provider, base_url=None):
    models = catalog_models(provider.id, effective_base_url(provider, base_url))
    options = [ModelOption(identifier, entry['name'],
                           '已弃用' if entry.get('status') == 'deprecated' else '')
               for identifier, entry in models.items() if _selection_issue(entry) is None]
    return tuple(sorted(options, key=lambda item: (item.id != provider.default_model,
                                                   item.label.casefold(), item.id)))


def image_support_label(provider, model, base_url=None):
    capability = image_capability(provider.id, model, effective_base_url(provider, base_url))
    return '支持图片' if capability.supported is True else ('不支持图片' if capability.supported is False else '图片能力未确认')
