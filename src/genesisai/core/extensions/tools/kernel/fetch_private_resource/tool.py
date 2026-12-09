"""内核工具的单一声明；业务服务只负责准备和执行。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Literal

from genesisai.core.tools import Access, Availability, Foreground, Job, JsonValue, Output, Param, ToolContext, tool
from genesisai.core.tools.declaration import execute_service, prepare_service


@dataclass(frozen=True)
class NetworkLimits:
    """结构化输入，字段由声明统一校验。"""
    total_seconds: Annotated[float, Param('参数 network_limitsTotal_Seconds', ge=0.001)] | None = None
    io_seconds: Annotated[float, Param('参数 network_limitsIo_Seconds', ge=0.001)] | None = None
    response_bytes: Annotated[int, Param('参数 network_limitsResponse_Bytes', ge=0.001)] | None = None
    decoded_bytes: Annotated[int, Param('参数 network_limitsDecoded_Bytes', ge=0.001)] | None = None
    max_redirects: Annotated[int, Param('参数 network_limitsMax_Redirects', ge=0)] | None = None
    retry_initial_seconds: Annotated[float, Param('参数 network_limitsRetry_Initial_Seconds', ge=0.001)] | None = None
    retry_max_seconds: Annotated[float, Param('参数 network_limitsRetry_Max_Seconds', ge=0.001)] | None = None


def prepare(ctx, args):
    """在本次工作进程内准备服务与冻结预览。"""
    from .implementation import Implementation
    return prepare_service(ctx, args, Implementation)


def observe(args, payload):
    """保留业务服务产生的资源和验证观察。"""
    from .implementation import Implementation
    callback = getattr(Implementation, 'observe', None)
    return callback(args, payload) if callback is not None else []


@tool(category='kernel', routes=('direct_answer', 'web'),
      access=Access('network', 'none', network_boundary='private', mutates_state=False),
      execution=Job(timeout_seconds=30, execution_timeout_seconds=None), prepare=prepare, observe=observe,
      availability=Availability(platforms=('win32', 'linux', 'darwin'), dependencies=(), extra=None),
      output=Output(max_chars=1500000), history_lookup=False,
      launches_service=False, awaits_input=False,
      completion_field=None, requires_acceptance=False)
def fetch_private_resource(ctx: ToolContext, *,
    url: Annotated[str, Param('参数 url', min_length=1)],
    offset: Annotated[int | None, Param('起始偏移', ge=0)] = None,
    limit: Annotated[int | None, Param('本页数量上限', ge=1, le=200000)] = None,
    section: Annotated[Literal['text', 'source', 'links', 'structured', 'structured_raw', 'document_pages', 'page'] | None, Param('参数 section')] = None,
    block: Annotated[int | None, Param('参数 block', ge=0)] = None,
    page: Annotated[int | None, Param('参数 page', ge=1)] = None,
    fields: Annotated[list[Annotated[Literal['Product', 'Price', 'Low price', 'High price', 'Availability'], Param('参数 fieldsItem')]] | None, Param('参数 fields')] = None,
    include_cross_domain: Annotated[bool | None, Param('参数 include_cross_domain')] = None,
    discovery_depth: Annotated[int | None, Param('参数 discovery_depth', ge=0)] = None,
    refresh: Annotated[bool | None, Param('参数 refresh')] = None,
    network_limits: Annotated[NetworkLimits | None, Param('参数 network_limits')] = None,
    address_ranges: Annotated[list[Annotated[str, Param('参数 address_rangesItem', min_length=1)]], Param('参数 address_ranges', min_items=1)]
) -> dict[str, JsonValue]:
    '显式读取内网HTTP(S)资源；url和address_ranges必填，需要匹配的域名/CIDR范围授权或具体资源确认。每个DNS结果和重定向均校验授权，允许内网非标准端口。正文、链接、结构化数据和完整原文均可分页，长读取返回作业后用read_job取得结果。'
    return execute_service(ctx, {'url': url, 'offset': offset, 'limit': limit, 'section': section, 'block': block, 'page': page, 'fields': fields, 'include_cross_domain': include_cross_domain, 'discovery_depth': discovery_depth, 'refresh': refresh, 'network_limits': network_limits, 'address_ranges': address_ranges})


TOOL = fetch_private_resource
