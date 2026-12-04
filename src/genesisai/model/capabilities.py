"""根据实际接口地址，从 models.dev 目录匹配模型能力。"""

from dataclasses import dataclass
from urllib.parse import urlsplit

from genesisai.model.model_catalog import get_catalog


# 这里只映射服务适配器与目录中的提供商，具体模型及其能力由目录数据维护。
PROVIDER_CATALOG_IDS = {
    'qwen': ('alibaba-cn', 'alibaba'),
    'qwen_token_plan': ('alibaba-token-plan-cn', 'alibaba-token-plan'),
}


@dataclass(frozen=True)
class ImageCapability:
    supported: bool | None = None
    reason: str = '目录暂未识别该模型或接口，图片能力尚未确认'
    source: str = ''


def _endpoint(value, provider):
    try:
        url = urlsplit(str(value))
        if (url.scheme != 'https' or not url.hostname or url.port not in (None, 443)
                or url.username or url.password or url.query or url.fragment):
            return None
        path = url.path.rstrip('/')
        # DeepSeek 官方接口支持这两种基础路径；其他提供商保留各自的版本路径。
        if provider == 'deepseek' and url.hostname == 'api.deepseek.com' and path == '/v1':
            path = ''
        return url.hostname, path
    except ValueError:
        return None


def _models_for_endpoint(data, provider, base_url):
    endpoint = _endpoint(base_url, provider)
    if endpoint is None:
        return {}
    models = {}
    for identifier in PROVIDER_CATALOG_IDS.get(provider, (provider,)):
        entry = data.get(identifier)
        if not entry:
            continue
        for model_id, model in entry['models'].items():
            api = model.get('provider', {}).get('api') or entry.get('api', '')
            if _endpoint(api, provider) == endpoint:
                models[model_id] = model
    return models


def catalog_models(provider, base_url, *, model=None):
    """返回当前服务的模型记录；未命中时尝试刷新，冷却期内不重复联网。"""
    if _endpoint(base_url, provider) is None:
        return {}
    catalog = get_catalog()
    models = _models_for_endpoint(catalog.data(), provider, base_url)
    if not models or (model is not None and model not in models):
        models = _models_for_endpoint(catalog.data(refresh_on_miss=True), provider, base_url)
    return models


def image_capability(provider, model, base_url):
    entry = catalog_models(provider, base_url, model=model).get(model)
    if entry is None:
        return ImageCapability()
    modalities = entry.get('modalities', {}).get('input')
    if not modalities:
        return ImageCapability(reason='目录已识别模型，但尚未提供输入类型，图片能力未确认', source='models.dev')
    supported = any(value == 'image' or value.startswith('image/') for value in modalities)
    reason = '支持图片输入' if supported else '目录标记该模型不支持图片输入'
    return ImageCapability(supported, reason, 'models.dev')
