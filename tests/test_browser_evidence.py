"""截图经过真实资产管线，尺寸、坐标和视觉能力不靠模拟路径证明。"""

import base64
from copy import deepcopy
from dataclasses import replace
import io
import json
from typing import Annotated

from PIL import Image
import pytest

from genesisai.core.browser.evidence import consume_observation
from genesisai.core.tools import JsonValue, Param, ToolContext, tool
from genesisai.shared.security import ToolError
from test_acceptance import env, call


def observation():
    data = io.BytesIO()
    Image.new('RGB', (80, 40), '#126548').save(data, format='PNG')
    return {'browser_id': 'fixture-browser', 'tab_id': 7, 'page_version': 'version-1',
            'url': 'https://fixture.invalid/search', 'title': '测试页面', 'observed_at': '2026-12-09T08:00:00Z',
            'viewport': {'width': 40, 'height': 20, 'device_pixel_ratio': 2}, 'scroll': {'x': 0, 'y': 200},
            'elements': [{'element_id': 'one', 'role': 'button', 'name': '搜索'}],
            'screenshot': {'mime_type': 'image/png', 'data': base64.b64encode(data.getvalue()).decode(),
                           'width': 80, 'height': 40, 'device_pixel_ratio': 2, 'clip': None, 'capture_beyond_viewport': False}}


@tool
def browser_evidence_fixture(ctx: ToolContext, *, payload: Annotated[dict[str, JsonValue], Param('观察夹具')]) -> dict[str, JsonValue]:
    """通过真实工具工作进程导入观察和图片。"""
    return consume_observation(ctx, payload)


def test_real_worker_delivers_actual_image_reference(env):
    store, runtime = env[2:]
    runtime.supports_images = True
    runtime.images.config = replace(runtime.images.config, image_max_side=40)
    runtime.register_tool(browser_evidence_fixture.descriptor(), browser_evidence_fixture.implementation())
    result = runtime.execute(call('browser_evidence_fixture', {'payload': observation()}))
    assert result['ok'], result
    value = result['data']
    assert value['visual_check'] == 'image_available_not_yet_verified'
    assert value['images'][0]['width'] == 40
    assert runtime.images.data_url(value['images'][0]).startswith('data:image/png;base64,')
    assert value['screenshot']['css_per_image_pixel'] == {'x': 1.0, 'y': 1.0}
    assert value['screenshot']['css_region'] == {'x': 0, 'y': 200, 'width': 40, 'height': 20}
    assert 'data' not in value['screenshot']
    assert store.record.sources[value['observation_ref']]['image_ref'] == value['images'][0]['image_ref']
    assert value['code_evidence']['page_loaded_revision'] == 'unverified'


def test_nonvisual_model_keeps_asset_but_does_not_claim_visual_validation(env):
    env[3].supports_images = False
    result = consume_observation(env[3].context, observation())
    assert result['images'] == []
    assert result['visual_check'] == 'unavailable_model_without_images'
    assert env[3].images.part(result['screenshot']['image_ref'])['width'] == 80


def test_real_worker_text_observation_accepts_explicit_empty_images(env):
    runtime = env[3]
    runtime.register_tool(browser_evidence_fixture.descriptor(), browser_evidence_fixture.implementation())
    payload = observation()
    del payload['screenshot']
    result = runtime.execute(call('browser_evidence_fixture', {'payload': payload}))
    assert result['ok'], result
    assert result['data']['images'] == []
    assert result['data']['visual_check'] == 'not_requested'


@pytest.mark.parametrize('field,value', [('width', 81), ('width', True), ('mime_type', 'image/jpeg'),
                                       ('data', 'not-base64'), ('device_pixel_ratio', 1), ('capture_beyond_viewport', True)])
def test_inconsistent_screenshot_metadata_is_rejected_before_asset_write(env, field, value):
    payload = observation()
    payload['screenshot'][field] = value
    before = deepcopy(env[2].record.sources)
    with pytest.raises(ToolError, match='截图'):
        consume_observation(env[3].context, payload)
    assert env[2].record.sources == before


def test_crop_coordinate_mapping_and_page_staleness(env):
    env[3].supports_images = True
    payload = observation()
    payload['viewport'].update(width=80, height=60)
    payload['screenshot']['clip'] = {'x': 5, 'y': 207, 'width': 40, 'height': 20, 'scale': 1}
    result = consume_observation(env[3].context, payload)
    assert result['screenshot']['css_region']['y'] == 207
    assert result['screenshot']['css_per_image_pixel'] == {'x': .5, 'y': .5}
    payload['stale'] = True
    with pytest.raises(ToolError, match='失效'):
        consume_observation(env[3].context, payload)


def test_crop_outside_current_viewport_is_rejected(env):
    payload = observation()
    payload['screenshot']['clip'] = {'x': 5, 'y': 207, 'width': 40, 'height': 20, 'scale': 1}
    with pytest.raises(ToolError, match='超出当前视口'):
        consume_observation(env[3].context, payload)


def test_image_size_budget_and_nonfinite_coordinates_are_enforced(env):
    payload = observation()
    env[3].images.config = replace(env[3].images.config, max_image_bytes=10)
    with pytest.raises(ToolError, match='预算'):
        consume_observation(env[3].context, payload)
    payload['viewport']['width'] = float('nan')
    with pytest.raises(ToolError, match='坐标'):
        consume_observation(env[3].context, payload)


def test_text_observation_contains_no_visual_claim(env):
    payload = observation()
    del payload['screenshot']
    result = consume_observation(env[3].context, payload)
    assert result['visual_check'] == 'not_requested' and result['images'] == []
    assert result['untrusted_content'] is True
    assert 'base64' not in json.dumps(result)
