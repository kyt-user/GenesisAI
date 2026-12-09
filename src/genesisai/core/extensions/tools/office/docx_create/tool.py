"""创建DOCX或以source为基础批量追加；覆盖须overwrite和expected_sha256，保留备份并原子发布的声明入口。"""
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
    routes=('docx',),
    access=Access('write', 'output'),
    execution=Job(),
    prepare=prepare,
    availability=Availability(dependencies=('docx',), extra='office')
)
def docx_create(ctx: ToolContext, *,
    path: PathArgument,
    title: Annotated[str | None, Param('可选文档标题', max_length=300)] = None,
    paragraphs: Annotated[list[str] | None, Param('依次追加的正文段落')] = None,
    table: Annotated[list[list[CellValue]] | None, Param('基础表格行；单元格值转为文字')] = None,
    source: Annotated[str | None, Param('可选原件路径；复制其基础结构后追加', min_length=1, max_length=2000)] = None,
    overwrite: Annotated[bool, Param('覆盖已有目标；必须同时提供其 SHA256')] = False,
    expected_sha256: HashArgument = None
) -> DocumentWrite:
    """创建DOCX或以source为基础批量追加；覆盖须overwrite和expected_sha256，保留备份并原子发布。"""
    arguments = {key: value for key, value in locals().items() if key != "ctx" and value is not None}
    from .service import Service
    return Service().execute(ctx, arguments)


TOOL = docx_create
