"""Tests for the 半夏小說 (Xbanxia) scraper plugin against synthetic HTML fixtures."""

from __future__ import annotations

from pathlib import Path

from novel_scrapers.cleaner import ContentCleaner
from novel_scrapers.parser import HtmlDocument
from novel_scrapers.plugins.xbanxia import XbanxiaScraper

FIXTURES = Path(__file__).parent / "fixtures"


def test_xbanxia_id_extraction_and_domain_matching() -> None:
    scraper = XbanxiaScraper()
    assert scraper.matches_url("https://www.xbanxia.cc/books/255694.html")
    assert scraper.matches_url("https://m.xbanxia.org/books/255694.html")
    assert not scraper.matches_url("https://other-novel-site.com/books/255694.html")

    assert scraper.extract_novel_id("https://www.xbanxia.cc/books/255694.html") == "255694"
    assert scraper.extract_novel_id("https://www.xbanxia.cc/books/255694/43355892.html") == "255694"
    assert (
        scraper.extract_chapter_id("https://www.xbanxia.cc/books/255694/43355892.html")
        == "43355892"
    )


def test_xbanxia_parse_novel_fixture() -> None:
    html = (FIXTURES / "xbanxia_novel.html").read_text(encoding="utf-8")
    url = "https://www.xbanxia.cc/books/255694.html"
    doc = HtmlDocument(html, base_url=url)
    scraper = XbanxiaScraper()

    info = scraper.parse_novel(doc, url)
    assert info.site_id == "xbanxia"
    assert info.site_novel_id == "255694"
    assert info.title == "範例賽博小說"
    assert info.author == "測試作者"
    assert info.status == "完本"
    assert "穿越重生" in info.tags
    assert info.cover_url == "https://image.xbanxia.cc/files/article/image/255/255694/255694s.jpg"
    assert "合成小說簡介" in info.description
    assert "惡意廣告" not in info.description

    assert len(info.chapters) == 4
    assert info.chapters[0].title == "作品相關"
    assert info.chapters[1].title == "第1章 測試起點01"
    assert info.chapters[1].url == "https://www.xbanxia.cc/books/255694/43355892.html"
    assert info.chapters[-1].title == "第3章 最終測試"


def test_xbanxia_parse_chapter_fixture_strips_swallowed_junk() -> None:
    html = (FIXTURES / "xbanxia_chapter.html").read_text(encoding="utf-8")
    url = "https://www.xbanxia.cc/books/255694/43355892.html"
    doc = HtmlDocument(html, base_url=url)
    scraper = XbanxiaScraper()

    content = scraper.parse_chapter(doc, url)
    assert content.title == "第1章 測試起點01"

    cleaner = ContentCleaner(site_patterns=scraper.site_cleanup_patterns())
    cleaned = cleaner.clean_paragraphs(content.paragraphs)
    joined = "\n".join(cleaned)

    assert "主角林微收到系統通知時" in joined
    assert "第二段正文包含特殊符號 & 數字 123。" in joined
    assert "第三段是本章結尾，應該完整保留。" in joined

    for unwanted in (
        "半夏小說，快樂很多",
        "錯誤提交",
        "問題類型",
        "章節錯誤，缺章少章",
        "每日推薦",
        "閱讀全文",
    ):
        assert unwanted not in joined
