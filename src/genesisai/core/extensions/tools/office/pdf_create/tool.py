"""创建自动换行和分页的基础文字PDF，不裁切行尾；覆盖须overwrite和expected_sha256的声明入口。"""
from typing import Annotated

from genesisai.core.tools import Access, Availability, Job, Param, ToolContext, tool
from genesisai.core.extensions.tools.office.contracts import PathArgument, HashArgument
from genesisai.core.extensions.tools.office.contracts import DocumentWrite


def prepare(ctx, arguments):
    """冻结实际读写路径与版本，供授权和执行前核对。"""
    from .service import Service
    return Service().prepare(ctx, arguments)


@tool(
    category='office',
    routes=('pdf',),
    access=Access('write', 'output'),
    execution=Job(),
    prepare=prepare,
    availability=Availability(dependencies=('reportlab', 'pypdf'), extra='office')
)
def pdf_create(ctx: ToolContext, *,
    path: PathArgument,
    lines: Annotated[list[str], Param('自动换行与分页的文字行', min_items=1)],
    overwrite: Annotated[bool, Param('覆盖已有目标；必须同时提供其 SHA256')] = False,
    expected_sha256: HashArgument = None
) -> DocumentWrite:
    """创建自动换行和分页的基础文字PDF，不裁切行尾；覆盖须overwrite和expected_sha256。"""
    arguments = {key: value for key, value in locals().items() if key != "ctx" and value is not None}
    from .service import Service
    return Service().execute(ctx, arguments)


TOOL = pdf_create
