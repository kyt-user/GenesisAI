"""交互式模型提供商/模型选择与密钥写入。

对齐 cline 的 onboarding 交互逻辑：选择提供商 → 输入密钥 → 选择模型 →
持久化到用户配置目录。取消任一步骤返回 None，不写入任何文件。
"""

from __future__ import annotations

from genesisai.model.credentials import environment_key, resolve_api_key
from genesisai.app import select
from genesisai.model.providers.catalog import PROVIDERS, get_provider
from genesisai.model.settings import ProviderSettings, load_settings, save_settings


def mask(key: str) -> str:
    """掩码展示密钥。"""
    if not key:
        return "（未设置）"
    if len(key) <= 8:
        return "****"
    return f"{key[:4]}…{key[-4:]}"


def provider_choices() -> list[tuple[str, str]]:
    """提供商选择项：展示名 + 说明。"""
    return [(provider.label, provider.description) for provider in PROVIDERS]


def env_key(provider_id: str, environ=None) -> str:
    """从环境变量读取指定提供商的密钥。"""
    return environment_key(provider_id, environ)


def has_credentials(settings: ProviderSettings | None, environ=None) -> bool:
    """判断当前是否已有可用密钥（持久化或环境变量）。"""
    return bool(effective_key(settings, environ))


def effective_key(settings: ProviderSettings | None, environ=None) -> str:
    """返回生效密钥：优先环境变量，其次终端持久化配置。"""
    if settings is None:
        return ""
    return resolve_api_key(settings.provider, settings.api_key, environ=environ)


def _select_model(console, provider, *, current='', base_url=None, title):
    """选择目录中的模型 ID，或保留用户明确输入的自定义 ID。"""
    from genesisai.model.providers.catalog import (
        ModelOption, get_model_options, image_support_label, model_selection_issue,
    )

    def checked(identifier):
        issue = model_selection_issue(provider, identifier, base_url)
        if issue:
            console.print(issue, style='yellow', markup=False)
            return None
        return identifier

    models = list(get_model_options(provider, base_url))
    if current and all(model.id != current for model in models):
        models.append(ModelOption(current, current, '当前模型'))

    def choices(items):
        return [(model.label, ' · '.join(filter(None, (
            model.id, model.description, image_support_label(provider, model.id, base_url),
        )))) for model in items]

    options = choices(models)
    options.append(('自定义模型 ID…', '输入模型 ID 或名称，自动匹配目录'))
    preferred = current or provider.default_model
    index = next((i for i, model in enumerate(models) if model.id == preferred), 0)
    picked = select.select(console, title, options, index=index, searchable=True,
                           footer='输入名称搜索 · ↑/↓ 选择 · Enter 确认 · Esc 取消')
    if picked is None:
        return None
    if picked < len(models):
        return checked(models[picked].id)

    entered = select.prompt_text(console, '模型 ID 或名称', default=preferred, required=True)
    if entered is None:
        return None
    # 未匹配时先尝试刷新共享目录，再精确查找模型 ID 或名称。
    image_support_label(provider, entered, base_url)
    refreshed = get_model_options(provider, base_url)
    if any(model.id == entered for model in refreshed):
        return checked(entered)
    name = ' '.join(entered.split()).casefold()
    matches = [model for model in refreshed if ' '.join(model.label.split()).casefold() == name]
    if matches:
        picked = select.select(console, '确认匹配的模型', choices(matches))
        return checked(matches[picked].id) if picked is not None else None
    if checked(entered) is None:
        return None
    console.print('[dim]目录暂未识别该模型，图片能力待确认。[/dim]')
    return entered


def run_onboarding(console, *, directory=None, initial: ProviderSettings | None = None):
    """执行完整选择流程；成功返回并持久化，取消返回 None。"""
    initial = initial if initial is not None else load_settings(directory)

    default_provider = 0
    if initial:
        for position, provider in enumerate(PROVIDERS):
            if provider.id == initial.provider:
                default_provider = position
                break
    console.print("[dim]环境中的 API Key 优先；终端保存的密钥仅在环境未配置时使用。[/dim]")
    chosen = select.select(console, "选择模型提供商", provider_choices(), index=default_provider)
    if chosen is None:
        return None
    provider = PROVIDERS[chosen]

    existing = initial.api_key if (initial and initial.provider == provider.id) else ""
    existing = existing.strip()
    environment = env_key(provider.id)
    if environment:
        console.print(f"[dim]使用环境中的 {provider.api_key_env}：{mask(environment)}，无需输入密钥。[/dim]")
        # 不把环境密钥复制到用户配置，保留原有终端密钥作为回退。
        key = existing
    else:
        if existing:
            console.print(f"[dim]已检测到终端保存的 {provider.label} 密钥：{mask(existing)}，直接回车沿用。[/dim]")
        hint = f"获取密钥：{provider.docs_url}" if provider.docs_url else ""
        key = select.prompt_secret(console, f"{provider.label} API Key", hint=hint, required=not existing)
        if key is None:
            return None
        key = key or existing
        if not key:
            console.print("[red]未提供密钥，已取消。[/red]")
            return None

    model = _select_model(
        console, provider, current=initial.model if initial and initial.provider == provider.id else '',
        base_url=provider.base_url, title=f'选择 {provider.label} 模型',
    )
    if model is None:
        return None

    generation = dict(initial.generation) if initial else {}
    settings = ProviderSettings(
        provider=provider.id,
        model=model,
        api_key=key,
        base_url=provider.base_url,
        generation=generation,
        context=dict(initial.context) if initial and initial.provider == provider.id and initial.model == model else {},
        retry=dict(initial.retry) if initial and initial.provider == provider.id else {},
        request_timeouts=dict(initial.request_timeouts) if initial and initial.provider == provider.id else {},
    )
    path = save_settings(settings, directory)
    console.print(f"[green]✓ 已保存[/green] [dim]{path}[/dim]")
    return settings


def select_model_only(console, settings: ProviderSettings, *, directory=None):
    """仅切换模型（保留提供商与密钥），用于会话内 ``/model``。"""
    provider = get_provider(settings.provider)
    if provider is None:
        return None
    model = _select_model(console, provider, current=settings.model, base_url=settings.base_url,
                          title=f'切换 {provider.label} 模型')
    if model is None:
        return None
    updated = ProviderSettings(
        provider=settings.provider,
        model=model,
        api_key=settings.api_key,
        base_url=settings.base_url,
        generation=dict(settings.generation),
        context=dict(settings.context) if settings.model == model else {},
        retry=dict(settings.retry),
        request_timeouts=dict(settings.request_timeouts),
    )
    save_settings(updated, directory)
    return updated
