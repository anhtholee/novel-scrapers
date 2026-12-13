"""Tests for EPUB3 generation and Calibre exporter wrapper."""

from __future__ import annotations

import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from novel_scrapers.config import load_config
from novel_scrapers.exporters import (
    ExporterUnavailableError,
    build_output_path,
    export_novel,
    sanitize_filename,
)
from novel_scrapers.models import ChapterRecord, NovelRecord


def _sample_novel() -> NovelRecord:
    # Minimal valid 1x1 PNG bytes
    tiny_png = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc```\x00\x00"
        b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    return NovelRecord(
        novel_key="xbanxia:255694",
        site_id="xbanxia",
        site_novel_id="255694",
        source_url="https://www.xbanxia.cc/books/255694.html",
        title="穿進賽博游戲後:測試/書名",
        author="桉柏",
        description="第一行簡介\n第二行簡介",
        language="zh-Hant",
        status="完本",
        tags=["穿越重生"],
        cover_url="https://image.xbanxia.cc/test.png",
        cover_bytes=tiny_png,
        cover_mime="image/png",
        chapters=[
            ChapterRecord(
                index=1,
                chapter_id="43355892",
                title="第1章 無光之海01",
                url="https://www.xbanxia.cc/books/255694/43355892.html",
                volume="正文",
                content_html="<p>第一段測試內容 &amp; 符號。</p><p>第二段。</p>",
                content_text="第一段測試內容 & 符號。\n\n第二段。",
                fetched_at="2026-12-05T00:00:00+00:00",
            ),
            ChapterRecord(
                index=2,
                chapter_id="43355900",
                title="第2章 無光之海02",
                url="https://www.xbanxia.cc/books/255694/43355900.html",
                volume="正文",
                content_html=None,
                content_text=None,
                fetched_at=None,
            ),
        ],
        created_at="2026-12-05T00:00:00+00:00",
        updated_at="2026-12-05T00:00:00+00:00",
    )


def test_build_output_path_sanitizes_windows_chars(tmp_path: Path) -> None:
    novel = _sample_novel()
    out = build_output_path(novel, tmp_path, "epub")
    assert out.name == "穿進賽博游戲後_測試_書名 - 桉柏.epub"
    assert sanitize_filename("CON") == "_CON"
    assert sanitize_filename("nul.txt") == "_nul.txt"
    assert len(sanitize_filename("a" * 200)) == 120


def test_epub_export_structure_and_valid_xml(tmp_path: Path) -> None:
    novel = _sample_novel()
    cfg = load_config(tmp_path / "missing.toml")
    results = export_novel(novel, ["epub"], tmp_path, cfg)
    assert len(results) == 1
    epub_path = results[0].path
    assert epub_path.is_file()

    with zipfile.ZipFile(epub_path, "r") as zf:
        infos = zf.infolist()
        assert infos[0].filename == "mimetype"
        assert infos[0].compress_type == zipfile.ZIP_STORED
        assert zf.read("mimetype") == b"application/epub+zip"

        names = set(zf.namelist())
        assert {
            "META-INF/container.xml",
            "OEBPS/content.opf",
            "OEBPS/nav.xhtml",
            "OEBPS/toc.ncx",
            "OEBPS/titlepage.xhtml",
            "OEBPS/styles/main.css",
            "OEBPS/images/cover.png",
            "OEBPS/chapters/ch_00001.xhtml",
        } <= names
        # Unfetched chapter 2 must not be emitted.
        assert "OEBPS/chapters/ch_00002.xhtml" not in names

        for xml_name in (
            "META-INF/container.xml",
            "OEBPS/content.opf",
            "OEBPS/nav.xhtml",
            "OEBPS/toc.ncx",
            "OEBPS/titlepage.xhtml",
            "OEBPS/chapters/ch_00001.xhtml",
        ):
            ET.fromstring(zf.read(xml_name))

        ch_html = zf.read("OEBPS/chapters/ch_00001.xhtml").decode("utf-8")
        assert "第一段測試內容 &amp; 符號。" in ch_html

        # Verify TOC (nav.xhtml) is in spine right after titlepage even for 1 chapter.
        opf_root = ET.fromstring(zf.read("OEBPS/content.opf"))
        ns = {"opf": "http://www.idpf.org/2007/opf"}
        spine_ids = [
            el.get("idref") for el in opf_root.findall("opf:spine/opf:itemref", ns)
        ]
        assert spine_ids == ["titlepage", "nav", "ch_00001"]
        guide_ref = opf_root.find("opf:guide/opf:reference[@type='toc']", ns)
        assert guide_ref is not None and guide_ref.get("href") == "nav.xhtml"


def test_calibre_missing_raises_friendly_error_for_azw3(tmp_path: Path) -> None:
    novel = _sample_novel()
    cfg = load_config(tmp_path / "missing.toml")
    with patch("novel_scrapers.exporters.calibre.find_calibre", return_value=None):
        with pytest.raises(ExporterUnavailableError, match="Calibre"):
            export_novel(novel, ["azw3"], tmp_path, cfg)


def test_native_pdf_fallback_when_calibre_missing(tmp_path: Path) -> None:
    novel = _sample_novel()
    cfg = load_config(tmp_path / "missing.toml")
    with patch("novel_scrapers.exporters.calibre.find_calibre", return_value=None):
        results = export_novel(novel, ["pdf"], tmp_path, cfg)

    assert len(results) == 1
    res = results[0]
    assert res.format == "pdf"
    assert res.backend == "native"
    assert res.path.is_file()
    pdf_bytes = res.path.read_bytes()
    assert pdf_bytes.startswith(b"%PDF-")
    assert len(pdf_bytes) > 1024


def test_native_prc_and_mobi_fallback_when_calibre_missing(tmp_path: Path) -> None:
    import re
    import struct

    novel = _sample_novel()
    cfg = load_config(tmp_path / "missing.toml")
    with patch("novel_scrapers.exporters.calibre.find_calibre", return_value=None):
        results = export_novel(novel, ["prc", "mobi"], tmp_path, cfg)

    assert [r.format for r in results] == ["prc", "mobi"]
    assert all(r.backend == "native" for r in results)

    prc_bytes = results[0].path.read_bytes()
    assert prc_bytes[60:68] == b"BOOKMOBI"
    num_records = struct.unpack(">H", prc_bytes[76:78])[0]
    assert num_records >= 4  # record0 + >=1 text + cover + EOF

    # Parse record offsets from PalmDB header to inspect Record 0 and reconstructed HTML text.
    offsets = [
        struct.unpack(">I", prc_bytes[78 + i * 8 : 78 + i * 8 + 4])[0]
        for i in range(num_records)
    ]
    rec0 = prc_bytes[offsets[0] : offsets[1]]
    assert rec0[16:20] == b"MOBI"
    assert b"EXTH" in rec0

    text_record_count = struct.unpack(">H", rec0[8:10])[0]
    html_bytes = b"".join(
        prc_bytes[offsets[i] : offsets[i + 1]] for i in range(1, 1 + text_record_count)
    )
    html_text = html_bytes.decode("utf-8")
    assert "穿進賽博游戲後:測試/書名" in html_text
    assert "第1章 無光之海01" in html_text
    assert "第一段測試內容" in html_text

    # Verify the patched filepos offset for Chapter 1 points directly to <a name="ch_1"/>.
    match = re.search(rb'<a filepos="(\d{10})">', html_bytes)
    assert match is not None
    ch1_offset = int(match.group(1))
    assert html_bytes[ch1_offset:].startswith(b'<a name="ch_1"/>')


def test_calibre_prc_and_pdf_invocation(tmp_path: Path) -> None:
    novel = _sample_novel()
    fake_exe = tmp_path / "ebook-convert.exe"
    fake_exe.write_text("", encoding="utf-8")
    cfg = load_config(tmp_path / "missing.toml")
    cfg.calibre_path = str(fake_exe)
    cfg.pdf_font_family = "Noto Serif CJK TC"

    recorded_cmds: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: object) -> object:
        recorded_cmds.append(cmd)
        # Create the output target path that ebook-convert expects at cmd[2]
        Path(cmd[2]).write_bytes(b"FAKE_EBOOK_DATA")

        class _Proc:
            returncode = 0
            stdout = ""
            stderr = ""

        return _Proc()

    with patch("novel_scrapers.exporters.calibre.subprocess.run", side_effect=fake_run):
        results = export_novel(novel, ["prc", "pdf"], tmp_path, cfg)

    assert [r.format for r in results] == ["prc", "pdf"]
    assert all(r.backend == "calibre" for r in results)
    assert all(r.path.is_file() for r in results)
    assert "--mobi-file-type" in recorded_cmds[0] and "old" in recorded_cmds[0]
    assert "--mobi-toc-at-start" in recorded_cmds[0]
    assert "--max-toc-links" in recorded_cmds[0]
    assert recorded_cmds[0][2].endswith(".mobi")
    assert "--pdf-serif-family" in recorded_cmds[1]
    assert "--max-toc-links" in recorded_cmds[1]
    assert Path(recorded_cmds[1][1]).is_absolute()
    assert Path(recorded_cmds[1][2]).is_absolute()
    assert "--max-toc-links" in recorded_cmds[1]
