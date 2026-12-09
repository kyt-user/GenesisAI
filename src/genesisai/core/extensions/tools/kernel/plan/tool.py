"""内核工具的单一声明；业务服务只负责准备和执行。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Literal

from genesisai.core.tools import Access, Availability, Foreground, Job, JsonValue, Output, Param, ToolContext, tool
from genesisai.core.tools.declaration import execute_service, prepare_service


@dataclass(frozen=True)
class Upsertitem:
    """结构化输入，字段由声明统一校验。"""
    id: Annotated[str, Param('参数 upsertItemId', min_length=1)]
    kind: Annotated[Literal['phase', 'step', 'acceptance'], Param('参数 upsertItemKind')] | None = None
    text: Annotated[str, Param('参数 upsertItemText', min_length=1)] | None = None
    parent: Annotated[str, Param('父阶段ID；空字符串表示根节点')] | None = None
    status: Annotated[Literal['pending', 'in_progress', 'completed', 'cancelled'], Param('参数 upsertItemStatus')] | None = None
    requires_verification: Annotated[bool, Param('参数 upsertItemRequires_Verification')] | None = None
    evidence_calls: Annotated[list[Annotated[str, Param('参数 upsertItemEvidence_CallsItem', min_length=1)]], Param('参数 upsertItemEvidence_Calls')] | None = None
    reason: Annotated[str, Param('参数 upsertItemReason', min_length=1)] | None = None


def prepare(ctx, args):
    """在本次工作进程内准备服务与冻结预览。"""
    from .implementation import Implementation
    return prepare_service(ctx, args, Implementation)


def observe(args, payload):
    """保留业务服务产生的资源和验证观察。"""
    from .implementation import Implementation
    callback = getattr(Implementation, 'observe', None)
    return callback(args, payload) if callback is not None else []


@tool(category='kernel', routes=('task', 'coding', 'capability_builder'),
      access=Access('core', 'none', network_boundary='public', mutates_state=False),
      execution=Foreground(timeout_seconds=30), prepare=prepare, observe=observe,
      availability=Availability(platforms=('win32', 'linux', 'darwin'), dependencies=(), extra=None),
      output=Output(max_chars=8000), history_lookup=False,
      launches_service=False, awaits_input=False,
      completion_field=None, requires_acceptance=False)
def plan(ctx: ToolContext, *,
    operation: Annotated[Literal['read', 'update'], Param('操作类型')],
    section: Annotated[Literal['plan', 'objective', 'instructions', 'constraints', 'handoff'] | None, Param('参数 section')] = None,
    offset: Annotated[int | None, Param('起始偏移', ge=0)] = None,
    limit: Annotated[int | None, Param('本页数量上限', ge=1, le=100)] = None,
    max_chars: Annotated[int | None, Param('参数 max_chars', ge=1, le=200000)] = None,
    parent: Annotated[str | None, Param('参数 parent', min_length=1)] = None,
    status: Annotated[Literal['pending', 'in_progress', 'completed', 'cancelled'] | None, Param('参数 status')] = None,
    expected_revision: Annotated[int | None, Param('更新必填：使用当前 plan_revision，冲突后先重读', ge=0)] = None,
    upsert: Annotated[list[Annotated[Upsertitem, Param('参数 upsertItem')]] | None, Param('参数 upsert')] = None,
    remove: Annotated[list[Annotated[str, Param('参数 removeItem', min_length=1)]] | None, Param('参数 remove')] = None,
    non_goals: Annotated[list[Annotated[str, Param('参数 non_goalsItem', min_length=1)]] | None, Param('参数 non_goals')] = None
) -> dict[str, JsonValue]:
    '分页读取任务目标、约束和交接；按版本增量更新阶段、步骤与验收项，完成项绑定实际工具调用证据'
    return execute_service(ctx, {'operation': operation, 'section': section, 'offset': offset, 'limit': limit, 'max_chars': max_chars, 'parent': parent, 'status': status, 'expected_revision': expected_revision, 'upsert': upsert, 'remove': remove, 'non_goals': non_goals})


TOOL = plan
