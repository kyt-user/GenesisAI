"""文档工具共用的输入值与结构化结果；声明在各工具入口编译。"""
from dataclasses import dataclass
from typing import Annotated, Literal

from genesisai.core.tools import JsonValue, Param

CellValue = str | int | float | bool | None
PathArgument = Annotated[str, Param('本地文件路径；写入相对路径以输出目录为基准', min_length=1, max_length=2000)]
HashArgument = Annotated[str | None, Param('已观察到的 SHA256；用于拒绝读取或覆盖变化后的版本', min_length=64, max_length=64)]


@dataclass(frozen=True)
class Slide:
    """基础标题与项目符号；不接受未声明版式字段。"""
    title: Annotated[str, Param('幻灯片标题')]
    bullets: Annotated[list[str] | None, Param('项目符号正文；省略时为空')] = None


@dataclass(frozen=True)
class DocumentWrite:
    path: str
    artifact_refs: list[str]
    format: Literal['docx', 'xlsx', 'pptx', 'pdf']
    sha256: str
    verified: Literal[True]
    verification: Literal['structural_reopen']
    rendering: Literal['not_available']
    limitations: list[str]
    change_id: str
    before_sha256: str | None
    source_ref: str | None = None
    replacements: int | None = None


@dataclass(frozen=True)
class DocumentPage:
    """保留具体文档单元元数据，固定分页、来源与能力边界字段。"""
    items: list[dict[str, JsonValue]]
    next: dict[str, JsonValue] | None
    coverage: dict[str, JsonValue]
    source_ref: str
    sha256: str
    format: Literal['docx', 'xlsx', 'pptx', 'pdf']
    rendering: Literal['not_available']
    ocr: Literal['not_available']
    formulas_not_recalculated: bool
    complex_features: list[str] | None = None


@dataclass(frozen=True)
class OcrPage:
    items: list[dict[str, JsonValue]]
    next: dict[str, JsonValue] | None
    coverage: dict[str, JsonValue]
    source_ref: str
    sha256: str
    engine: Literal['rapidocr_onnxruntime_cpu']
    model: str
    network_used: Literal[False]
    limitations: list[str]
