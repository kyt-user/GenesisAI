"""分页列出全部工作表；指定sheet和range读取单元格，view可查formulas/styles/merges；next用于续页，公式未重算的声明入口。"""
from typing import Annotated, Literal

from genesisai.core.tools import Access, Availability, Job, Output, Param, ToolContext, tool
from genesisai.core.extensions.tools.office.contracts import PathArgument, HashArgument
from genesisai.core.extensions.tools.office.contracts import DocumentPage


@tool(
    category='office',
    routes=('xlsx',),
    access=Access('read', 'authorized'),
    execution=Job(),
    availability=Availability(dependencies=('openpyxl',), extra='office'),
    output=Output(max_chars=300000)
)
def xlsx_read(ctx: ToolContext, *,
    path: PathArgument,
    offset: Annotated[int, Param('文档单元偏移，从零开始', ge=0)] = 0,
    text_offset: Annotated[int, Param('当前单元内的字符偏移', ge=0)] = 0,
    limit: Annotated[int, Param('本页最多单元数', ge=1, le=1000)] = 100,
    max_chars: Annotated[int, Param('本页正文字符预算', ge=1, le=200000)] = 16000,
    expected_sha256: HashArgument = None,
    sheet: Annotated[str | None, Param('工作表名称；省略时列出工作表', min_length=1)] = None,
    range: Annotated[str | None, Param('A1 单元格矩形范围', min_length=1)] = None,
    view: Annotated[Literal['cells', 'formulas', 'styles', 'merges'], Param('选择单元格、公式、样式或合并范围')] = 'cells'
) -> DocumentPage:
    """分页列出全部工作表；指定sheet和range读取单元格，view可查formulas/styles/merges；next用于续页，公式未重算。"""
    arguments = {key: value for key, value in locals().items() if key != "ctx" and value is not None}
    from .service import Service
    return Service().execute(ctx, arguments)


TOOL = xlsx_read
