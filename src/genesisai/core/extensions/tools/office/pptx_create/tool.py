"""创建PPTX或以source为基础追加幻灯片；覆盖须overwrite和expected_sha256；只生成基础标题项目符号版式的声明入口。"""
from typing import Annotated

from genesisai.core.tools import Access, Availability, Job, Param, ToolContext, tool
from genesisai.core.extensions.tools.office.contracts import PathArgument, HashArgument
from genesisai.core.extensions.tools.office.contracts import DocumentWrite, Slide


def prepare(ctx, arguments):
    """冻结实际读写路径与版本，供授权和执行前核对。"""
    from .service import Service
    return Service().prepare(ctx, arguments)


@tool(
    category='office',
    routes=('pptx',),
    access=Access('write', 'output'),
    execution=Job(),
    prepare=prepare,
    availability=Availability(dependencies=('pptx',), extra='office')
)
def pptx_create(ctx: ToolContext, *,
    path: PathArgument,
    slides: Annotated[list[Slide], Param('基础标题与项目符号幻灯片', min_items=1)],
    source: Annotated[str | None, Param('可选原件路径；复制其基础结构后追加', min_length=1, max_length=2000)] = None,
    overwrite: Annotated[bool, Param('覆盖已有目标；必须同时提供其 SHA256')] = False,
    expected_sha256: HashArgument = None
) -> DocumentWrite:
    """创建PPTX或以source为基础追加幻灯片；覆盖须overwrite和expected_sha256；只生成基础标题项目符号版式。"""
    arguments = {key: value for key, value in locals().items() if key != "ctx" and value is not None}
    from .service import Service
    arguments["slides"] = [{"title": slide.title, "bullets": slide.bullets or []} for slide in slides]
    return Service().execute(ctx, arguments)


TOOL = pptx_create
