"""Scraping orchestration engine with caching, resume, and bounded concurrency."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urlparse

from novel_scrapers.base import BaseScraper
from novel_scrapers.cleaner import ContentCleaner
from novel_scrapers.config import AppConfig
from novel_scrapers.fetcher import BrowserFetcher, Fetcher, HttpFetcher
from novel_scrapers.models import ChapterRecord, ChapterRef, NovelRecord
from novel_scrapers.registry import PluginRegistry
from novel_scrapers.storage import NovelStore, parse_chapter_range

logger = logging.getLogger(__name__)
ProgressCallback = Callable[[int, int, str], None]

_MAX_COVER_BYTES = 5 * 1024 * 1024  # 5 MB


def _is_supported_image(data: bytes) -> bool:
    if not data or len(data) > _MAX_COVER_BYTES:
        return False
    return (
        data.startswith(b"\xff\xd8\xff")
        or data.startswith(b"\x89PNG\r\n\x1a\n")
        or data.startswith((b"GIF87a", b"GIF89a"))
        or (len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP")
    )


@dataclass(slots=True)
class ScrapeStats:
    """Summary counters from a scrape or update run."""

    total_selected: int = 0
    cached_skipped: int = 0
    downloaded: int = 0
    failed: list[tuple[int, str, str]] = field(default_factory=list)


class ScraperEngine:
    """Coordinates plugin resolution, fetching, content cleaning, and SQLite caching."""

    def __init__(
        self,
        config: AppConfig,
        registry: PluginRegistry,
        store: NovelStore,
    ) -> None:
        self.config = config
        self.registry = registry
        self.store = store

    def _resolve_pacing(
        self,
        scraper: BaseScraper,
        concurrency: int | None = None,
        delay: float | None = None,
    ) -> tuple[int, float]:
        eff_concurrency = (
            concurrency
            if concurrency is not None
            else (
                self.config.default_concurrency
                if self.config.default_concurrency is not None
                else scraper.concurrency
            )
        )
        eff_delay = (
            delay
            if delay is not None
            else (
                self.config.default_delay
                if self.config.default_delay is not None
                else scraper.rate_limit_delay
            )
        )
        return max(1, eff_concurrency), max(0.0, eff_delay)

    def _build_fetcher(
        self,
        scraper: BaseScraper,
        *,
        concurrency: int | None = None,
        delay: float | None = None,
    ) -> Fetcher:
        eff_concurrency, eff_delay = self._resolve_pacing(scraper, concurrency, delay)
        if scraper.requires_browser:
            return BrowserFetcher(concurrency=eff_concurrency, rate_limit_delay=eff_delay)
        return HttpFetcher(
            concurrency=eff_concurrency,
            rate_limit_delay=eff_delay,
            default_headers=scraper.extra_headers,
        )

    async def scrape(
        self,
        url: str,
        *,
        site: str | None = None,
        chapters_spec: str | None = None,
        force: bool = False,
        concurrency: int | None = None,
        delay: float | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> tuple[NovelRecord, ScrapeStats]:
        """Scrape novel metadata, cover, and missing/selected chapters into cache."""
        scraper = self.registry.resolve(url, site_override=site)
        eff_concurrency, eff_delay = self._resolve_pacing(scraper, concurrency, delay)
        fetcher = self._build_fetcher(scraper, concurrency=eff_concurrency, delay=eff_delay)

        async with fetcher:
            novel_info = await scraper.fetch_novel(url, fetcher)
            novel_key = self.store.make_novel_key(novel_info.site_id, novel_info.site_novel_id)
            existing = self.store.get_novel(novel_key)

            cover_bytes: bytes | None = None
            cover_mime: str | None = None
            need_cover = bool(novel_info.cover_url) and (
                force or existing is None or existing.cover_bytes is None
            )
            if need_cover and novel_info.cover_url:
                source_host = (urlparse(novel_info.source_url).hostname or "").lower()
                cover_host = (urlparse(novel_info.cover_url).hostname or "").lower()
                same_origin = bool(source_host and cover_host == source_host)
                cover_headers = (
                    dict(scraper.extra_headers)
                    if same_origin and scraper.extra_headers
                    else None
                )
                try:
                    raw_cover, raw_mime = await fetcher.get_bytes(
                        novel_info.cover_url,
                        headers=cover_headers,
                    )
                    if _is_supported_image(raw_cover):
                        cover_bytes, cover_mime = raw_cover, raw_mime
                    else:
                        logger.warning(
                            "Ignoring unsupported or oversized cover from %s (%d bytes)",
                            novel_info.cover_url,
                            len(raw_cover),
                        )
                except Exception as exc:
                    logger.warning("Failed to download cover %s: %s", novel_info.cover_url, exc)

            record = self.store.upsert_novel_index(
                novel_info,
                cover_bytes=cover_bytes,
                cover_mime=cover_mime,
            )

            stats = await self._fetch_chapters(
                scraper=scraper,
                fetcher=fetcher,
                record=record,
                chapters_spec=chapters_spec,
                force=force,
                worker_count=eff_concurrency,
                progress_callback=progress_callback,
            )

        updated = self.store.get_novel(novel_key)
        if updated is None:
            raise RuntimeError(f"Failed to reload scraped novel '{novel_key}' from cache.")
        return updated, stats

    async def update(
        self,
        identifier: str,
        *,
        url_override: str | None = None,
        site: str | None = None,
        chapters_spec: str | None = None,
        force: bool = False,
        concurrency: int | None = None,
        delay: float | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> tuple[NovelRecord, ScrapeStats]:
        """Refresh a cached novel's TOC and download newly published or missing chapters."""
        existing = self.store.get_novel(identifier)
        if existing is None:
            raise LookupError(f"No cached novel found matching '{identifier}'.")

        target_url = url_override or existing.source_url
        target_site = site or existing.site_id
        return await self.scrape(
            target_url,
            site=target_site,
            chapters_spec=chapters_spec,
            force=force,
            concurrency=concurrency,
            delay=delay,
            progress_callback=progress_callback,
        )

    async def _fetch_chapters(
        self,
        *,
        scraper: BaseScraper,
        fetcher: Fetcher,
        record: NovelRecord,
        chapters_spec: str | None,
        force: bool,
        worker_count: int,
        progress_callback: ProgressCallback | None,
    ) -> ScrapeStats:
        stats = ScrapeStats()
        total = len(record.chapters)
        if total == 0:
            return stats

        selected_indices = (
            parse_chapter_range(chapters_spec, total)
            if chapters_spec
            else {ch.index for ch in record.chapters}
        )
        selected_chapters = [ch for ch in record.chapters if ch.index in selected_indices]
        stats.total_selected = len(selected_chapters)

        to_fetch: list[ChapterRecord] = []
        for ch in selected_chapters:
            if ch.is_fetched and not force:
                stats.cached_skipped += 1
            else:
                to_fetch.append(ch)

        if not to_fetch:
            if progress_callback:
                progress_callback(stats.total_selected, stats.total_selected, "All chapters cached")
            return stats

        cleaner = ContentCleaner(site_patterns=scraper.site_cleanup_patterns())
        queue: asyncio.Queue[ChapterRecord] = asyncio.Queue()
        for ch in to_fetch:
            queue.put_nowait(ch)

        done_count = stats.cached_skipped
        lock = asyncio.Lock()

        async def worker() -> None:
            nonlocal done_count
            while True:
                try:
                    ch = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                try:
                    ref = ChapterRef(
                        index=ch.index,
                        chapter_id=ch.chapter_id,
                        title=ch.title,
                        url=ch.url,
                        volume=ch.volume,
                    )
                    content = await scraper.fetch_chapter(ref, fetcher)
                    final_title = content.title.strip() or ch.title

                    def _clean_and_save(
                        idx: int = ch.index,
                        chapter_title: str = final_title,
                        raw_paragraphs: list[str] = content.paragraphs,
                    ) -> None:
                        cleaned_lines = cleaner.clean_paragraphs(raw_paragraphs)
                        xhtml = cleaner.paragraphs_to_xhtml(cleaned_lines)
                        plain = cleaner.paragraphs_to_text(cleaned_lines)
                        self.store.save_chapter_content(
                            record.novel_key,
                            idx,
                            chapter_title,
                            xhtml,
                            plain,
                        )

                    await asyncio.to_thread(_clean_and_save)
                    async with lock:
                        stats.downloaded += 1
                        done_count += 1
                        if progress_callback:
                            progress_callback(done_count, stats.total_selected, final_title)
                except Exception as exc:
                    logger.debug("Chapter #%d (%s) failed: %s", ch.index, ch.url, exc)
                    async with lock:
                        stats.failed.append((ch.index, ch.title, str(exc)))
                        done_count += 1
                        if progress_callback:
                            progress_callback(
                                done_count, stats.total_selected, f"FAILED: {ch.title}"
                            )
                finally:
                    queue.task_done()

        workers = [asyncio.create_task(worker()) for _ in range(min(worker_count, len(to_fetch)))]
        await asyncio.gather(*workers)
        return stats
