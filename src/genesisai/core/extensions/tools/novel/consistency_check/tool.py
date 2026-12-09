"""按块登记证据并查询跨章事实表和可能差异；返回覆盖范围、事实分页和next，不把未扫描章节当作一致的声明入口。"""
from typing import Annotated

from genesisai.core.tools import Access, Output, Param, ToolContext, tool
from genesisai.core.extensions.tools.office.contracts import PathArgument, HashArgument
from genesisai.core.extensions.tools.novel.contracts import ConsistencyCheck


@tool(
    category='novel',
    routes=('creative', 'creative_writing'),
    access=Access('read', 'authorized'),
    output=Output(max_chars=200000)
)
def consistency_check(ctx: ToolContext, *,
    path: PathArgument,
    offset: Annotated[int, Param('章节字符起始偏移', ge=0)] = 0,
    limit: Annotated[int, Param('字符上限，仍受当前上下文预算约束', ge=1, le=50000)] = 50000,
    expected_sha256: HashArgument = None,
    group: Annotated[str, Param('会话事实表的工作区目录范围', min_length=1, max_length=2000)] = '.',
    fact_offset: Annotated[int, Param('事实表分页起始位置', ge=0)] = 0,
    fact_limit: Annotated[int, Param('本页事实条数', ge=1, le=1000)] = 100
) -> ConsistencyCheck:
    """按块登记证据并查询跨章事实表和可能差异；返回覆盖范围、事实分页和next，不把未扫描章节当作一致。"""
    arguments = {key: value for key, value in locals().items() if key != "ctx" and value is not None}
    from .service import Service
    return Service().execute(ctx, arguments)


TOOL = consistency_check
