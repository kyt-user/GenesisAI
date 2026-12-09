"""编辑、文件读取与作业工具的固定返回契约。"""
from dataclasses import dataclass
from typing import Literal

from genesisai.core.tools import JsonValue
from genesisai.core.tools.observations import Observation


@dataclass(frozen=True)
class HtmlValidation:
    framework: Literal['frontend_static']
    file: str
    errors: list[str]
    passed: bool


@dataclass(frozen=True)
class EditorCreated:
    path: str
    created: Literal[True]
    kind: Literal['source', 'report']
    validation: HtmlValidation | None
    source_refs: list[str]
    artifact_refs: list[str]
    requires_verification: Literal[False] | None = None


@dataclass(frozen=True)
class EditorPatch:
    path: str
    before_sha256: str
    after_sha256: str
    change_id: str | None
    backup: str | None = None


@dataclass(frozen=True)
class EditorBatch:
    applied: list[EditorPatch]


@dataclass(frozen=True)
class EditorBatchIncomplete:
    applied: list[EditorPatch]
    failed_path: str
    unattempted: list[str]


@dataclass(frozen=True)
class EditorMoved:
    source: str
    destination: str
    sha256: str | None
    change_id: str


@dataclass(frozen=True)
class EditorDeleted:
    path: str
    deleted: Literal[True]
    change_id: str


@dataclass(frozen=True)
class EditorCopied:
    path: str
    artifact_refs: list[str]


@dataclass(frozen=True)
class EditorDirectory:
    path: str
    created: Literal[True]
    change_id: str


EditorResult = (EditorCreated | EditorPatch | EditorBatch | EditorBatchIncomplete |
                EditorMoved | EditorDeleted | EditorCopied | EditorDirectory)


@dataclass(frozen=True)
class ReadRequest:
    path: str
    line_start: int | None = None
    line_end: int | None = None
    offset: int | None = None
    limit: int | None = None


@dataclass(frozen=True)
class TextFilePage:
    path: str
    text: str
    sha256: str
    encoding: Literal['utf-8', 'utf-8-sig', 'gb18030']
    bom: bool
    newline: Literal['LF', 'CRLF', 'CR']
    total_chars: int
    total_lines: int
    next_offset: int | None
    truncated: bool
    offset: int | None = None
    line_start: int | None = None
    line_end: int | None = None


@dataclass(frozen=True)
class OfficeTextPage:
    path: str
    text: str
    sha256: str
    offset: int
    total_chars: int
    coverage: Literal['all_document_text_units']
    rendering: Literal['not_available']
    ocr: Literal['not_available']
    next_offset: int | None
    truncated: bool


@dataclass(frozen=True)
class ReadFilesPage:
    files: list[TextFilePage | OfficeTextPage]
    source_refs: list[str]
    truncated: bool
    remaining_requests: list[ReadRequest]


@dataclass(frozen=True)
class ReadFilesMissing:
    files: list[TextFilePage | OfficeTextPage]
    source_refs: list[str]
    failed_index: int
    failed_request: ReadRequest
    unattempted: list[ReadRequest]
    remaining_requests: list[ReadRequest]


ReadFilesResult = ReadFilesPage | ReadFilesMissing

JobState = Literal['queued', 'running', 'stopping', 'succeeded', 'failed', 'stopped',
                   'timed_out', 'resource_exhausted', 'unknown']
JobKind = Literal['command', 'external_tool', 'mcp_request', 'capability_test', 'capability_try', 'builtin_tool']


@dataclass(frozen=True)
class JobInteraction:
    mode: Literal['pipe', 'pty']
    rows: int | None = None
    columns: int | None = None


@dataclass(frozen=True)
class CommandSummary:
    passed: int
    failed: int
    errors: int
    skipped: int


@dataclass(frozen=True)
class DecodingWarning:
    stream: Literal['stdout', 'stderr', 'pty']
    encoding: str
    invalid_chunks: int
    sensitive_output_hidden: bool
    message: str
    first_invalid_bytes_hex: str | None = None


@dataclass(frozen=True)
class OriginCall:
    id: str
    name: str
    arguments: str


@dataclass(frozen=True, kw_only=True)
class JobStatus:
    """所有作业共享的持久状态；不同执行种类只补充已定义字段。"""
    job_id: str
    kind: JobKind
    authorization_id: str | None
    state_root: str
    session_id: str
    started: float
    heartbeat: float
    status: JobState
    exit_code: int | None
    timeout_seconds: float | None
    task_id: str | None
    run_id: str | None
    output_ref: str
    offset_unit: Literal['utf8_bytes']
    cwd: str | None = None
    command: list[str] | None = None
    framework: str | None = None
    interaction: JobInteraction | None = None
    control_ready: bool | None = None
    write_paths: list[str] | None = None
    verification: Literal['build', 'static'] | None = None
    output_encoding: str | None = None
    origin_call: OriginCall | None = None
    side_effect: bool | None = None
    host_pid: int | None = None
    process_id: int | None = None
    execution_started: float | None = None
    finished: float | None = None
    waiting_for: Literal['conflicting_write'] | None = None
    log_bytes: int | None = None
    error: str | None = None
    code: str | None = None
    retryable: bool | None = None
    executed: bool | None = None
    result_ref: str | None = None
    authorization_failure: str | None = None
    heartbeat_stale: bool | None = None
    decoding_warnings: list[DecodingWarning] | None = None
    passed: bool | None = None
    summary: CommandSummary | None = None


@dataclass(frozen=True)
class OutputReference:
    path: str
    size: int
    offset_unit: Literal['utf8_bytes']


@dataclass(frozen=True)
class ReadJobContinuation:
    tool: Literal['read_job']
    arguments: dict[str, JsonValue]


@dataclass(frozen=True, kw_only=True)
class CommandResult(JobStatus):
    elapsed_ms: int
    truncated: bool
    output_refs: dict[str, OutputReference]
    stdout: str
    stderr: str
    failure_tail: str | None = None
    read_result: ReadJobContinuation | None = None
    selected_automatically: bool | None = None
    detection_reason: str | None = None
    python_project: dict[str, JsonValue] | None = None


RunCommandsResult = JobStatus | CommandResult


@dataclass(frozen=True, kw_only=True)
class JobOutput(JobStatus):
    """日志分页保持固定形状；业务结果、进度和外部错误详情属于动态 JSON 边界。"""
    text: str
    next_offset: int
    more: bool
    output_bytes: int
    read_result: ReadJobContinuation | None = None
    failure_tail: str | None = None
    progress: dict[str, JsonValue] | None = None
    result: JsonValue = None
    tool_observations: list[Observation] | None = None
    operation_error: dict[str, JsonValue] | None = None
    source_refs: list[str] | None = None
    artifact_refs: list[str] | None = None
    verification_current: bool | None = None
    logs: dict[str, str] | None = None
    logs_available: bool | None = None


@dataclass(frozen=True)
class JobList:
    jobs: list[JobStatus]
    total: int
    next_offset: int
    more: bool


@dataclass(frozen=True)
class InputReceipt:
    input_id: str
    job_id: str
    digest: str
    action: Literal['write', 'close', 'resize']
    bytes: int
    status: Literal['prepared', 'ready', 'accepted', 'sending', 'sent', 'not_sent', 'rejected', 'unknown']
    created: float
    completed: float | None = None
    code: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class JobInputReceipt:
    job_id: str
    input: InputReceipt
    job_status: JobState


ReadJobResult = JobOutput | JobList | JobInputReceipt
