"""按段落、表格行、页眉或页脚分页读取DOCX；next包含续读参数和源哈希，单元过长时沿text_offset继续的声明入口。"""
from typing import Annotated, Literal

from genesisai.core.tools import Access, Availability, Job, Output, Param, ToolContext, tool
from genesisai.core.extensions.tools.office.contracts import PathArgument, HashArgument
from genesisai.core.extensions.tools.office.contracts import DocumentPage


@tool(
    category='office',
    routes=('docx',),
    access=Access('read', 'authorized'),
    execution=Job(),
    availability=Availability(dependencies=('docx',), extra='office'),
    output=Output(max_chars=300000)
)
def docx_read(ctx: ToolContext, *,
    path: PathArgument,
    offset: Annotated[int, Param('文档单元偏移，从零开始', ge=0)] = 0,
    text_offset: Annotated[int, Param('当前单元内的字符偏移', ge=0)] = 0,
    limit: Annotated[int, Param('本页最多单元数', ge=1, le=1000)] = 100,
    max_chars: Annotated[int, Param('本页正文字符预算', ge=1, le=200000)] = 16000,
    expected_sha256: HashArgument = None,
    section: Annotated[Literal['body', 'paragraphs', 'tables', 'headers', 'footers'], Param('选择正文、段落、表格、页眉或页脚')] = 'body'
) -> DocumentPage:
    """按段落、表格行、页眉或页脚分页读取DOCX；next包含续读参数和源哈希，单元过长时沿text_offset继续。"""
    arguments = {key: value for key, value in locals().items() if key != "ctx" and value is not None}
    from .service import Service
    return Service().execute(ctx, arguments)


TOOL = docx_read
