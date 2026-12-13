"""Plugin-based web novel scraper and e-reader exporter."""

from novel_scrapers.base import BaseScraper
from novel_scrapers.models import (
    ChapterContent,
    ChapterRecord,
    ChapterRef,
    ExportResult,
    NovelInfo,
    NovelRecord,
)

__all__ = [
    "BaseScraper",
    "ChapterContent",
    "ChapterRecord",
    "ChapterRef",
    "ExportResult",
    "NovelInfo",
    "NovelRecord",
]
__version__ = "0.1.0"
