"""扫描工作区章节文件，按编号排列并显示标题和字数的声明入口。"""
from typing import Annotated

from genesisai.core.tools import Access, Param, ToolContext, tool

from genesisai.core.extensions.tools.novel.contracts import ChapterList


@tool(
    category='novel',
    routes=('creative', 'creative_writing'),
    access=Access('read', 'authorized')
)
def chapter_list(ctx: ToolContext, *,
    path: Annotated[str, Param('工作区内的章节目录', min_length=1, max_length=2000)] = '.',
    glob: Annotated[str, Param('章节文件 glob 匹配模式', min_length=1, max_length=200)] = '**/*'
) -> ChapterList:
    """扫描工作区章节文件，按编号排列并显示标题和字数。"""
    arguments = {key: value for key, value in locals().items() if key != "ctx" and value is not None}
    from .service import Service
    return Service().execute(ctx, arguments)


TOOL = chapter_list
