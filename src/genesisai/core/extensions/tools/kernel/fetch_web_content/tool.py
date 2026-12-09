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
      access=Access('network', 'none', network_boundary='public', mutates_state=False),
      execution=Job(timeout_seconds=30, execution_timeout_seconds=None), prepare=prepare, observe=observe,
      availability=Availability(platforms=('win32', 'linux', 'darwin'), dependencies=(), extra=None),
      output=Output(max_chars=1500000), history_lookup=False,
      launches_service=False, awaits_input=False,
      completion_field=None, requires_acceptance=False)
def fetch_web_content(ctx: ToolContext, *,
    query: Annotated[str | None, Param('查询文字', min_length=1, max_length=500)] = None,
    url: Annotated[str | None, Param('参数 url', min_length=1)] = None,
    offset: Annotated[int, Param('起始偏移', ge=0)] = 0,
    limit: Annotated[int | None, Param('本页数量上限', ge=1, le=200000)] = None,
    section: Annotated[Literal['text', 'source', 'links', 'structured', 'structured_raw', 'document_pages', 'page'] | None, Param('参数 section')] = None,
    block: Annotated[int | None, Param('参数 block', ge=0)] = None,
    page: Annotated[int | None, Param('参数 page', ge=1)] = None,
    fields: Annotated[list[Annotated[Literal['Product', 'Price', 'Low price', 'High price', 'Availability'], Param('参数 fieldsItem')]] | None, Param('参数 fields')] = None,
    include_cross_domain: Annotated[bool | None, Param('参数 include_cross_domain')] = None,
    discovery_depth: Annotated[int | None, Param('参数 discovery_depth', ge=0)] = None,
    refresh: Annotated[bool, Param('参数 refresh')] = False,
    result_count: Annotated[int, Param('参数 result_count', ge=1, le=100)] = 10,
    provider: Annotated[str | None, Param('参数 provider', min_length=1)] = None,
    language: Annotated[str | None, Param('参数 language', min_length=1, max_length=20)] = None,
    country: Annotated[str | None, Param('参数 country', min_length=2, max_length=20)] = None,
    freshness: Annotated[str | None, Param('参数 freshness', min_length=1, max_length=50)] = None,
    allowed_domains: Annotated[list[Annotated[str, Param('参数 allowed_domainsItem', min_length=1, max_length=253)]] | None, Param('参数 allowed_domains')] = None,
    network_limits: Annotated[NetworkLimits | None, Param('参数 network_limits')] = None
) -> dict[str, JsonValue]:
    '检索公网（result_count、offset、过滤与provider分页），或抓取任意授权公网URL。完整源保存；section按正文/text、原文/source、链接/links、结构化块/structured或structured_raw、PDF页目录/document_pages与page分页。链接发现不代表访问授权。query或url二选一。'
    return execute_service(ctx, {'query': query, 'url': url, 'offset': offset, 'limit': limit, 'section': section, 'block': block, 'page': page, 'fields': fields, 'include_cross_domain': include_cross_domain, 'discovery_depth': discovery_depth, 'refresh': refresh, 'result_count': result_count, 'provider': provider, 'language': language, 'country': country, 'freshness': freshness, 'allowed_domains': allowed_domains, 'network_limits': network_limits})


TOOL = fetch_web_content
