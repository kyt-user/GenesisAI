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


@tool(category='kernel', routes=('coding', 'testing', 'local_files'),
      access=Access('read', 'workspace', network_boundary='public', mutates_state=False),
      execution=Job(timeout_seconds=30, execution_timeout_seconds=None), prepare=prepare, observe=observe,
      availability=Availability(platforms=('win32', 'linux', 'darwin'), dependencies=(), extra=None),
      output=Output(max_chars=200000), history_lookup=False,
      launches_service=False, awaits_input=False,
      completion_field=None, requires_acceptance=False)
def inspect_project(ctx: ToolContext, *,
    cwd: Annotated[str, Param('工作目录', min_length=1, max_length=2000)] = '.',
    section: Annotated[Literal['summary', 'packages', 'manifests', 'test_files', 'dependencies', 'html_files', 'source_roots', 'scan_errors', 'skipped_links'] | None, Param('参数 section')] = None,
    offset: Annotated[int | None, Param('起始偏移', ge=0)] = None,
    limit: Annotated[int | None, Param('本页数量上限', ge=1, le=1000)] = None
) -> dict[str, JsonValue]:
    '异步完整探测项目与子包、声明的测试入口、Python解释器和依赖；按packages/manifests/test_files/dependencies/html_files/source_roots/scan_errors/skipped_links分页，next_offset继续读取。显示扫描与读取错误、排除目录和跳过链接。显式command和根项目声明优先，无根入口的多包项目需选择cwd或command。'
    return execute_service(ctx, {'cwd': cwd, 'section': section, 'offset': offset, 'limit': limit})


TOOL = inspect_project
