"""内核工具的单一声明；业务服务只负责准备和执行。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Literal

from genesisai.core.tools import Access, Availability, Foreground, Job, JsonValue, Output, Param, ToolContext, tool
from genesisai.core.tools.declaration import execute_service, prepare_service


@dataclass(frozen=True)
class Crop:
    """结构化输入，字段由声明统一校验。"""
    x: Annotated[int, Param('参数 cropX', ge=0)]
    y: Annotated[int, Param('参数 cropY', ge=0)]
    width: Annotated[int, Param('参数 cropWidth', ge=1)]
    height: Annotated[int, Param('参数 cropHeight', ge=1)]


def prepare(ctx, args):
    """在本次工作进程内准备服务与冻结预览。"""
    from .implementation import Implementation
    return prepare_service(ctx, args, Implementation)


def observe(args, payload):
    """保留业务服务产生的资源和验证观察。"""
    from .implementation import Implementation
    callback = getattr(Implementation, 'observe', None)
    return callback(args, payload) if callback is not None else []


@tool(category='kernel', routes=('image',),
      access=Access('read', 'authorized', network_boundary='public', mutates_state=False),
      execution=Foreground(timeout_seconds=30), prepare=prepare, observe=observe,
      availability=Availability(platforms=('win32', 'linux', 'darwin'), dependencies=(), extra=None),
      output=Output(max_chars=12000), history_lookup=True,
      launches_service=False, awaits_input=False,
      completion_field=None, requires_acceptance=False)
def read_image(ctx: ToolContext, *,
    path: Annotated[str | None, Param('文件或目录路径', min_length=1, max_length=2000)] = None,
    image_ref: Annotated[str | None, Param('参数 image_ref', min_length=1, max_length=100)] = None,
    crop: Annotated[Crop | None, Param('参数 crop')] = None,
    max_side: Annotated[int | None, Param('视图长边像素，默认用模型配置；不放大原图，仍受字节与解码预算约束', ge=1)] = None
) -> dict[str, JsonValue]:
    '读取 PNG/JPEG/WebP 或历史 image_ref；crop 使用方向校正后的原图像素坐标 x/y/width/height，max_side 调整视图分辨率；支持分批查看，需要图片模型'
    return execute_service(ctx, {'path': path, 'image_ref': image_ref, 'crop': crop, 'max_side': max_side})


TOOL = read_image
