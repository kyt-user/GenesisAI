"""内核工具的单一声明；业务服务只负责准备和执行。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Literal

from genesisai.core.tools import Access, Availability, Foreground, Job, JsonValue, Output, Param, ToolContext, tool
from genesisai.core.tools.declaration import execute_service, prepare_service
from genesisai.core.tools.base import SchemaValidationError
from genesisai.core.extensions.tools.kernel.contracts import ReadFilesResult


@dataclass(frozen=True)
class Filesitem:
    """结构化输入，字段由声明统一校验。"""
    path: Annotated[str, Param('参数 filesItemPath', min_length=1, max_length=2000)]
    line_start: Annotated[int, Param('参数 filesItemLine_Start', ge=1)] | None = None
    line_end: Annotated[int, Param('参数 filesItemLine_End', ge=1)] | None = None
    offset: Annotated[int, Param('参数 filesItemOffset', ge=0)] | None = None
    limit: Annotated[int, Param('参数 filesItemLimit', ge=1, le=200000)] | None = None


def validate(args):
    """files 与 path/paths 及顶层范围互斥；必须指定目标，合计至多 50 项；行起止须成对且有效，行范围与 offset 互斥。"""
    files = args['files']
    if files is not None:
        if any(args[key] is not None for key in ('path', 'paths', 'line_start', 'line_end', 'offset', 'limit')):
            raise SchemaValidationError('files 与 path/paths 及顶层范围不能混用')
        ranges = [vars(item) for item in files]
    else:
        count = len(args['paths'] or []) + (args['path'] is not None)
        if not 1 <= count <= 50:
            raise SchemaValidationError('必须提供 1 至 50 个文件目标')
        ranges = [args]
    for item in ranges:
        start, end = item['line_start'], item['line_end']
        if (start is None) != (end is None) or (start is not None and end < start):
            raise SchemaValidationError('line_start 和 line_end 须成对且范围有效')
        if start is not None and item['offset'] is not None:
            raise SchemaValidationError('行范围不能与 offset 混用')


def prepare(ctx, args):
    """在本次工作进程内准备服务与冻结预览。"""
    from .implementation import Implementation
    return prepare_service(ctx, args, Implementation)


def observe(args, payload):
    """保留业务服务产生的资源和验证观察。"""
    from .implementation import Implementation
    callback = getattr(Implementation, 'observe', None)
    return callback(args, payload) if callback is not None else []


@tool(category='kernel', routes=('direct_answer', 'local_files', 'file_management', 'coding', 'creative'),
      access=Access('read', 'authorized', network_boundary='public', mutates_state=False),
      execution=Job(timeout_seconds=30, execution_timeout_seconds=None), prepare=prepare, observe=observe, validate=validate,
      availability=Availability(platforms=('win32', 'linux', 'darwin'), dependencies=(), extra=None),
      output=Output(max_chars=12000), history_lookup=False,
      launches_service=False, awaits_input=False,
      completion_field=None, requires_acceptance=False)
def read_files(ctx: ToolContext, *,
    path: Annotated[str | None, Param('文件或目录路径', min_length=1, max_length=2000)] = None,
    paths: Annotated[list[Annotated[str, Param('参数 pathsItem', min_length=1, max_length=2000)]] | None, Param('文件路径列表', min_items=1, max_items=50)] = None,
    files: Annotated[list[Annotated[Filesitem, Param('参数 filesItem')]] | None, Param('每个文件可指定独立范围；不与 path/paths 混用', min_items=1, max_items=50)] = None,
    max_output_chars: Annotated[int, Param('整次调用正文字符总量，默认 24000；返回 remaining_requests 可继续读取', ge=1000, le=200000)] = 24000,
    line_start: Annotated[int | None, Param('参数 line_start', ge=1)] = None,
    line_end: Annotated[int | None, Param('参数 line_end', ge=1)] = None,
    offset: Annotated[int | None, Param('起始偏移', ge=0)] = None,
    limit: Annotated[int | None, Param('本页数量上限', ge=1, le=200000)] = None
) -> ReadFilesResult:
    '读取授权文件正文；path/paths 使用统一范围，files 可为每个文件指定独立行范围或字符偏移。整批先解析路径，缺失时返回从零计数的 failed_index、failed_request 和 unattempted，尚未读取任何正文。max_output_chars 限制总正文，remaining_requests 可直接作为后续 files 继续读取；超过模型交付额度时正文存为引用，保留续读参数。'
    return execute_service(ctx, {'path': path, 'paths': paths, 'files': files, 'max_output_chars': max_output_chars, 'line_start': line_start, 'line_end': line_end, 'offset': offset, 'limit': limit})


TOOL = read_files
