"""从 XLSX 原件生成指定单元格修改副本并验证的声明入口。"""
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
def xlsx_edit(ctx: ToolContext, *,
    source: PathArgument,
    path: PathArgument,
    cells: Annotated[dict[str, CellValue], Param('Sheet!A1 单元格地址到新值；null 清空单元格')],
    overwrite: Annotated[bool, Param('覆盖已有目标；必须同时提供其 SHA256')] = False,
    expected_sha256: HashArgument = None
) -> DocumentWrite:
    """从 XLSX 原件生成指定单元格修改副本并验证。"""
    arguments = {key: value for key, value in locals().items() if key != "ctx" and value is not None}
    from .service import Service
    return Service().execute(ctx, arguments)


TOOL = xlsx_edit
