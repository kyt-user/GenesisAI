"""把同一页面观察保存为可追溯证据，并接入既有图片资产通道。"""

import base64
from copy import deepcopy
import hashlib
import io
import json
import math

from PIL import Image, UnidentifiedImageError

from genesisai.shared.security import ToolError


def _number(value, *, positive=False):
    return type(value) in (int, float) and math.isfinite(value) and (not positive or value > 0)


def consume_observation(ctx, payload):
    """消费已由桥接层绑定标签页和版本的观察；页面内容始终是非可信资料。"""
    if not isinstance(payload, dict):
        raise ToolError('browser_observation_invalid', '浏览器观察必须是对象。')
    result = deepcopy(payload)
    screenshot = result.pop('screenshot', None)
    required = ('browser_id', 'tab_id', 'page_version', 'url', 'title', 'observed_at', 'viewport', 'scroll', 'elements')
    if any(key not in result for key in required) or result.get('stale'):
        raise ToolError('browser_observation_invalid', '浏览器观察缺少版本、坐标或目标信息，或已经失效。')
    if (any(not isinstance(result[key], str) or not result[key] for key in ('browser_id', 'page_version', 'url'))
            or type(result['tab_id']) is not int or result['tab_id'] < 0
            or not isinstance(result['title'], str) or not isinstance(result['elements'], list)):
        raise ToolError('browser_observation_invalid', '浏览器观察标识或元素列表无效。')
    viewport, scroll = result['viewport'], result['scroll']
    if (not isinstance(viewport, dict) or not isinstance(scroll, dict)
            or any(not _number(viewport.get(key), positive=True) for key in ('width', 'height', 'device_pixel_ratio'))
            or any(not _number(scroll.get(key)) for key in ('x', 'y'))):
        raise ToolError('browser_observation_invalid', '浏览器视口或滚动坐标无效。')
    try:
        encoded = json.dumps(result, ensure_ascii=False, allow_nan=False).encode('utf-8')
    except (ValueError, TypeError, RecursionError) as exc:
        raise ToolError('browser_observation_invalid', '观察包含非 JSON 数据。') from exc
    if len(encoded) > 1024 * 1024:
        raise ToolError('browser_observation_invalid', '单次页面观察超过 1 MiB，请缩小观察范围。')

    image_part = None
    if screenshot is not None:
        image_part, metadata = _screenshot(ctx, screenshot, viewport, scroll)
        result['screenshot'] = metadata
    result['visual_check'] = 'not_requested' if screenshot is None else (
        'image_available_not_yet_verified' if ctx.runtime.supports_images else 'unavailable_model_without_images')
    result['images'] = [image_part] if image_part and ctx.runtime.supports_images else []
    result['untrusted_content'] = True
    # 这里只记录代码证据；当前磁盘文件或构建成功均不能证明网页加载了该修订。
    result['code_evidence'] = {
        'recorded_changed_files': dict(ctx.store.record.run_runtime.get('changed_files', {})),
        'loaded_host_changed_modules': ctx.runtime.changed_host_modules(),
        'page_loaded_revision': 'unverified',
    }
    metadata = {key: result[key] for key in required if key != 'elements'}
    ref = ctx.store.source(kind='browser_observation', title=result['title'],
                           browser={key: value for key, value in metadata.items() if key != 'title'},
                           observation_sha256=hashlib.sha256(encoded).hexdigest(),
                           image_ref=image_part['image_ref'] if image_part else None,
                           code_evidence=result['code_evidence'], untrusted_content=True)
    result['source_refs'] = [ref, *([image_part['image_ref']] if image_part else [])]
    result['observation_ref'] = ref
    return result


def _screenshot(ctx, screenshot, viewport, scroll):
    if not isinstance(screenshot, dict) or screenshot.get('mime_type') != 'image/png':
        raise ToolError('browser_image_invalid', '浏览器截图必须为 PNG。')
    data = screenshot.get('data')
    limit = ctx.runtime.images.config.max_image_bytes
    if not isinstance(data, str) or not data or len(data) > ((limit + 2) // 3) * 4:
        raise ToolError('browser_image_invalid', '浏览器截图为空或超过图片预算。')
    try:
        raw = base64.b64decode(data, validate=True)
        with Image.open(io.BytesIO(raw)) as image:
            width, height = image.size
            if (image.format != 'PNG' or type(screenshot.get('width')) is not int or type(screenshot.get('height')) is not int
                    or width != screenshot['width'] or height != screenshot['height']):
                raise ValueError('图片内容与声明尺寸不一致')
        if screenshot.get('capture_beyond_viewport') is not False:
            raise ValueError('首版只接受视口内截图')
        if screenshot.get('device_pixel_ratio') != viewport['device_pixel_ratio']:
            raise ValueError('截图与观察的设备像素比不一致')
        clip = screenshot.get('clip')
        if clip is None:
            region = {'x': scroll['x'], 'y': scroll['y'], 'width': viewport['width'], 'height': viewport['height']}
        else:
            if (not isinstance(clip, dict) or set(clip) != {'x', 'y', 'width', 'height', 'scale'}
                    or not _number(clip['scale']) or clip['scale'] != 1 or any(not _number(clip[key]) for key in ('x', 'y'))
                    or any(not _number(clip[key], positive=True) for key in ('width', 'height'))):
                raise ValueError('截图裁剪坐标无效')
            region = {key: clip[key] for key in ('x', 'y', 'width', 'height')}
            if (region['x'] < scroll['x'] or region['y'] < scroll['y']
                    or region['x'] + region['width'] > scroll['x'] + viewport['width']
                    or region['y'] + region['height'] > scroll['y'] + viewport['height']):
                raise ValueError('截图裁剪范围超出当前视口')
        part = ctx.runtime.images.from_mcp({'data': data, 'mimeType': 'image/png'})
    except (ValueError, OSError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
        raise ToolError('browser_image_invalid', '截图校验失败：' + str(exc)) from exc
    metadata = {'image_ref': part['image_ref'], 'mime_type': 'image/png',
                'original_width': width, 'original_height': height, 'width': part['width'], 'height': part['height'],
                'device_pixel_ratio': viewport['device_pixel_ratio'], 'css_region': region,
                'css_per_image_pixel': {'x': region['width'] / part['width'], 'y': region['height'] / part['height']},
                'capture_beyond_viewport': False}
    return part, metadata
