"""Native Python PDF exporter backed by ReportLab with CJK support and bookmarks."""

from __future__ import annotations

import io
import os
from pathlib import Path
from xml.sax.saxutils import escape

from lxml import html as lxml_html
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_LEFT
from reportlab.lib.pagesizes import A5
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    BaseDocTemplate,
    Flowable,
    Frame,
    Image,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
)
from reportlab.platypus.tableofcontents import TableOfContents

from novel_scrapers.config import AppConfig
from novel_scrapers.exporters import BaseExporter, select_export_chapters
from novel_scrapers.models import ChapterRecord, ExportResult, NovelRecord

_REGISTERED_FONT_CACHE: dict[str, str] = {}


def _candidate_font_paths(pdf_font_family: str | None) -> list[Path]:
    candidates: list[Path] = []
    if pdf_font_family:
        explicit = Path(pdf_font_family).expanduser()
        if explicit.is_file():
            candidates.append(explicit)

    win_dir = Path(os.environ.get("WINDIR", r"C:\Windows"))
    win_fonts = win_dir / "Fonts"
    font_dirs = [
        win_fonts,
        Path("/mnt/c/Windows/Fonts"),
        Path("/usr/share/fonts"),
        Path("/usr/local/share/fonts"),
        Path.home() / ".local" / "share" / "fonts",
        Path("/System/Library/Fonts"),
    ]
    preferred_names = (
        "msjh.ttc",
        "mingliu.ttc",
        "msyh.ttc",
        "simsun.ttc",
        "NotoSerifCJK-Regular.ttc",
        "NotoSansCJK-Regular.ttc",
        "NotoSerifTC-Regular.otf",
        "NotoSansTC-Regular.otf",
        "PingFang.ttc",
    )
    for directory in font_dirs:
        if not directory.is_dir():
            continue
        for fname in preferred_names:
            direct = directory / fname
            if direct.is_file():
                candidates.append(direct)
        # Also look one or two levels deep in Linux font trees.
        if directory.parts[-1] == "fonts":
            for fname in preferred_names:
                for match in directory.glob(f"**/{fname}"):
                    candidates.append(match)
                    break
    return candidates


def _resolve_cjk_font(language: str, pdf_font_family: str | None) -> str:
    """Register and return a ReportLab font name capable of rendering CJK text."""
    cache_key = f"{language}|{pdf_font_family or ''}"
    cached = _REGISTERED_FONT_CACHE.get(cache_key)
    if cached and cached in pdfmetrics.getRegisteredFontNames():
        return cached

    for font_path in _candidate_font_paths(pdf_font_family):
        font_name = f"NovelCJK_{font_path.stem}"
        try:
            if font_name not in pdfmetrics.getRegisteredFontNames():
                if font_path.suffix.lower() == ".ttc":
                    pdfmetrics.registerFont(TTFont(font_name, str(font_path), subfontIndex=0))
                else:
                    pdfmetrics.registerFont(TTFont(font_name, str(font_path)))
            _REGISTERED_FONT_CACHE[cache_key] = font_name
            return font_name
        except Exception:
            continue

    lang_low = (language or "").lower()
    cid_name = (
        "STSong-Light"
        if any(tag in lang_low for tag in ("hans", "zh-cn", "zh_cn"))
        else "MSung-Light"
    )
    if cid_name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(UnicodeCIDFont(cid_name))
    _REGISTERED_FONT_CACHE[cache_key] = cid_name
    return cid_name


class _NovelPdfDocTemplate(BaseDocTemplate):
    """DocTemplate that automatically registers PDF outline bookmarks and TOC entries."""

    def afterFlowable(self, flowable: Flowable) -> None:
        toc_meta = getattr(flowable, "_toc_meta", None)
        if not toc_meta:
            return
        level, title, key = toc_meta
        self.canv.bookmarkPage(key)
        self.canv.addOutlineEntry(title, key, level=level, closed=False)
        self.notify("TOCEntry", (level, title, self.page, key))


class _BookmarkFlowable(Flowable):
    """Zero-size flowable that registers a PDF outline bookmark at its current page."""

    def __init__(self, key: str, title: str, level: int = 0) -> None:
        super().__init__()
        self.key = key
        self.title = title
        self.level = level
        self.width = 0
        self.height = 0

    def draw(self) -> None:
        self.canv.bookmarkPage(self.key)
        self.canv.addOutlineEntry(self.title, self.key, level=self.level, closed=False)


def _chapter_paragraphs(chapter: ChapterRecord) -> list[str]:
    if chapter.content_text:
        return [p.strip() for p in chapter.content_text.split("\n\n") if p.strip()]
    if chapter.content_html:
        doc = lxml_html.fromstring(f"<div>{chapter.content_html}</div>")
        return [
            " ".join(p.text_content().split())
            for p in doc.cssselect("p")
            if p.text_content().strip()
        ]
    return []


def _draw_page_number(canvas: object, doc: object) -> None:
    page_num = canvas.getPageNumber()  # type: ignore[attr-defined]
    if page_num <= 1:
        return
    width, _ = A5
    canvas.saveState()  # type: ignore[attr-defined]
    canvas.setFont("Helvetica", 8)  # type: ignore[attr-defined]
    canvas.drawCentredString(width / 2.0, 18, str(page_num))  # type: ignore[attr-defined]
    canvas.restoreState()  # type: ignore[attr-defined]


