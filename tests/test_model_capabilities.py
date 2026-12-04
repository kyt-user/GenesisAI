"""验证提供商目录、实际接口绑定，以及无需修改源码即可识别新模型。"""

import io
import json

import pytest
from rich.console import Console

from genesisai.model import capabilities
from genesisai.model.capabilities import image_capability
from genesisai.model.providers.catalog import get_model_options, get_provider, image_support_label
from genesisai.model.providers.qwen import QwenClient
from genesisai.model.settings import ProviderSettings


class Catalog:
    def __init__(self, initial, updated=None):
        self.initial, self.updated = initial, updated
        self.calls = []

    def data(self, *, refresh_on_miss=False):
        self.calls.append(refresh_on_miss)
        return self.updated if refresh_on_miss and self.updated is not None else self.initial


def service(api, models):
    return {'api': api, 'models': models}


def model(name, inputs=None):
    entry = {'name': name}
    if inputs is not None:
        entry['modalities'] = {'input': inputs}
    return entry


def use_catalog(monkeypatch, initial, updated=None):
    catalog = Catalog(initial, updated)
    monkeypatch.setattr(capabilities, 'get_catalog', lambda: catalog)
    return catalog


def test_missing_model_refreshes_and_matches_without_code_registration(monkeypatch):
    endpoint = 'https://dashscope.aliyuncs.com/compatible-mode/v1'
    catalog = use_catalog(monkeypatch,
        {'alibaba-cn': service(endpoint, {})},
        {'alibaba-cn': service(endpoint, {'new-vision-2040': model('New Vision', ['text', 'image'])})})
    result = image_capability('qwen', 'new-vision-2040', endpoint)
    assert result.supported is True
    assert result.source == 'models.dev'
    assert catalog.calls == [False, True]


@pytest.mark.parametrize('inputs,supported', [
    (['text', 'image'], True), (['text', 'image/png'], True),
    (['text', 'audio'], False), (['text'], False), ([], None), (None, None),
])
def test_input_modalities_keep_supported_unsupported_and_unknown_distinct(monkeypatch, inputs, supported):
    endpoint = 'https://new-service.example/v1'
    use_catalog(monkeypatch, {'new-service': service(endpoint, {'future-model': model('Future', inputs)})})
    result = image_capability('new-service', 'future-model', endpoint)
    assert result.supported is supported
    assert result.source == 'models.dev'


def test_regions_and_plans_use_their_actual_service_record(monkeypatch):
    domestic = 'https://dashscope.aliyuncs.com/compatible-mode/v1'
    international = 'https://dashscope-intl.aliyuncs.com/compatible-mode/v1'
    plan = 'https://token-plan.maas.qianwenaiapi.com/compatible-mode/v1'
    use_catalog(monkeypatch, {
        'alibaba-cn': service(domestic, {'same-name': model('Domestic', ['text'])}),
        'alibaba': service(international, {'same-name': model('International', ['text', 'image'])}),
        'alibaba-token-plan-cn': service(plan, {'same-name': model('Plan', ['text', 'image'])}),
    })
    assert image_capability('qwen', 'same-name', domestic).supported is False
    assert image_capability('qwen', 'same-name', international).supported is True
    assert image_capability('qwen_token_plan', 'same-name', plan).supported is True
    assert image_capability('qwen', 'same-name', plan).supported is None
    assert image_capability('qwen', 'same-name', 'https://dashscope-us.aliyuncs.com/compatible-mode/v1').supported is None


def test_model_specific_endpoint_is_used_instead_of_provider_default(monkeypatch):
    endpoint = 'https://dashscope.aliyuncs.com/compatible-mode/v1'
    special = 'https://dashscope.aliyuncs.com/another-api/v1'
    entry = model('Special Vision', ['text', 'image'])
    entry['provider'] = {'api': special}
    use_catalog(monkeypatch, {'alibaba-cn': service(endpoint, {'special': entry})})
    assert image_capability('qwen', 'special', endpoint).supported is None
    assert image_capability('qwen', 'special', special).supported is True


