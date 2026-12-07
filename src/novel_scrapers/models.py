"""Core data models for novels, chapters, and export results."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass(slots=True)
class ChapterRef:
    """Reference to a chapter discovered on a novel's table of contents."""

    index: int
    chapter_id: str
    title: str
    url: str
    volume: str | None = None


@dataclass(slots=True)
class ChapterContent:
    """Parsed content of a single chapter page."""

    title: str
    paragraphs: list[str]
    html: str = ""
    next_page_url: str | None = None


@dataclass(slots=True)
class NovelInfo:
    """Metadata and TOC extracted from a novel's index page."""

    site_id: str
    site_novel_id: str
    source_url: str
    title: str
    author: str = ""
    description: str = ""
    language: str = "zh-Hant"
    status: str = ""
    tags: list[str] = field(default_factory=list)
    cover_url: str | None = None
    chapters: list[ChapterRef] = field(default_factory=list)


@dataclass(slots=True)
class ChapterRecord:
    """Persisted chapter metadata and optional cached content."""

    index: int
    chapter_id: str
    title: str
    url: str
    volume: str | None
    content_html: str | None
    content_text: str | None
    fetched_at: str | None

    @property
    def is_fetched(self) -> bool:
        """Return True when chapter body content has been cached."""
        return bool(self.content_html)


@dataclass(slots=True)
class NovelRecord:
    """Persisted novel record including cached cover and chapters."""

    novel_key: str
    site_id: str
    site_novel_id: str
    source_url: str
    title: str
    author: str
    description: str
    language: str
    status: str
    tags: list[str]
    cover_url: str | None
    cover_bytes: bytes | None
    cover_mime: str | None
    chapters: list[ChapterRecord]
    created_at: str
    updated_at: str


@dataclass(slots=True)
class ExportResult:
    """Result of exporting a novel to an e-book file."""

    format: str
    path: Path
    backend: str = "native"
