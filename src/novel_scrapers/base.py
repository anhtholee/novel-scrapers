"""BaseScraper plugin interface."""

from __future__ import annotations

import hashlib
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from urllib.parse import urlparse

from novel_scrapers.fetcher import Fetcher
from novel_scrapers.models import ChapterContent, ChapterRef, NovelInfo
from novel_scrapers.parser import HtmlDocument

_MAX_CHAPTER_PAGES = 20


def normalize_hostname(host: str) -> str:
    """Normalize a hostname for domain matching (lowercase, strip port & www./m.)."""
    clean = host.strip().lower().split(":")[0]
    for prefix in ("www.", "m."):
        if clean.startswith(prefix):
            clean = clean[len(prefix) :]
            break
    return clean


class BaseScraper(ABC):
    """Base class for all site scraper plugins.

    Simple sites only need to set metadata attributes and implement
    ``parse_novel`` and ``parse_chapter``. Sites with APIs, multi-step
    requests, or custom pagination can override ``fetch_novel`` and
    ``fetch_chapter``.
    """

    site_id: str = ""
    name: str = ""
    default_domains: tuple[str, ...] = ()
    language: str = "zh-Hant"
    encoding: str | None = None
    concurrency: int = 4
    rate_limit_delay: float = 0.25
    requires_browser: bool = False
    extra_headers: Mapping[str, str] = MappingProxyType({})

    @abstractmethod
    def parse_novel(self, doc: HtmlDocument, url: str) -> NovelInfo:
        """Parse novel metadata and chapter references from the index page."""

    @abstractmethod
    def parse_chapter(self, doc: HtmlDocument, url: str) -> ChapterContent:
        """Parse chapter title and body paragraphs from a chapter page."""

    def extract_novel_id(self, url: str) -> str:
        """Return a stable novel ID independent of domain/mirror changes."""
        path = urlparse(url).path.strip("/")
        if path:
            return path.replace("/", "_")
        return hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]

    def extract_chapter_id(self, url: str) -> str:
        """Return a stable chapter ID independent of domain/mirror changes."""
        path = urlparse(url).path.strip("/")
        return path or hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]

    def site_cleanup_patterns(self) -> list[str]:
        """Return site-specific regex patterns for boilerplate lines to strip."""
        return []

    def matches_url(self, url: str, extra_domains: Sequence[str] = ()) -> bool:
        """Return True if url's hostname matches any default or overridden domain."""
        parsed = urlparse(url)
        if not parsed.netloc:
            return False
        host = normalize_hostname(parsed.netloc)
        candidates = [*self.default_domains, *extra_domains]
        for domain in candidates:
            norm_dom = normalize_hostname(domain)
            if not norm_dom:
                continue
            if host == norm_dom or host.endswith(f".{norm_dom}"):
                return True
        return False

    async def fetch_novel(self, url: str, fetcher: Fetcher) -> NovelInfo:
        """Fetch and parse the novel index page. Override for multi-page TOCs or APIs."""
        html = await fetcher.get_text(
            url,
            headers=self.extra_headers or None,
            encoding=self.encoding,
        )
        doc = HtmlDocument(html, base_url=url)
        return self.parse_novel(doc, url)

    async def fetch_chapter(self, chapter: ChapterRef, fetcher: Fetcher) -> ChapterContent:
        """Fetch and parse a chapter, automatically following next_page_url links."""
        current_url: str | None = chapter.url
        seen_urls: set[str] = set()
        all_paragraphs: list[str] = []
        title = chapter.title

        for _ in range(_MAX_CHAPTER_PAGES):
            if not current_url or current_url in seen_urls:
                break
            seen_urls.add(current_url)
            html = await fetcher.get_text(
                current_url,
                headers=self.extra_headers or None,
                encoding=self.encoding,
            )
            doc = HtmlDocument(html, base_url=current_url)
            parsed = self.parse_chapter(doc, current_url)
            if parsed.title and title == chapter.title:
                title = parsed.title
            all_paragraphs.extend(parsed.paragraphs)
            current_url = parsed.next_page_url

        return ChapterContent(title=title, paragraphs=all_paragraphs)
