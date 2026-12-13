"""E-book exporters package (EPUB native + Calibre/native PRC, PDF, MOBI, AZW3)."""

from __future__ import annotations

import contextlib
import re
import tempfile
from abc import ABC, abstractmethod
from collections.abc import Sequence
from pathlib import Path

from novel_scrapers.config import AppConfig
from novel_scrapers.models import ChapterRecord, ExportResult, NovelRecord

_ILLEGAL_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


class ExporterUnavailableError(RuntimeError):
    """Raised when a requested export format requires an external tool not installed."""


def sanitize_filename(name: str, fallback: str = "novel", max_len: int = 120) -> str:
    """Sanitize a string into a safe Windows/POSIX filename stem."""
    cleaned = _ILLEGAL_FILENAME_RE.sub("_", name).strip(" .")
    cleaned = re.sub(r"\s+", " ", cleaned)
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(" .")
    if not cleaned:
        return fallback
    base_upper = cleaned.split(".")[0].upper()
    if base_upper in _WINDOWS_RESERVED_NAMES:
        cleaned = f"_{cleaned}"
    return cleaned


def build_output_path(novel: NovelRecord, output_dir: Path, ext: str) -> Path:
    """Build '<Title> - <Author>.<ext>' (or '<Title>.<ext>' if no author) inside output_dir."""
    title_part = sanitize_filename(
        novel.title, fallback=novel.novel_key.replace(":", "_"), max_len=120
    )
    author_part = (
        sanitize_filename(novel.author, fallback="", max_len=60)
        if novel.author.strip()
        else ""
    )
    stem = f"{title_part} - {author_part}" if author_part else title_part
    clean_ext = ext.lstrip(".").lower()
    return output_dir / f"{stem}.{clean_ext}"


def select_export_chapters(
    novel: NovelRecord,
    chapter_indices: set[int] | None = None,
) -> list[ChapterRecord]:
    """Return ordered fetched chapters matching chapter_indices (or all fetched chapters)."""
    selected = [
        ch
        for ch in novel.chapters
        if ch.is_fetched and (chapter_indices is None or ch.index in chapter_indices)
    ]
    if not selected:
        raise ValueError(
            f"Novel '{novel.title}' has no cached chapter content matching the selection to export."
        )
    return selected


class BaseExporter(ABC):
    """Abstract base class for e-book format exporters."""

    format_name: str = ""
    extension: str = ""

    @abstractmethod
    def export(
        self,
        novel: NovelRecord,
        output_path: Path,
        *,
        chapter_indices: set[int] | None = None,
    ) -> ExportResult:
        """Write an e-book file to output_path."""


def _export_native_fallback(
    novel: NovelRecord,
    fmt: str,
    target_path: Path,
    config: AppConfig,
    chapter_indices: set[int] | None,
) -> ExportResult:
    from novel_scrapers.exporters.calibre import CalibreExporter
    from novel_scrapers.exporters.pdf import PdfExporter
    from novel_scrapers.exporters.prc import PrcExporter

    if fmt == "pdf":
        return PdfExporter(config=config).export(
            novel, target_path, chapter_indices=chapter_indices
        )
    if fmt in {"prc", "mobi"}:
        return PrcExporter(format_name=fmt).export(
            novel, target_path, chapter_indices=chapter_indices
        )
    # AZW3 (KF8) has no native Python writer; let CalibreExporter raise a clear error.
    return CalibreExporter(format_name=fmt, config=config).export(
        novel, target_path, chapter_indices=chapter_indices
    )


def export_novel(
    novel: NovelRecord,
    formats: Sequence[str],
    output_dir: Path,
    config: AppConfig,
    *,
    chapter_indices: set[int] | None = None,
) -> list[ExportResult]:
    """Export a cached novel into one or more e-reader formats.

    Uses Calibre's ``ebook-convert`` for PRC/PDF/MOBI/AZW3 when installed, and
    automatically falls back to native Python exporters for PDF, PRC, and MOBI
    when Calibre is not found.
    """
    from novel_scrapers.exporters.calibre import CalibreExporter, find_calibre
    from novel_scrapers.exporters.epub import EpubExporter

    norm_formats: list[str] = []
    for fmt in formats:
        f = fmt.strip().lower().lstrip(".")
        if f and f not in norm_formats:
            norm_formats.append(f)

    if not norm_formats:
        norm_formats = ["epub"]

    supported = {"epub", "prc", "pdf", "mobi", "azw3"}
    unknown = [f for f in norm_formats if f not in supported]
    if unknown:
        raise ValueError(
            f"Unsupported export format(s): {', '.join(unknown)}. "
            f"Supported: {', '.join(sorted(supported))}"
        )

    output_dir.mkdir(parents=True, exist_ok=True)
    epub_exporter = EpubExporter()
    results: list[ExportResult] = []
    other_formats = [f for f in norm_formats if f != "epub"]
    calibre_available = bool(other_formats) and find_calibre(config) is not None

    with contextlib.ExitStack() as stack:
        epub_source: Path | None = None
        if "epub" in norm_formats:
            epub_source = build_output_path(novel, output_dir, "epub")
            results.append(
                epub_exporter.export(novel, epub_source, chapter_indices=chapter_indices)
            )
        elif other_formats and calibre_available:
            tmp_dir = stack.enter_context(
                tempfile.TemporaryDirectory(prefix="novel_scrapers_epub_")
            )
            epub_source = Path(tmp_dir) / "source.epub"
            epub_exporter.export(novel, epub_source, chapter_indices=chapter_indices)

        for fmt in other_formats:
            target_path = build_output_path(novel, output_dir, fmt)
            if calibre_available and epub_source is not None:
                calibre = CalibreExporter(format_name=fmt, config=config)
                results.append(calibre.convert_from_epub(epub_source, target_path))
            else:
                results.append(
                    _export_native_fallback(novel, fmt, target_path, config, chapter_indices)
                )

    return results
