"""本地 RapidOCR 识别授权扫描 PDF；按页和页内字符分页，next 绑定源哈希；无需云服务，模型缺失明确报错，识别结果需核对原页的声明入口。"""
from typing import Annotated

from genesisai.core.tools import Access, Availability, Job, Output, Param, ToolContext, tool
from genesisai.core.extensions.tools.office.contracts import HashArgument
from genesisai.core.extensions.tools.office.contracts import OcrPage
from genesisai.shared.security import ToolError


def validate(arguments):
    """path 与 source_ref 必须且只能提供一个。"""
    if (arguments["path"] is None) == (arguments["source_ref"] is None):
        raise ToolError("validation_error", "path 与 source_ref 必须且只能指定一个")


@tool(
    category='office',
    routes=('pdf', 'ocr', '扫描件'),
    access=Access('read', 'authorized'),
    execution=Job(),
    validate=validate,
    availability=Availability(dependencies=('pypdf', 'pypdfium2', 'rapidocr', 'onnxruntime'), extra='ocr'),
    output=Output(max_chars=300000)
)
def pdf_ocr(ctx: ToolContext, *,
    path: Annotated[str | None, Param('本地 PDF 路径；与 source_ref 二选一', min_length=1, max_length=2000)] = None,
    source_ref: Annotated[str | None, Param('已下载 PDF 的来源引用；与 path 二选一', pattern='^src_[a-f0-9]+$')] = None,
    offset: Annotated[int, Param('PDF 页码偏移，从零开始', ge=0)] = 0,
    text_offset: Annotated[int, Param('当前 OCR 页内的字符偏移', ge=0)] = 0,
    limit: Annotated[int, Param('本次最多识别页数', ge=1, le=10)] = 1,
    dpi: Annotated[int, Param('渲染 DPI，仍受像素预算限制', ge=72, le=300)] = 150,
    max_chars: Annotated[int, Param('本页正文字符预算', ge=1, le=200000)] = 16000,
    expected_sha256: HashArgument = None
) -> OcrPage:
    """本地 RapidOCR 识别授权扫描 PDF；按页和页内字符分页，next 绑定源哈希；无需云服务，模型缺失明确报错，识别结果需核对原页。"""
    arguments = {key: value for key, value in locals().items() if key != "ctx" and value is not None}
    from .service import Service
    return Service().execute(ctx, arguments)


TOOL = pdf_ocr
