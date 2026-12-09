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


@tool(category='kernel', routes=('base',),
      access=Access('core', 'none', network_boundary='public', mutates_state=False),
      execution=Foreground(timeout_seconds=30), prepare=prepare, observe=observe,
      availability=Availability(platforms=('win32', 'linux', 'darwin'), dependencies=(), extra=None),
      output=Output(max_chars=12000), history_lookup=False,
      launches_service=False, awaits_input=False,
      completion_field=None, requires_acceptance=False)
def discover_tools(ctx: ToolContext, *,
    query: Annotated[str | None, Param('查询文字', min_length=1, max_length=4000)] = None,
    limit: Annotated[int, Param('分页数量，默认 20；精确名称可直接加载完整定义', ge=1, le=100)] = 20,
    offset: Annotated[int, Param('起始偏移', ge=0)] = 0,
    provider: Annotated[str | None, Param('参数 provider', min_length=1)] = None,
    category: Annotated[str | None, Param('参数 category', min_length=1)] = None,
    source: Annotated[Literal['builtin', 'external'] | None, Param('来源路径')] = None,
    activate: Annotated[bool | None, Param('默认 true；false 仅查看候选，不加载完整定义。需要使用时按名称再次发现。')] = None
) -> dict[str, JsonValue]:
    '按工具名称、分类或能力关键词（如 xlsx、office、mcp、章节）查找工具，让匹配的定义在下一轮可用'
    return execute_service(ctx, {'query': query, 'limit': limit, 'offset': offset, 'provider': provider, 'category': category, 'source': source, 'activate': activate})


TOOL = discover_tools
