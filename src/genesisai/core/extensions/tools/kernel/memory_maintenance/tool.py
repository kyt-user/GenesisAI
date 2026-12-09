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


@tool(category='kernel', routes=('memory',),
      access=Access('core', 'none', network_boundary='public', mutates_state=False),
      execution=Foreground(timeout_seconds=30), prepare=prepare, observe=observe,
      availability=Availability(platforms=('win32', 'linux', 'darwin'), dependencies=(), extra=None),
      output=Output(max_chars=24000), history_lookup=True,
      launches_service=False, awaits_input=False,
      completion_field=None, requires_acceptance=False)
def memory_maintenance(ctx: ToolContext, *,
    operation: Annotated[Literal['status', 'refresh', 'rebuild', 'cancel'], Param('操作类型')],
    maintenance_id: Annotated[str | None, Param('参数 maintenance_id', min_length=1)] = None,
    offset: Annotated[int, Param('起始偏移', ge=0)] = 0,
    limit: Annotated[int, Param('本页数量上限', ge=1, le=1000)] = 50,
    wait_seconds: Annotated[float, Param('参数 wait_seconds', ge=0, le=30)] = 0
) -> dict[str, JsonValue]:
    '查看、提交或取消后台索引和记忆维护；维护只重建派生数据，不删除用户文件；返回maintenance_id后用status分页查询，wait_seconds可有界等待'
    return execute_service(ctx, {'operation': operation, 'maintenance_id': maintenance_id, 'offset': offset, 'limit': limit, 'wait_seconds': wait_seconds})


TOOL = memory_maintenance
