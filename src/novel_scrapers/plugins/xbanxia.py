"""Scraper plugin for 半夏小說 (Xbanxia)."""

from __future__ import annotations

import re
from urllib.parse import urlparse, urlunparse

from novel_scrapers.base import BaseScraper
from novel_scrapers.fetcher import Fetcher
from novel_scrapers.models import ChapterContent, ChapterRef, NovelInfo
from novel_scrapers.parser import HtmlDocument, clone_element

_NOVEL_ID_RE = re.compile(r"/books/(\d+)(?:\.html|/|$)")
_CHAPTER_ID_RE = re.compile(r"/books/\d+/(\d+)\.html")
_META_SPLIT_RE = re.compile(r"[:：︰]")

_CHAPTER_JUNK_SELECTORS: tuple[str, ...] = (
    "script",
    "style",
    "noscript",
    "iframe",
    "form",
    "button",
    "textarea",
    "input",
    "select",
    "label",
    'div[id^="bn-"]',
    "div.outbt",
    "div#complaint-form-container",
    "div#anchor",
    "nav",
    "div#comment",
    "div.comments-area",
    "div.bh-rec-embed",
    "div#comments",
    "div#submit",
    "div#author",
)


class XbanxiaScraper(BaseScraper):
    """Plugin for 半夏小說 (https://www.xbanxia.cc/)."""

    site_id = "xbanxia"
    name = "半夏小說 (Xbanxia)"
    default_domains = ("xbanxia.cc", "xbanxia.com", "xbanxia.org", "banxia.co")
    language = "zh-Hant"
    encoding = "utf-8"
    concurrency = 4
    rate_limit_delay = 0.25

    def extract_novel_id(self, url: str) -> str:
        match = _NOVEL_ID_RE.search(urlparse(url).path)
        if match:
            return match.group(1)
        return super().extract_novel_id(url)

    def extract_chapter_id(self, url: str) -> str:
        match = _CHAPTER_ID_RE.search(urlparse(url).path)
        if match:
            return match.group(1)
        return super().extract_chapter_id(url)

    def site_cleanup_patterns(self) -> list[str]:
        return [
            r"^\s*半夏小說[，,\s]*快樂很多\s*$",
            r"如有惡意廣告.*$",
            r"^\s*本章未完.*$",
        ]

    @staticmethod
    def _normalize_novel_url(url: str) -> str:
        """Normalize a chapter URL (/books/<id>/<ch>.html) to the novel index URL."""
        parsed = urlparse(url)
        match = re.match(r"^(/books/\d+)/\d+\.html$", parsed.path)
        if match:
            return urlunparse(parsed._replace(path=f"{match.group(1)}.html", query="", fragment=""))
        return url

    async def fetch_novel(self, url: str, fetcher: Fetcher) -> NovelInfo:
        normalized_url = self._normalize_novel_url(url)
        return await super().fetch_novel(normalized_url, fetcher)

    def parse_novel(self, doc: HtmlDocument, url: str) -> NovelInfo:
        title = doc.text_of("div.book-describe h1") or doc.text_of("h1")
        if not title:
            raise ValueError(f"Could not locate novel title on {url}")

        author = ""
        status = ""
        tags: list[str] = []

        for p in doc.select("div.book-describe > p"):
            raw_text = " ".join(p.text_content().split())
            if not raw_text:
                continue
            parts = _META_SPLIT_RE.split(raw_text, maxsplit=1)
            if len(parts) != 2:
                continue
            label, value = parts[0].strip(), parts[1].strip()
            if label == "作者":
                author = value
            elif label == "類型":
                if value and value not in tags:
                    tags.append(value)
            elif label == "狀態":
                status = value

        cover_url = self._extract_cover_url(doc, url)
        description = self._extract_description(doc)
        chapters = self._extract_chapters(doc)

        return NovelInfo(
            site_id=self.site_id,
            site_novel_id=self.extract_novel_id(url),
            source_url=url,
            title=title,
            author=author,
            description=description,
            language=self.language,
            status=status,
            tags=tags,
            cover_url=cover_url,
            chapters=chapters,
        )

    def _extract_cover_url(self, doc: HtmlDocument, page_url: str) -> str | None:
        img = doc.select_one("div.book-img img")
        candidates: list[str | None] = []
        if img is not None:
            candidates.append(img.get("data-original"))
            candidates.append(img.get("src"))
        candidates.append(doc.attr_of('meta[property="og:image"]', "content"))

        page_scheme = urlparse(page_url).scheme or "https"
        for raw in candidates:
            if not raw:
                continue
            resolved = doc.resolve_url(raw)
            if not resolved or "nocover" in resolved.lower():
                continue
            # Prefer matching https when the page itself is https.
            if page_scheme == "https" and resolved.startswith("http://"):
                parsed = urlparse(resolved)
                if "xbanxia" in parsed.netloc:
                    resolved = urlunparse(parsed._replace(scheme="https"))
            return resolved
        return None

    def _extract_description(self, doc: HtmlDocument) -> str:
        desc_el = doc.select_one("div.describe-html")
        if desc_el is None:
            return ""
        cleaned = clone_element(desc_el)
        doc.remove_elements(cleaned, ('div[id^="bn-"]', "script", "style", "iframe"))
        for span in list(cleaned.cssselect("span")):
            txt = span.text_content()
            if "惡意廣告" in txt and span.getparent() is not None:
                span.drop_tree()
        paragraphs = doc.extract_paragraphs(cleaned)
        return "\n".join(paragraphs)

    def _extract_chapters(self, doc: HtmlDocument) -> list[ChapterRef]:
        chapters: list[ChapterRef] = []
        current_volume: str | None = None
        seen_urls: set[str] = set()

        for li in doc.select("div.book-list li"):
            link = li.cssselect("a")
            if not link:
                vol_text = " ".join(li.text_content().split())
                if vol_text:
                    current_volume = vol_text
                continue

            a = link[0]
            href = doc.resolve_url(a.get("href"))
            if not href or href in seen_urls:
                continue
            seen_urls.add(href)

            ch_title = (a.get("title") or "").strip() or " ".join(a.text_content().split())
            if not ch_title:
                continue

            chapters.append(
                ChapterRef(
                    index=len(chapters) + 1,
                    chapter_id=self.extract_chapter_id(href),
                    title=ch_title,
                    url=href,
                    volume=current_volume,
                )
            )
        return chapters

    def parse_chapter(self, doc: HtmlDocument, url: str) -> ChapterContent:
        title = doc.text_of("h1#nr_title") or doc.text_of("h1.post-title") or doc.text_of("h1")
        body = doc.select_one("div#nr1")
        if body is None:
            raise ValueError(f"Could not locate chapter body (#nr1) on {url}")

        cleaned = clone_element(body)

        # Because Xbanxia has an unbalanced <div id="bn-1"> inside #nr1, the HTML parser
        # absorbs the complaint button/form and footer navigation as children of #nr1.
        # Drop those boundary markers and anything following them before extracting text.
        for marker_sel in ("div.outbt", "div#complaint-form-container", "div#anchor", "nav.nav2"):
            for marker in list(cleaned.cssselect(marker_sel)):
                parent = marker.getparent()
                if parent is None:
                    continue
                idx = parent.index(marker)
                for sibling in list(parent)[idx:]:
                    parent.remove(sibling)

        doc.remove_elements(cleaned, _CHAPTER_JUNK_SELECTORS)

        for span in list(cleaned.cssselect("span")):
            txt = span.text_content()
            if ("半夏小說" in txt and "快樂很多" in txt) or "惡意廣告" in txt:
                if span.getparent() is not None:
                    span.drop_tree()

        paragraphs = doc.extract_paragraphs(cleaned)
        return ChapterContent(title=title, paragraphs=paragraphs)
