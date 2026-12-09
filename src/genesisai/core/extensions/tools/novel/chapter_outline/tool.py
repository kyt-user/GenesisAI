"""按章节块提取段落和人物事实候选，返回覆盖范围、源哈希和next；不是完整语义大纲的保证的声明入口。"""
from typing import Annotated

from genesisai.core.tools import Access, Output, Param, ToolContext, tool
from genesisai.core.extensions.tools.office.contracts import PathArgument, HashArgument
from genesisai.core.extensions.tools.novel.contracts import ChapterOutline


@tool(
    category='novel',
    routes=('creative', 'creative_writing'),
    access=Access('read', 'authorized'),
    output=Output(max_chars=200000)
)
def chapter_outline(ctx: ToolContext, *,
    path: PathArgument,
    offset: Annotated[int, Param('章节字符起始偏移', ge=0)] = 0,
    limit: Annotated[int, Param('字符上限，仍受当前上下文预算约束', ge=1, le=50000)] = 50000,
    expected_sha256: HashArgument = None
) -> ChapterOutline:
    """按章节块提取段落和人物事实候选，返回覆盖范围、源哈希和next；不是完整语义大纲的保证。"""
    arguments = {key: value for key, value in locals().items() if key != "ctx" and value is not None}
    from .service import Service
    return Service().execute(ctx, arguments)


TOOL = chapter_outline
