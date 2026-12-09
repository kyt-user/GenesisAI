"""内核工具的单一声明；业务服务只负责准备和执行。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Literal

from genesisai.core.tools import Access, Availability, Foreground, Job, JsonValue, Output, Param, ToolContext, tool
from genesisai.core.tools.declaration import execute_service, prepare_service
from genesisai.core.tools.base import SchemaValidationError
from genesisai.core.extensions.tools.kernel.contracts import ReadJobResult


def validate(args):
    """input_id、output=true 或 wait_seconds 需要 job_id；output=false 查询状态时不得提供 offset/limit。"""
    if not args['job_id'] and (args['input_id'] or args['output'] is True or args['wait_seconds']):
        raise SchemaValidationError('输入回执、输出或等待需要 job_id')
    if args['job_id'] and args['output'] is False and any(args[key] is not None for key in ('offset', 'limit')):
        raise SchemaValidationError('output=false 不能同时提供 offset/limit')





def prepare(ctx, args):
    """在本次工作进程内准备服务与冻结预览。"""
    from .implementation import Implementation
    return prepare_service(ctx, args, Implementation)


def observe(args, payload):
    """保留业务服务产生的资源和验证观察。"""
    from .implementation import Implementation
    callback = getattr(Implementation, 'observe', None)
    return callback(args, payload) if callback is not None else []


@tool(category='kernel', routes=('jobs',),
      access=Access('read', 'none', network_boundary='public', mutates_state=False),
      execution=Foreground(timeout_seconds=35), prepare=prepare, observe=observe, validate=validate,
      availability=Availability(platforms=('win32', 'linux', 'darwin'), dependencies=(), extra=None),
      output=Output(max_chars=12000), history_lookup=False,
      launches_service=False, awaits_input=False,
      completion_field=None, requires_acceptance=False)
def read_job(ctx: ToolContext, *,
    job_id: Annotated[str | None, Param('参数 job_id', max_length=100)] = None,
    input_id: Annotated[str | None, Param('查询交互输入的持久回执；必须同时给出 job_id', min_length=1)] = None,
    output: Annotated[bool | None, Param('指定 job_id 时默认读取状态与输出；false 仅查询状态，此时不能提供 offset/limit')] = None,
    offset: Annotated[int | None, Param('输出的 UTF-8 字节偏移；列举作业时为条目偏移', ge=0)] = None,
    limit: Annotated[int | None, Param('输出页字节数，默认 4000；列举作业时为条目数，默认 50', ge=1, le=8000)] = None,
    wait_seconds: Annotated[float | None, Param('等待此作业完成，最多 30 秒；运行中返回状态，可继续等待', ge=0, le=30)] = None
) -> ReadJobResult:
    '列出本会话作业，或按 job_id 默认读取状态与输出；output=false 仅查询状态。wait_seconds 最多等待 30 秒，read_result 提供续读参数。外层 ok 仅表示查询成功，实际作业是否成功须看 data.status、exit_code 和验证任务的 passed；运行中不代表通过。前台依赖由宿主自动等待并收取，无需模型反复轮询。命令编码异常见 decoding_warnings，保存的日志及分页偏移统一为 UTF-8。'
    return execute_service(ctx, {'job_id': job_id, 'input_id': input_id, 'output': output, 'offset': offset, 'limit': limit, 'wait_seconds': wait_seconds})


TOOL = read_job
