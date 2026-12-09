"""内核工具的单一声明；业务服务只负责准备和执行。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Literal

from genesisai.core.tools import Access, Availability, Foreground, Job, JsonValue, Output, Param, ToolContext, tool
from genesisai.core.tools.declaration import execute_service, prepare_service





def prepare(ctx, args):
    """在本次工作进程内准备服务与冻结预览。"""
    from .implementation import Implementation
    return prepare_service(ctx, args, Implementation)


def observe(args, payload):
    """保留业务服务产生的资源和验证观察。"""
    from .implementation import Implementation
    callback = getattr(Implementation, 'observe', None)
    return callback(args, payload) if callback is not None else []


@tool(category='kernel', routes=('direct_answer', 'local_files', 'file_management', 'coding'),
      access=Access('read', 'authorized', network_boundary='public', mutates_state=False),
      execution=Job(timeout_seconds=30, execution_timeout_seconds=None), prepare=prepare, observe=observe,
      availability=Availability(platforms=('win32', 'linux', 'darwin'), dependencies=(), extra=None),
      output=Output(max_chars=12000), history_lookup=False,
      launches_service=False, awaits_input=False,
      completion_field=None, requires_acceptance=False)
def list_files(ctx: ToolContext, *,
    path: Annotated[str, Param('文件或目录路径', min_length=1, max_length=2000)],
    offset: Annotated[int, Param('起始偏移', ge=0)] = 0,
    limit: Annotated[int, Param('本页数量上限', ge=1, le=1000)] = 100,
    include: Annotated[list[Annotated[str, Param('参数 includeItem')]] | None, Param('显式包含默认排除的目录名称，例如 node_modules；仍不跟随链接')] = None
) -> dict[str, JsonValue]:
    '分页列出授权目录中的文件路径和大小，自动跳过版本控制与依赖目录'
    return execute_service(ctx, {'path': path, 'offset': offset, 'limit': limit, 'include': include})


TOOL = list_files