class PdfExporter(BaseExporter):
    """Native Python PDF exporter using ReportLab (A5 e-reader layout + bookmarks)."""

    format_name = "pdf"
    extension = "pdf"

    def __init__(self, config: AppConfig | None = None) -> None:
        self.config = config

    def export(
        self,
        novel: NovelRecord,
        output_path: Path,
        *,
        chapter_indices: set[int] | None = None,
    ) -> ExportResult:
        chapters = select_export_chapters(novel, chapter_indices)
        output_path.parent.mkdir(parents=True, exist_ok=True)

        font_pref = self.config.pdf_font_family if self.config else None
        font_name = _resolve_cjk_font(novel.language, font_pref)

        title_style = ParagraphStyle(
            "NovelTitle",
            fontName=font_name,
            fontSize=18,
            leading=24,
            alignment=TA_CENTER,
            spaceAfter=10,
            wordWrap="CJK",
        )
        meta_style = ParagraphStyle(
            "NovelMeta",
            fontName=font_name,
            fontSize=10,
            leading=15,
            alignment=TA_CENTER,
            spaceAfter=4,
            wordWrap="CJK",
        )
        desc_style = ParagraphStyle(
            "NovelDesc",
            fontName=font_name,
            fontSize=9.5,
            leading=15,
            alignment=TA_LEFT,
            spaceAfter=5,
            wordWrap="CJK",
        )
        volume_style = ParagraphStyle(
            "VolumeHeading",
            fontName=font_name,
            fontSize=15,
            leading=21,
            alignment=TA_CENTER,
            spaceBefore=12,
            spaceAfter=12,
            wordWrap="CJK",
        )
        chapter_style = ParagraphStyle(
            "ChapterTitle",
            fontName=font_name,
            fontSize=13,
            leading=19,
            alignment=TA_LEFT,
            spaceAfter=12,
            keepWithNext=True,
            wordWrap="CJK",
        )
        body_style = ParagraphStyle(
            "BodyTextCJK",
            fontName=font_name,
            fontSize=10.5,
            leading=17.5,
            alignment=TA_JUSTIFY,
            firstLineIndent=21,
            spaceAfter=5,
            wordWrap="CJK",
        )

        story: list[Flowable] = []
        story.append(_BookmarkFlowable("titlepage", novel.title, level=0))

        if novel.cover_bytes:
            try:
                img = Image(io.BytesIO(novel.cover_bytes))
                max_w = A5[0] - 96
                max_h = A5[1] * 0.45
                scale = min(max_w / max(1, img.drawWidth), max_h / max(1, img.drawHeight), 1.0)
                img.drawWidth *= scale
                img.drawHeight *= scale
                img.hAlign = "CENTER"
                story.append(img)
                story.append(Spacer(1, 12))
            except Exception:
                pass

        story.append(Paragraph(escape(novel.title), title_style))
        if novel.author:
            story.append(Paragraph(escape(f"作者：{novel.author}"), meta_style))
        if novel.status:
            story.append(Paragraph(escape(f"狀態：{novel.status}"), meta_style))
        if novel.tags:
            story.append(Paragraph(escape(f"類型：{' / '.join(novel.tags)}"), meta_style))

        if novel.description:
            story.append(Spacer(1, 10))
            for line in novel.description.splitlines():
                stripped = line.strip()
                if stripped:
                    story.append(Paragraph(escape(stripped), desc_style))

        # Visible clickable Table of Contents right after the title page.
        toc_heading_style = ParagraphStyle(
            "TocHeading",
            fontName=font_name,
            fontSize=14,
            leading=20,
            alignment=TA_LEFT,
            spaceAfter=10,
            wordWrap="CJK",
        )
        toc_level0 = ParagraphStyle(
            "TocLevel0",
            fontName=font_name,
            fontSize=10,
            leading=14,
            leftIndent=0,
            firstLineIndent=0,
            spaceBefore=2,
            wordWrap="CJK",
        )
        toc_level1 = ParagraphStyle(
            "TocLevel1",
            fontName=font_name,
            fontSize=9.5,
            leading=13.5,
            leftIndent=14,
            firstLineIndent=0,
            spaceBefore=1,
            wordWrap="CJK",
        )
        toc = TableOfContents(dotsMinLevel=0)
        toc.levelStyles = [toc_level0, toc_level1]

        story.append(PageBreak())
        story.append(_BookmarkFlowable("toc", "目錄", level=0))
        story.append(Paragraph("目錄", toc_heading_style))
        story.append(toc)

        current_volume: str | None = None
        for ch in chapters:
            story.append(PageBreak())
            vol = ch.volume.strip() if ch.volume else None
            if vol and vol != current_volume:
                current_volume = vol
                vol_key = f"vol_{ch.index}"
                vol_para = Paragraph(escape(vol), volume_style)
                vol_para._toc_meta = (0, vol, vol_key)  # type: ignore[attr-defined]
                story.append(vol_para)

            ch_level = 1 if current_volume else 0
            ch_para = Paragraph(escape(ch.title), chapter_style)
            ch_para._toc_meta = (ch_level, ch.title, f"ch_{ch.index}")  # type: ignore[attr-defined]
            story.append(ch_para)

            for para in _chapter_paragraphs(ch):
                story.append(Paragraph(escape(para), body_style))

        margin = 36
        doc = _NovelPdfDocTemplate(
            str(output_path),
            pagesize=A5,
            leftMargin=margin,
            rightMargin=margin,
            topMargin=margin,
            bottomMargin=margin,
            title=novel.title,
            author=novel.author or "",
        )
        frame = Frame(
            margin,
            margin,
            A5[0] - 2 * margin,
            A5[1] - 2 * margin,
            id="main_frame",
        )
        doc.addPageTemplates(
            [PageTemplate(id="main", frames=[frame], onPage=_draw_page_number)]
        )
        doc.multiBuild(story)

        return ExportResult(format="pdf", path=output_path, backend="native")
