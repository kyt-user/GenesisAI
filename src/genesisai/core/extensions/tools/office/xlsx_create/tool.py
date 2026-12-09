"""创建基础 XLSX 并验证工作表和值与公式结构的声明入口。"""
from typing import Annotated

from genesisai.core.tools import Access, Availability, Job, Param, ToolContext, tool
from genesisai.core.extensions.tools.office.contracts import PathArgument, HashArgument
from genesisai.core.extensions.tools.office.contracts import DocumentWrite, CellValue


def prepare(ctx, arguments):
    """冻结实际读写路径与版本，供授权和执行前核对。"""
    from .service import Service
    return Service().prepare(ctx, arguments)


@tool(
    category='office',
    routes=('xlsx',),
    access=Access('write', 'output'),
    execution=Job(),
    prepare=prepare,
    availability=Availability(dependencies=('openpyxl',), extra='office')
)
def xlsx_create(ctx: ToolContext, *,
    path: PathArgument,
    sheets: Annotated[dict[str, list[list[CellValue]]], Param('工作表名到二维行数据；值支持文字、数字、布尔、空值和公式字符串')],
    overwrite: Annotated[bool, Param('覆盖已有目标；必须同时提供其 SHA256')] = False,
    expected_sha256: HashArgument = None
) -> DocumentWrite:
    """创建基础 XLSX 并验证工作表和值与公式结构。"""
    arguments = {key: value for key, value in locals().items() if key != "ctx" and value is not None}
    from .service import Service
    return Service().execute(ctx, arguments)


TOOL = xlsx_create
