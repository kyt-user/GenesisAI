"""章节工具的事实、覆盖、分页与目录返回类型。"""
from dataclasses import dataclass
from typing import Literal

from genesisai.core.tools import JsonValue


@dataclass(frozen=True)
class Chapter:
    number: int | None
    title: str
    words: int
    file: str
    path: str


@dataclass(frozen=True)
class ChapterList:
    chapter_count: int
    total_words: int
    chapters: list[Chapter]
    text: str


@dataclass(frozen=True)
class ChapterRead:
    path: str
    heading: str
    total_chars: int
    line_count: int
    text: str
    truncated: bool
    next_offset: int | None
    encoding: str
    heading_is_preview: Literal[True]


@dataclass(frozen=True)
class Fact:
    entity: str
    attribute: Literal['mention', 'age']
    value: str
    offset: int
    end_offset: int
    evidence: str | None = None
    path: str | None = None
    source_ref: str | None = None
    sha256: str | None = None


@dataclass(frozen=True)
class Paragraph:
    offset: int
    length: int
    text: str
    kind: Literal['heading', 'paragraph_fragment']


@dataclass(frozen=True)
class Coverage:
    start: int
    end: int
    total_chars: int
    end_reached: bool


@dataclass(frozen=True)
class ChapterCoverage:
    total_chars: int
    ranges: list[list[int]]
    covered_chars: int
    complete: bool


@dataclass(frozen=True)
class Difference:
    entity: str
    attribute: str
    evidence: list[Fact]
    assessment: Literal['requires_human_review_or_timeline_context']


@dataclass(frozen=True)
class ChapterOutline:
    path: str
    sha256: str
    source_refs: list[str]
    paragraphs: list[Paragraph]
    facts: list[Fact]
    assessment: Literal['heuristic_candidates_only']
    coverage: Coverage
    next: dict[str, JsonValue] | None


@dataclass(frozen=True)
class ConsistencyCheck(ChapterOutline):
    fact_table: list[Fact]
    total_facts: int
    next_fact_offset: int | None
    chapter_coverage: dict[str, ChapterCoverage]
    potential_differences: list[Difference]
    scope_notice: str
