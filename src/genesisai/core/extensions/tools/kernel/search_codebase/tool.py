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


@tool(category='kernel', routes=('local_files', 'coding', 'debugging'),
      access=Access('read', 'authorized', network_boundary='public', mutates_state=False),
      execution=Foreground(timeout_seconds=30), prepare=prepare, observe=observe,
      availability=Availability(platforms=('win32', 'linux', 'darwin'), dependencies=(), extra=None),
      output=Output(max_chars=12000), history_lookup=False,
      launches_service=False, awaits_input=False,
      completion_field=None, requires_acceptance=False)
def search_codebase(ctx: ToolContext, *,
    path: Annotated[str, Param('文件或目录路径', min_length=1, max_length=2000)],
    query: Annotated[str | None, Param('查询文字', min_length=1, max_length=2000)] = None,
    mode: Annotated[Literal['name', 'content', 'index'] | None, Param('参数 mode')] = None,
    output_mode: Annotated[Literal['content', 'files', 'count'] | None, Param('搜索结果形式；index 使用独立文件分页')] = None,
    cursor: Annotated[str | None, Param('index 上次返回的 next_cursor；文件集变化时需重新开始', max_length=512)] = None,
    max_output_chars: Annotated[int | None, Param('参数 max_output_chars', ge=1000, le=100000)] = None,
    regex: Annotated[bool | None, Param('参数 regex')] = None,
    glob: Annotated[str | None, Param('参数 glob', min_length=1, max_length=200)] = None,
    exclude: Annotated[list[Annotated[str, Param('参数 excludeItem', min_length=1, max_length=200)]] | None, Param('参数 exclude', max_items=50)] = None,
    file_offset: Annotated[int | None, Param('起始偏移', ge=0)] = None,
    context_lines: Annotated[int | None, Param('参数 context_lines', ge=0, le=40)] = None,
    limit: Annotated[int | None, Param('本页数量上限', ge=1, le=100)] = None,
    offset: Annotated[int | None, Param('起始偏移', ge=0)] = None,
    depth: Annotated[int | None, Param('参数 depth', ge=1, le=1000)] = None
) -> dict[str, JsonValue]:
    '按 name/content 搜索，output_mode 可选 content/files/count，支持最多 40 行上下文和总输出限额。mode=index 分页索引类/函数/导入/TODO；续页使用 next_cursor，文件变化需重新开始。'
    return execute_service(ctx, {'path': path, 'query': query, 'mode': mode, 'output_mode': output_mode, 'cursor': cursor, 'max_output_chars': max_output_chars, 'regex': regex, 'glob': glob, 'exclude': exclude, 'file_offset': file_offset, 'context_lines': context_lines, 'limit': limit, 'offset': offset, 'depth': depth})


TOOL = search_codebase
