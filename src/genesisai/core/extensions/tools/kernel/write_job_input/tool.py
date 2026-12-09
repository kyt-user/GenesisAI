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


@tool(category='kernel', routes=('jobs',),
      access=Access('write', 'workspace', network_boundary='public', mutates_state=True),
      execution=Foreground(timeout_seconds=35), prepare=prepare, observe=observe,
      availability=Availability(platforms=('win32', 'linux', 'darwin'), dependencies=(), extra=None),
      output=Output(max_chars=12000), history_lookup=False,
      launches_service=False, awaits_input=False,
      completion_field=None, requires_acceptance=False)
def write_job_input(ctx: ToolContext, *,
    job_id: Annotated[str, Param('参数 job_id', min_length=1)],
    action: Annotated[Literal['write', 'close', 'resize'], Param('参数 action')],
    text: Annotated[str | None, Param('文本')] = None,
    secret_from_env: Annotated[str | None, Param('参数 secret_from_env', min_length=1)] = None,
    append_newline: Annotated[bool | None, Param('参数 append_newline')] = None,
    rows: Annotated[int | None, Param('参数 rows', ge=1, le=32767)] = None,
    columns: Annotated[int | None, Param('参数 columns', ge=1, le=32767)] = None
) -> dict[str, JsonValue]:
    '向当前会话已明确启用 pipe/pty 的命令作业写入输入、关闭管道输入或调整终端尺寸。返回持久 input_id；accepted 表示排队接受，sent 才表示发送完成。用 read_job(job_id,input_id) 查询；结果未知时禁止重发。密钥使用 secret_from_env 传宿主变量名。'
    return execute_service(ctx, {'job_id': job_id, 'action': action, 'text': text, 'secret_from_env': secret_from_env, 'append_newline': append_newline, 'rows': rows, 'columns': columns})


TOOL = write_job_input
