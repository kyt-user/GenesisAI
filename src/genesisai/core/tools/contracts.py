"""工具作者使用的声明类型；权限与执行仍由现有运行时负责。"""

from dataclasses import dataclass
from typing import Generic, Literal, TypeVar

from genesisai.core.tools.base import ToolContext
from genesisai.core.tools.observations import Observation


class JsonValue:
    """异构 JSON 正文专用类型，仍递归限制字符串键和有限 JSON 标量。"""


@dataclass(frozen=True)
class Param:
    """参数说明与局部约束；默认值只写在 Python 签名或数据类字段中。"""

    description: str
    ge: int | float | None = None
    le: int | float | None = None
    min_length: int | None = None
    max_length: int | None = None
    min_items: int | None = None
    max_items: int | None = None
    pattern: str | None = None
    unit: str | None = None
    discriminator: str | None = None


@dataclass(frozen=True)
class ReadPath:
    """准备阶段解析的读取路径；星号表示列表中的每个成员。"""

    parameter: str
    base: Literal['workspace', 'output'] = 'workspace'


@dataclass(frozen=True)
class WritePath:
    """准备阶段解析的写入路径；具体操作与文件指纹由 prepare 提供。"""

    parameter: str
    base: Literal['workspace', 'output'] = 'workspace'


@dataclass(frozen=True)
class Access:
    """没有静态路径的宿主服务声明能力边界，不代表授予用户权限。"""

    kind: Literal['core', 'read', 'write', 'network', 'shell'] = 'core'
    scope: Literal['none', 'authorized', 'workspace', 'output'] = 'none'
    network_boundary: Literal['public', 'private'] = 'public'
    mutates_state: bool = False


@dataclass(frozen=True)
class Foreground:
    """受控前台工作进程的等待时限，单位为秒。"""

    timeout_seconds: int = 30


@dataclass(frozen=True)
class Job:
    """现有持久作业服务执行；不另建调度器。"""

    timeout_seconds: int = 30
    execution_timeout_seconds: float | None = None


@dataclass(frozen=True)
class Availability:
    """声明所需平台与可选 Python 模块，缺失时仍能发现工具。"""

    platforms: tuple[str, ...] = ('win32', 'linux', 'darwin')
    dependencies: tuple[str, ...] = ()
    extra: str | None = None


@dataclass(frozen=True)
class Output:
    """模型投影字符预算；原始业务结果仍完整进入现有结果存储。"""

    max_chars: int = 12000


@dataclass(frozen=True)
class Continuation:
    """后续读取请求，必须再次走正常工具授权与预算。"""

    tool: str
    arguments: dict[str, JsonValue]


@dataclass(frozen=True)
class Failure:
    """已知部分结果的业务错误。"""

    code: str
    message: str
    retryable: bool = False


T = TypeVar('T')


@dataclass(frozen=True)
class ToolResult(Generic[T]):
    """业务结果与公共元数据；统一执行封套由 Executor 生成。"""

    data: T
    outcome: Literal['complete', 'partial'] = 'complete'
    error: Failure | None = None
    source_refs: tuple[str, ...] = ()
    artifact_refs: tuple[str, ...] = ()
    continuation: Continuation | None = None
    observations: tuple[Observation, ...] = ()


__all__ = [
    'Access', 'Availability', 'Continuation', 'Failure', 'Foreground', 'Job', 'Output',
    'JsonValue', 'Param', 'ReadPath', 'ToolContext', 'ToolResult', 'WritePath',
]
