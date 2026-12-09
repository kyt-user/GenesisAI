"""编辑操作的单一声明；每个操作只接受自己的字段。"""
from __future__ import annotations
from dataclasses import dataclass
from typing import Annotated, Literal
from genesisai.core.tools import Access, Job, JsonValue, Output, Param, ToolContext, tool
from genesisai.core.tools.base import SchemaValidationError
from genesisai.core.tools.declaration import execute_service, prepare_service, service_arguments
from genesisai.core.extensions.tools.kernel.contracts import EditorResult

PathValue = Annotated[str, Param('实际文件路径；相对路径按操作说明解析', min_length=1, max_length=2000)]
HashValue = Annotated[str, Param('文件 SHA-256', pattern='^[0-9a-fA-F]{64}$')]

@dataclass(frozen=True)
class TextRef:
    """引用完整文本并核对原文件指纹。"""
    path: PathValue
    sha256: HashValue

@dataclass(frozen=True)
class PatchItem:
    """一个补丁目标；正文与文件引用二选一。"""
    path: PathValue
    patch: Annotated[str, Param('带行号的 unified diff；不支持裸 @@', min_length=1, max_length=100000)] | None = None
    patch_ref: TextRef | None = None
    expected_sha256: HashValue | None = None

@dataclass(frozen=True)
class Create:
    """新建文本，默认写入产物目录。"""
    operation: Literal['create']
    path: PathValue
    content: Annotated[str, Param('完整正文，可为空字符串', max_length=100000)] | None = None
    content_ref: TextRef | None = None
    source_refs: list[str] | None = None
    scope: Annotated[Literal['output', 'workspace'], Param('output 写入产物目录；修改项目时显式使用 workspace')] = 'output'

@dataclass(frozen=True)
class Replace:
    """替换工作区文件中的唯一文本。"""
    operation: Literal['replace']
    path: PathValue
    old_text: Annotated[str, Param('待唯一匹配的原文', min_length=1, max_length=100000)] | None = None
    new_text: Annotated[str, Param('新正文，可为空字符串', max_length=100000)] | None = None
    old_text_ref: TextRef | None = None
    new_text_ref: TextRef | None = None
    expected_sha256: HashValue | None = None

@dataclass(frozen=True)
class Patch:
    """单文件或批量补丁，整批预检后再执行。"""
    operation: Literal['patch']
    path: PathValue | None = None
    patch: Annotated[str, Param('带行号的 unified diff，例如 @@ -1,1 +1,1 @@', min_length=1, max_length=100000)] | None = None
    patch_ref: TextRef | None = None
    expected_sha256: HashValue | None = None
    patches: Annotated[list[PatchItem], Param('批量补丁；与所有单文件字段互斥', min_items=1)] | None = None

@dataclass(frozen=True)
class Move:
    """在工作区移动文件。"""
    operation: Literal['move']
    source: PathValue
    destination: PathValue

@dataclass(frozen=True)
class Delete:
    """删除工作区文件并保留变更记录。"""
    operation: Literal['delete']
    path: PathValue

@dataclass(frozen=True)
class Copy:
    """从授权来源复制到产物目录。"""
    operation: Literal['copy']
    source: PathValue
    path: PathValue

@dataclass(frozen=True)
class MakeDirectory:
    """在工作区创建目录。"""
    operation: Literal['mkdir']
    path: PathValue

EditorRequest = Annotated[Create | Replace | Patch | Move | Delete | Copy | MakeDirectory,
                          Param('按 operation 选择操作字段；预览 target 是实际绝对路径', discriminator='operation')]


def validate(bound):
    """create 的 content/content_ref、replace 的 old_text/old_text_ref 和 new_text/new_text_ref、每项 patch/patch_ref 必须二选一；批量 patches 与单文件字段互斥。"""
    request = service_arguments({'request': bound['request']})['request']
    def exactly_one(item, key):
        if (key in item) == (key + '_ref' in item):
            raise SchemaValidationError(f'{key} 与 {key}_ref 必须且只能提供一个')
    operation = request['operation']
    if operation == 'create':
        exactly_one(request, 'content')
    elif operation == 'replace':
        exactly_one(request, 'old_text')
        exactly_one(request, 'new_text')
    elif operation == 'patch':
        if 'patches' in request:
            if any(key in request for key in ('path', 'patch', 'patch_ref', 'expected_sha256')):
                raise SchemaValidationError('patches 与单文件字段互斥')
            for item in request['patches']:
                exactly_one(item, 'patch')
        else:
            if 'path' not in request:
                raise SchemaValidationError('单文件补丁必须提供 path')
            exactly_one(request, 'patch')


def prepare(ctx, args):
    """准备同一次调用的服务，冻结目标、文件指纹和补丁预览。"""
    from .implementation import Implementation
    return prepare_service(ctx, vars(args['request']), Implementation)


def observe(args, payload):
    """保留真实文件变化与验证观察。"""
    from .implementation import Implementation
    return Implementation.observe(args, payload)


@tool(category='kernel', routes=('direct_answer', 'local_files', 'file_management', 'coding', 'revision', 'creative'),
      access=Access('write', 'workspace', mutates_state=True), execution=Job(),
      prepare=prepare, observe=observe, validate=validate, unpack='request', output=Output(max_chars=4000))
def editor(ctx: ToolContext, *, request: EditorRequest) -> EditorResult:
    """新建、唯一文本替换、补丁、移动、删除、复制和创建目录。create 默认写入产物目录，修改项目须显式 scope=workspace；其余操作不接受 scope。replace/patch/delete/move/mkdir 相对工作区，copy 的目标相对产物目录。patch 使用带行号的 unified diff，如 @@ -1,1 +1,1 @@；批量 patches 先预检全批。大正文通过 path/sha256 文件引用传递。"""
    return execute_service(ctx, vars(request))


TOOL = editor
