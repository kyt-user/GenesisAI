"""内核工具的单一声明；业务服务只负责准备和执行。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Literal

from genesisai.core.tools import Access, Availability, Foreground, Job, JsonValue, Output, Param, ToolContext, tool
from genesisai.core.tools.declaration import execute_service, prepare_service
from genesisai.core.extensions.tools.kernel.contracts import RunCommandsResult


@dataclass(frozen=True)
class Interaction:
    """结构化输入，字段由声明统一校验。"""
    mode: Annotated[Literal['pipe', 'pty'], Param('参数 interactionMode')]
    rows: Annotated[int, Param('参数 interactionRows', ge=1, le=32767)] | None = None
    columns: Annotated[int, Param('参数 interactionColumns', ge=1, le=32767)] | None = None


def prepare(ctx, args):
    """在本次工作进程内准备服务与冻结预览。"""
    from .implementation import Implementation
    return prepare_service(ctx, args, Implementation)


def observe(args, payload):
    """保留业务服务产生的资源和验证观察。"""
    from .implementation import Implementation
    callback = getattr(Implementation, 'observe', None)
    return callback(args, payload) if callback is not None else []


@tool(category='kernel', routes=('local_files', 'testing', 'coding', 'git_read', 'debugging'),
      access=Access('shell', 'workspace', network_boundary='public', mutates_state=True),
      execution=Foreground(timeout_seconds=605), prepare=prepare, observe=observe,
      availability=Availability(platforms=('win32', 'linux', 'darwin'), dependencies=(), extra=None),
      output=Output(max_chars=24000), history_lookup=False,
      launches_service=False, awaits_input=False,
      completion_field=None, requires_acceptance=False)
def run_commands(ctx: ToolContext, *,
    command: Annotated[list[Annotated[str, Param('参数 commandItem')]] | None, Param('一次执行一个程序。第 0 项为程序路径，之后每项为一个参数，例如 ["flutter", "--version"]。多条命令分别调用。Windows 内置命令须显式使用 ["cmd.exe", "/d", "/c", "echo hello"]。', min_items=1)] = None,
    background: Annotated[bool, Param('是否立即返回后台作业')] = False,
    output_encoding: Annotated[str, Param('stdout/stderr 的真实文本编码，默认 utf-8；如 Windows GBK 程序填 gbk。日志统一存 UTF-8；编码错误报告告警，无敏感值时保留字节转义，有敏感值时隐藏受影响流后续内容。PTY 只接受 utf-8。Python 默认注入 UTF-8 环境，显式 env_from 映射优先；-E/-I 会忽略环境。', min_length=1, max_length=50)] = 'utf-8',
    verification: Annotated[Literal['build', 'static'] | None, Param('将显式构建/静态检查命令的真实退出状态记录为验证证据；测试命令另按测试框架统计，不得把未执行的检查声明为通过')] = None,
    write_paths: Annotated[list[Annotated[str, Param('参数 write_pathsItem', min_length=1)]] | None, Param('声明可能写入的工作区路径，用于冲突排队；省略时协调整个 cwd，纯只读命令或服务可显式传 []。这不是文件系统沙箱。')] = None,
    interaction: Annotated[Interaction | None, Param('参数 interaction')] = None,
    cwd: Annotated[str, Param('工作目录', min_length=1, max_length=2000)] = '.',
    env_from: Annotated[dict[str, Annotated[str, Param('参数 env_fromValue')]] | None, Param('明确授权的子进程变量名到宿主环境变量名映射；参数不包含密钥值')] = None,
    timeout_seconds: Annotated[int | None, Param('可选执行总时限；超过短响应窗口的命令转为可取消持久作业', ge=1)] = None
) -> RunCommandsResult:
    '一次运行一个程序。command 是程序名和参数数组，不能放多条命令整句。Windows 的 echo、dir 等内置命令须显式调用 cmd.exe。background=true 返回 job_id，用 read_job 和 stop_job 管理。外层 ok 表示工具调用成功，命令是否成功须看 data.status、exit_code 和验证任务的 passed；queued/running 仅表示已提交。默认以 UTF-8 解码输出，其他程序可通过 output_encoding 指定真实编码，不能通过重跑有副作用命令来找回已生成的输出。未指定command时优先项目声明的唯一测试入口；inspect_project可异步查看项目和子包。'
    return execute_service(ctx, {'command': command, 'background': background, 'output_encoding': output_encoding, 'verification': verification, 'write_paths': write_paths, 'interaction': interaction, 'cwd': cwd, 'env_from': env_from, 'timeout_seconds': timeout_seconds})


TOOL = run_commands