def test_picker_excludes_known_specialized_models_but_keeps_unknown_metadata(monkeypatch):
    from genesisai.model.providers.catalog import model_selection_issue
    endpoint = 'https://api.deepseek.com'
    use_catalog(monkeypatch, {'deepseek': service(endpoint, {
        'asr': model('Speech', ['audio']),
        'generator': {'name': 'Image Generator', 'modalities': {'input': ['text'], 'output': ['image']}},
        'no-tools': {'name': 'Text Only', 'tool_call': False},
        'unknown': model('Unknown'),
        'agent': {'name': 'Agent', 'modalities': {'input': ['text', 'image'], 'output': ['text']}, 'tool_call': True},
    })})
    provider = get_provider('deepseek')
    assert {item.id for item in get_model_options(provider)} == {'unknown', 'agent'}
    assert '工具调用' in model_selection_issue(provider, 'no-tools')
    assert '文字输入' in model_selection_issue(provider, 'asr')
    assert '文字输出' in model_selection_issue(provider, 'generator')
    assert model_selection_issue(provider, 'unknown') is None
    assert model_selection_issue(provider, 'not-listed') is None


@pytest.mark.parametrize('endpoint', [
    'https://api.deepseek.com/anthropic', 'https://api.deepseek.com:8443',
    'https://api.deepseek.com/v1?other=1', 'https://api.deepseek.com/#other',
    'https://user@api.deepseek.com', 'https://api.deepseek.com.evil.example',
    'http://api.deepseek.com', 'https://api.deepseek.com:bad',
])
def test_endpoint_differences_do_not_reuse_official_capabilities(monkeypatch, endpoint):
    use_catalog(monkeypatch, {'deepseek': service('https://api.deepseek.com', {
        'future': model('Future', ['text', 'image']),
    })})
    assert image_capability('deepseek', 'future', endpoint).supported is None


def test_display_and_canonical_names_do_not_silently_change_api_identity(monkeypatch):
    endpoint = 'https://api.deepseek.com'
    entry = model('Friendly Vision Name', ['text', 'image'])
    entry['canonical_model_id'] = 'lab/vision-2040'
    use_catalog(monkeypatch, {'deepseek': service(endpoint, {'actual-id': entry})})
    assert image_capability('deepseek', 'actual-id', endpoint).supported is True
    for identifier in ('Friendly Vision Name', 'lab/vision-2040', 'ACTUAL-ID', 'actual-id-new'):
        assert image_capability('deepseek', identifier, endpoint).supported is None


def test_model_menu_and_details_follow_effective_endpoint(monkeypatch):
    from genesisai.app.terminal_view import CliView
    endpoint = 'https://dashscope-intl.aliyuncs.com/compatible-mode/v1'
    monkeypatch.setenv('QWEN_BASE_URL', endpoint)
    use_catalog(monkeypatch, {'alibaba': service(endpoint, {
        'future': model('Future Vision', ['text', 'image']),
    })})
    provider = get_provider('qwen')
    assert [item.id for item in get_model_options(provider)] == ['future']
    assert image_support_label(provider, 'future') == '支持图片'
    output = io.StringIO()
    CliView(Console(file=output, width=120)).render_model_settings(ProviderSettings('qwen', 'future'))
    assert endpoint in output.getvalue()
    assert '支持图片输入' in output.getvalue()
    assert 'models.dev' in output.getvalue()


def test_new_catalog_model_sends_actual_pixels_and_original_model_id(tmp_path, monkeypatch):
    from genesisai.shared.messages import Message
    from test_image_assets import SPRITE, image_runtime
    from test_multimodal_messages import completion
    from model_transport import mock_model_http
    endpoint = 'https://dashscope.aliyuncs.com/compatible-mode/v1'
    use_catalog(monkeypatch, {'alibaba-cn': service(endpoint, {
        'unregistered-vision-2040': model('Future Vision', ['text', 'image']),
    })})
    _, runtime = image_runtime(tmp_path)
    part = runtime.images.read(path=SPRITE)['images'][0]
    client = QwenClient('unregistered-vision-2040', api_key='fixture', base_url=endpoint)
    client.image_resolver = runtime.images.data_url
    requests = []

    def handle(request):
        body = json.loads(request.content)
        requests.append(body)
        return completion(body)

    mock_model_http(monkeypatch, handle)
    messages = [Message('user', [part])]
    assert client.chat(messages).content == 'seen'
    assert list(client.stream_chat(messages))[-1].content == 'seen'
    assert all(item['model'] == 'unregistered-vision-2040' for item in requests)
    assert all(item['messages'][0]['content'][0]['image_url']['url'].startswith('data:image/png;base64,')
               for item in requests)
