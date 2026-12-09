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


@tool(category='kernel', routes=('coding', 'local_files', 'direct_answer', 'debugging', 'revision', 'testing'),
      access=Access('core', 'none', network_boundary='public', mutates_state=False),
      execution=Foreground(timeout_seconds=30), prepare=prepare, observe=observe,
      availability=Availability(platforms=('win32', 'linux', 'darwin'), dependencies=(), extra=None),
      output=Output(max_chars=12000), history_lookup=False,
      launches_service=False, awaits_input=True,
      completion_field=None, requires_acceptance=False)
def ask_user(ctx: ToolContext, *,
    question: Annotated[str, Param('需要用户回答的问题', min_length=1, max_length=1500)],
    options: Annotated[list[Annotated[str, Param('参数 optionsItem', min_length=1, max_length=250)]] | None, Param('互不重复的建议选项', max_items=6)] = None
) -> dict[str, JsonValue]:
    '关键信息缺失时暂停当前任务，向用户提问；可给出选项，也可自由回答'
    return execute_service(ctx, {'question': question, 'options': options})


TOOL = ask_user
