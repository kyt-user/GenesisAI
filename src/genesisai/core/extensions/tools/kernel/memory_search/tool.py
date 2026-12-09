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
def memory_search(ctx: ToolContext, *,
    query: Annotated[str | None, Param('查询文字', min_length=1, max_length=4000)] = None,
    corpus: Annotated[Literal['all', 'history', 'project', 'code'], Param('参数 corpus')] = 'all',
    limit: Annotated[int, Param('本页数量上限', ge=1, le=100)] = 8,
    offset: Annotated[int, Param('起始偏移', ge=0)] = 0,
    start_time: Annotated[str | None, Param('仅 history：带时区 ISO8601 起点（包含）；无关键词时须提供至少一个筛选条件')] = None,
    end_time: Annotated[str | None, Param('仅 history：带时区 ISO8601 终点（不包含）')] = None,
    session_id: Annotated[str | None, Param('仅 history：限定当前工作区中的会话', min_length=1, max_length=100)] = None,
    run_id: Annotated[str | None, Param('仅 history：限定逻辑运行', min_length=1, max_length=100)] = None,
    task_id: Annotated[str | None, Param('仅 history：按任务已登记的运行定位原文', min_length=1, max_length=100)] = None,
    current_session_first: Annotated[bool | None, Param('默认 true：相关命中优先当前会话；不会扩大工作区范围')] = None,
    snapshot: Annotated[int | None, Param('all/history 的历史水位：改词及翻页原样复用；all 的知识和代码不受此水位限制；0 表示空历史快照', ge=0)] = None
) -> dict[str, JsonValue]:
    '检索当前工作区的历史原文、项目知识或代码索引；history 可按带时区的日期范围、会话、运行或任务筛选，默认当前会话优先；all/history 返回历史水位 snapshot 供改词与翻页复用，知识和代码不受此水位限制；片段不能代替原文，需用 memory_read 核对'
    return execute_service(ctx, {'query': query, 'corpus': corpus, 'limit': limit, 'offset': offset, 'start_time': start_time, 'end_time': end_time, 'session_id': session_id, 'run_id': run_id, 'task_id': task_id, 'current_session_first': current_session_first, 'snapshot': snapshot})


TOOL = memory_search
