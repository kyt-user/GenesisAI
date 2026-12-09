"""读取指定章节内容，返回正文和角色出现统计的声明入口。"""
from typing import Annotated

from genesisai.core.tools import Access, Param, ToolContext, tool
from genesisai.core.extensions.tools.office.contracts import PathArgument
from genesisai.core.extensions.tools.novel.contracts import ChapterRead


@tool(
    category='novel',
    routes=('creative', 'creative_writing'),
    access=Access('read', 'authorized')
)
def chapter_read(ctx: ToolContext, *,
    path: PathArgument,
    offset: Annotated[int, Param('章节字符起始偏移', ge=0)] = 0,
    limit: Annotated[int, Param('字符上限，仍受当前上下文预算约束', ge=1, le=50000)] = 50000
) -> ChapterRead:
    """读取指定章节内容，返回正文和角色出现统计。"""
    arguments = {key: value for key, value in locals().items() if key != "ctx" and value is not None}
    from .service import Service
    return Service().execute(ctx, arguments)


TOOL = chapter_read
