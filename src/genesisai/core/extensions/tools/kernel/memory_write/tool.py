"""内核工具的单一声明；业务服务只负责准备和执行。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Literal

from genesisai.core.tools import Access, Availability, Foreground, Job, JsonValue, Output, Param, ToolContext, tool
from genesisai.core.tools.declaration import execute_service, prepare_service


@dataclass(frozen=True)
class EntriesitembodyRef:
    """结构化输入，字段由声明统一校验。"""
    ref: Annotated[str, Param('参数 entriesItemBody_RefRef', min_length=1)]
    revision: Annotated[int, Param('参数 entriesItemBody_RefRevision', ge=1)] | None = None
    view: Annotated[Literal['record', 'content'], Param('参数 entriesItemBody_RefView')] | None = None
    offset: Annotated[int, Param('参数 entriesItemBody_RefOffset', ge=0)] | None = None
    length: Annotated[int, Param('参数 entriesItemBody_RefLength', ge=1)] | None = None


@dataclass(frozen=True)
class Entriesitem:
    """结构化输入，字段由声明统一校验。"""
    title: Annotated[str, Param('参数 entriesItemTitle', min_length=1, max_length=200)]
    kind: Annotated[Literal['decision', 'constraint', 'experience', 'architecture', 'hypothesis'], Param('参数 entriesItemKind')]
    body: Annotated[str, Param('事实正文；与 body_ref 二选一', min_length=1)] | None = None
    body_ref: Annotated[EntriesitembodyRef, Param('memory_search/memory_read 可读取的精确正文引用；按字符范围冻结为事实。文件需 file_ 快照，用户原文需 event_ 和 view=content')] | None = None
    sources: Annotated[list[Annotated[str, Param('参数 entriesItemSourcesItem')]], Param('不重复的可验证来源；内联 body 必须提供。body_ref 自动成为来源')] | None = None
    ref: Annotated[str, Param('参数 entriesItemRef', min_length=1)] | None = None
    expected_revision: Annotated[int, Param('参数 entriesItemExpected_Revision', ge=1)] | None = None
    status: Annotated[Literal['active', 'unverified', 'stale', 'superseded'], Param('参数 entriesItemStatus')] | None = None
    shared: Annotated[bool, Param('参数 entriesItemShared')] | None = None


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
      access=Access('core', 'none', network_boundary='public', mutates_state=True),
      execution=Foreground(timeout_seconds=30), prepare=prepare, observe=observe,
      availability=Availability(platforms=('win32', 'linux', 'darwin'), dependencies=(), extra=None),
      output=Output(max_chars=24000), history_lookup=False,
      launches_service=False, awaits_input=False,
      completion_field=None, requires_acceptance=False)
def memory_write(ctx: ToolContext, *,
    entries: Annotated[list[Annotated[Entriesitem, Param('参数 entriesItem')]], Param('原子保存一个或多个独立事实；可按同一文档引用的不同字符范围拆分，不重复发送大正文', min_items=1)]
) -> dict[str, JsonValue]:
    '按 entries 原子保存或修正独立事实；每条使用 body 或 body_ref 精确文档引用及字符范围，引用正文冻结并自动记入来源；默认未验证，修改须携带读取到的版本号'
    return execute_service(ctx, {'entries': entries})


TOOL = memory_write
