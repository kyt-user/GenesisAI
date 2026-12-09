"""按全文文字替换DOCX的段落/表格/页眉页脚；覆盖须overwrite和expected_sha256；复杂run样式可能归一化的声明入口。"""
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
    routes=('docx',),
    access=Access('write', 'output'),
    execution=Job(),
    prepare=prepare,
    availability=Availability(dependencies=('docx',), extra='office')
)
def docx_edit(ctx: ToolContext, *,
    source: PathArgument,
    path: PathArgument,
    find: Annotated[str, Param('待精确替换的非空文字', min_length=1)],
    replace: Annotated[str, Param('替换后的文字，允许为空')],
    overwrite: Annotated[bool, Param('覆盖已有目标；必须同时提供其 SHA256')] = False,
    expected_sha256: HashArgument = None
) -> DocumentWrite:
    """按全文文字替换DOCX的段落/表格/页眉页脚；覆盖须overwrite和expected_sha256；复杂run样式可能归一化。"""
    arguments = {key: value for key, value in locals().items() if key != "ctx" and value is not None}
    from .service import Service
    return Service().execute(ctx, arguments)


TOOL = docx_edit
