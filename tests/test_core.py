"""Tests for config, plugin registry, content cleaner, and SQLite storage."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from novel_scrapers.base import BaseScraper
from novel_scrapers.cleaner import ContentCleaner
from novel_scrapers.config import AppConfig, load_config
from novel_scrapers.fetcher import FetchError, validate_url
from novel_scrapers.models import ChapterRef, NovelInfo
from novel_scrapers.parser import HtmlDocument
from novel_scrapers.registry import PluginNotFoundError, PluginRegistry
from novel_scrapers.storage import NovelStore, parse_chapter_range


def test_parse_chapter_range() -> None:
    assert parse_chapter_range("1-3", 10) == {1, 2, 3}
    assert parse_chapter_range("8-", 10) == {8, 9, 10}
    assert parse_chapter_range("-2, 5, 9-10", 10) == {1, 2, 5, 9, 10}
    assert parse_chapter_range("9-15", 10) == {9, 10}

    with pytest.raises(ValueError):
        parse_chapter_range("5-2", 10)
    with pytest.raises(ValueError):
        parse_chapter_range("0", 10)
    with pytest.raises(ValueError):
        parse_chapter_range("20-30", 10)


def test_content_cleaner_strips_noise_and_escapes_xhtml() -> None:
    cleaner = ContentCleaner(site_patterns=[r"^\s*半夏小說[，,\s]*快樂很多\s*$"])
    cleaned = cleaner.clean_paragraphs(
        [
            "\u3000\u3000第一段\u200b內容 <test> & more\xa0",
            "   ",
            "半夏小說，快樂很多",
            "請記住本站域名 www.example.com",
            "第二段\n第三段",
        ]
    )
    assert cleaned == ["第一段內容 <test> & more", "第二段", "第三段"]
    xhtml = cleaner.paragraphs_to_xhtml(cleaned)
    assert "<p>第一段內容 &lt;test&gt; &amp; more</p>" in xhtml
    assert "<p>第二段</p>" in xhtml


def test_registry_discovers_builtin_and_external_plugins_and_domain_overrides(
    tmp_path: Path,
) -> None:
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    custom_plugin = plugins_dir / "example_site.py"
    custom_plugin.write_text(
        textwrap.dedent(
            """\
            from novel_scrapers.base import BaseScraper
            from novel_scrapers.models import ChapterContent, NovelInfo
            from novel_scrapers.parser import HtmlDocument

            class ExampleSiteScraper(BaseScraper):
                site_id = "example"
                name = "Example Novel Site"
                default_domains = ("example.com",)

                def parse_novel(self, doc: HtmlDocument, url: str) -> NovelInfo:
                    return NovelInfo(
                        site_id=self.site_id,
                        site_novel_id="1",
                        source_url=url,
                        title="Demo",
                    )

                def parse_chapter(self, doc: HtmlDocument, url: str) -> ChapterContent:
                    return ChapterContent(title="Ch 1", paragraphs=["Hello"])
            """
        ),
        encoding="utf-8",
    )

    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        textwrap.dedent(
            """\
            default_formats = ["epub", "pdf"]

            [domains]
            xbanxia = ["mirror.xbanxia.invalid"]
            """
        ),
        encoding="utf-8",
    )

    cfg: AppConfig = load_config(cfg_file)
    cfg.plugins_dir = plugins_dir
    cfg.data_dir = tmp_path / "data"
    cfg.cache_db = cfg.data_dir / "library.db"

    registry = PluginRegistry(cfg)
    site_ids = {p.site_id for p in registry.list_plugins()}
    assert {"xbanxia", "example"} <= site_ids

    # Layer 1: default domain
    assert registry.resolve("https://www.xbanxia.cc/books/255694.html").site_id == "xbanxia"
    # Layer 2: config.toml domain override
    assert (
        registry.resolve("https://mirror.xbanxia.invalid/books/255694.html").site_id == "xbanxia"
    )
    # Layer 3: explicit --site override for any unknown mirror domain
    resolved_override = registry.resolve(
        "https://brand-new-mirror.xyz/books/255694.html", site_override="xbanxia"
    )
    assert resolved_override.site_id == "xbanxia"
    # External plugin
    assert isinstance(registry.resolve("https://m.example.com/book/1"), BaseScraper)

    with pytest.raises(PluginNotFoundError):
        registry.resolve("https://unknown-site.invalid/book/1")


def test_sqlite_store_preserves_cached_chapters_across_toc_updates(tmp_path: Path) -> None:
    store = NovelStore(tmp_path / "library.db")
    info_v1 = NovelInfo(
        site_id="xbanxia",
        site_novel_id="255694",
        source_url="https://www.xbanxia.cc/books/255694.html",
        title="Test Novel",
        author="Author A",
        chapters=[
            ChapterRef(1, "101", "Ch 1", "https://www.xbanxia.cc/books/255694/101.html"),
            ChapterRef(2, "102", "Ch 2", "https://www.xbanxia.cc/books/255694/102.html"),
        ],
    )
    rec = store.upsert_novel_index(info_v1, cover_bytes=b"img", cover_mime="image/jpeg")
    store.save_chapter_content(rec.novel_key, 1, "Ch 1", "<p>Body 1</p>", "Body 1")

    # Domain moves to a new mirror and a 3rd chapter is published.
    info_v2 = NovelInfo(
        site_id="xbanxia",
        site_novel_id="255694",
        source_url="https://new.xbanxia.org/books/255694.html",
        title="Test Novel",
        author="Author A",
        chapters=[
            ChapterRef(1, "101", "Ch 1", "https://new.xbanxia.org/books/255694/101.html"),
            ChapterRef(2, "102", "Ch 2", "https://new.xbanxia.org/books/255694/102.html"),
            ChapterRef(3, "103", "Ch 3", "https://new.xbanxia.org/books/255694/103.html"),
        ],
    )
    updated = store.upsert_novel_index(info_v2)
    assert len(updated.chapters) == 3
    assert updated.chapters[0].is_fetched is True
    assert updated.chapters[0].content_html == "<p>Body 1</p>"
    assert updated.chapters[1].is_fetched is False
    assert updated.chapters[2].is_fetched is False
    assert updated.cover_bytes == b"img"

    # Lookup by title and key both work.
    assert store.get_novel("Test Novel") is not None
    assert store.get_novel("xbanxia:255694") is not None

    # Empty refreshed TOC must not wipe existing cached chapters.
    empty_toc = NovelInfo(
        site_id="xbanxia",
        site_novel_id="255694",
        source_url="https://new.xbanxia.org/books/255694.html",
        title="Test Novel",
        author="Author A",
        chapters=[],
    )
    preserved = store.upsert_novel_index(empty_toc)
    assert len(preserved.chapters) == 3
    assert preserved.chapters[0].is_fetched is True

    # LIKE wildcards in title lookup are treated literally.
    assert store.get_novel("%") is None


def test_url_validation_blocks_unsafe_schemes_and_private_ips() -> None:
    doc = HtmlDocument("<html></html>", base_url="https://www.xbanxia.cc/books/1.html")
    assert doc.resolve_url("/books/1/2.html") == "https://www.xbanxia.cc/books/1/2.html"
    assert doc.resolve_url("file:///C:/Windows/win.ini") is None
    assert doc.resolve_url("ftp://example.com/file") is None
    assert doc.resolve_url("javascript:alert(1)") is None

    validate_url("https://www.xbanxia.cc/books/255694.html")
    for bad in (
        "file:///etc/passwd",
        "http://localhost:8080/admin",
        "http://127.0.0.1/secret",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/internal",
    ):
        with pytest.raises(FetchError):
            validate_url(bad)


def test_config_rejects_booleans_and_loads_pdf_font_path(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        textwrap.dedent(
            """\
            default_concurrency = true
            default_delay = false
            pdf_font_path = "C:/Fonts/custom.ttf"
            """
        ),
        encoding="utf-8",
    )
    cfg = load_config(cfg_file)
    assert cfg.default_concurrency is None
    assert cfg.default_delay is None
    assert cfg.pdf_font_path == "C:/Fonts/custom.ttf"


def test_registry_survives_broken_user_plugin(tmp_path: Path) -> None:
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    (plugins_dir / "broken.py").write_text("raise RuntimeError('boom')\n", encoding="utf-8")

    cfg = load_config(tmp_path / "missing.toml")
    cfg.plugins_dir = plugins_dir
    registry = PluginRegistry(cfg)
    assert "xbanxia" in {p.site_id for p in registry.list_plugins()}
