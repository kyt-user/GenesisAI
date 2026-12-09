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
      completion_field='result', requires_acceptance=False)
def attempt_completion(ctx: ToolContext, *,
    result: Annotated[str, Param('任务结果说明', min_length=1, max_length=20000)],
    command: Annotated[str | None, Param('程序及独立参数', min_length=1, max_length=2000)] = None
) -> dict[str, JsonValue]:
    '提交最终回答供宿主检查文件、验证结果和证据，通过后结束任务'
    return execute_service(ctx, {'result': result, 'command': command})


TOOL = attempt_completion
