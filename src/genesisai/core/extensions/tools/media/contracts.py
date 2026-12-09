"""媒体工具声明的固定结果形状与受控的异构元数据。"""
from dataclasses import dataclass
from typing import Literal

from genesisai.core.tools import JsonValue


@dataclass(frozen=True)
class MediaProbe:
    source_ref: str
    sha256: str
    network_used: Literal[False]
    transcription: Literal['not_performed']
    visual_content: Literal['not_analyzed']
    streams: list[dict[str, JsonValue]]
    format: dict[str, JsonValue]
    programs: list[dict[str, JsonValue]] | None = None
    stream_groups: list[dict[str, JsonValue]] | None = None


@dataclass(frozen=True)
class Frame:
    path: str
    sha256: str
    artifact_refs: list[str]
    change_id: str
    format: Literal['png']
    width: int
    height: int
    seconds: float


@dataclass(frozen=True)
class VideoFrames:
    frames: list[Frame]
    source_ref: str
    sha256: str
    next_seconds: float
    network_used: Literal[False]
    visual_content: Literal['not_analyzed']
    hint: str


@dataclass(frozen=True)
class MediaAudio:
    path: str
    sha256: str
    artifact_refs: list[str]
    change_id: str
    format: Literal['wav']
    channels: int
    sample_rate: int
    duration_seconds: float
    source_ref: str
    source_sha256: str
    start_seconds: float
    next_seconds: float
    network_used: Literal[False]
    transcription: Literal['not_performed']


@dataclass(frozen=True)
class Transcript:
    """空音频也保留来源与覆盖；识别信息只在有音频时出现。"""
    items: list[dict[str, JsonValue]]
    next: dict[str, JsonValue] | None
    source_ref: str
    sha256: str
    coverage: dict[str, JsonValue]
    network_used: Literal[False]
    engine: Literal['faster_whisper_cpu_int8'] | None = None
    model_sha256: str | None = None
    language: str | None = None
    language_probability: float | None = None
    limitations: list[str] | None = None
