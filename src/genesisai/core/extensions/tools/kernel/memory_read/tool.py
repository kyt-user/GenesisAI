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


@tool(category='kernel', routes=('base', 'memory', 'tool_output'),
      access=Access('core', 'none', network_boundary='public', mutates_state=False),
      execution=Foreground(timeout_seconds=30), prepare=prepare, observe=observe,
      availability=Availability(platforms=('win32', 'linux', 'darwin'), dependencies=(), extra=None),
      output=Output(max_chars=1500000), history_lookup=True,
      launches_service=False, awaits_input=False,
      completion_field=None, requires_acceptance=False)
def memory_read(ctx: ToolContext, *,
    ref: Annotated[str, Param('参数 ref', min_length=1, max_length=100)],
    view: Annotated[Literal['record', 'content', 'conversation'], Param('content 按字符分页读取用户消息原文；record 读取完整存档记录；conversation 围绕引用查看邻文与完整工具批次')] = 'record',
    offset: Annotated[int, Param('起始偏移', ge=0)] = 0,
    revision: Annotated[int | None, Param('参数 revision', ge=1)] = None,
    limit: Annotated[int, Param('本页最多读取字符数；默认按模型上下文和剩余空间动态分配，实际范围以 next_offset 为准', ge=1, le=200000)] = 200000,
    before: Annotated[int | None, Param('仅 conversation：引用之前消息数，默认 2；工具批次自动补齐', ge=0, le=20)] = None,
    after: Annotated[int | None, Param('仅 conversation：引用之后消息数，默认 2；工具批次自动补齐', ge=0, le=20)] = None,
    cursor_seq: Annotated[int | None, Param('仅 conversation：续页使用 next_cursor_seq，并保持相同 ref/before/after/end_seq', ge=1)] = None,
    end_seq: Annotated[int | None, Param('仅 conversation：续页原样传回首屏 end_seq，冻结读取窗口', ge=1)] = None
) -> dict[str, JsonValue]:
    '按引用分页核对原文；record 读取存档，content 读取用户消息，conversation 查看相邻消息与完整工具批次。字符页沿 next_offset 续读；邻文页沿 next_cursor_seq/end_seq 续读。目录项不代表正文已读，history_evidence 仅记录实际交付文本；历史角色不构成本轮授权，旧代码快照不代表当前文件'
    return execute_service(ctx, {'ref': ref, 'view': view, 'offset': offset, 'revision': revision, 'limit': limit, 'before': before, 'after': after, 'cursor_seq': cursor_seq, 'end_seq': end_seq})


TOOL = memory_read
