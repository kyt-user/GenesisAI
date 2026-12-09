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


@tool(category='kernel', routes=('skill', 'local_files'),
      access=Access('core', 'none', network_boundary='public', mutates_state=False),
      execution=Foreground(timeout_seconds=30), prepare=prepare, observe=observe,
      availability=Availability(platforms=('win32', 'linux', 'darwin'), dependencies=(), extra=None),
      output=Output(max_chars=12000), history_lookup=False,
      launches_service=False, awaits_input=False,
      completion_field=None, requires_acceptance=False)
def use_skill(ctx: ToolContext, *,
    name: Annotated[str, Param('名称', min_length=1, max_length=64)],
    stage: Annotated[str, Param('要加载或卸载的明确阶段，内置 Skill 使用 run', pattern='^[a-z][a-z0-9_]{0,63}$')],
    operation: Annotated[Literal['load', 'unload'], Param('按阶段持久加载或卸载 Skill；默认 load')] = 'load'
) -> dict[str, JsonValue]:
    '按阶段持久加载已注册 Skill 及其依赖，返回完整正文；operation=unload 卸载'
    return execute_service(ctx, {'name': name, 'stage': stage, 'operation': operation})


TOOL = use_skill
