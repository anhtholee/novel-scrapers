"""HTTP and optional browser fetching layer with retries and rate limiting."""

from __future__ import annotations

import asyncio
import re
import time
from abc import ABC, abstractmethod
from collections.abc import Mapping

_META_CHARSET_RE = re.compile(
    rb"""<meta[^>]+charset=["']?([a-zA-Z0-9_-]+)["']?""",
    re.IGNORECASE,
)

DEFAULT_HEADERS: dict[str, str] = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-TW,zh;q=0.9,zh-CN;q=0.8,en-US;q=0.7,en;q=0.6",
    "Cache-Control": "no-cache",
}


class FetchError(RuntimeError):
    """Raised when fetching a URL fails after retries."""


def decode_html_bytes(
    data: bytes,
    *,
    header_encoding: str | None = None,
    forced_encoding: str | None = None,
) -> str:
    """Decode HTML bytes using explicit encoding, HTTP headers, <meta charset>, or fallback."""
    candidates: list[str] = []
    if forced_encoding:
        candidates.append(forced_encoding)
    if header_encoding:
        candidates.append(header_encoding)

    meta_match = _META_CHARSET_RE.search(data[:4096])
    if meta_match:
        candidates.append(meta_match.group(1).decode("ascii", errors="ignore"))

    candidates.extend(["utf-8", "gb18030", "big5"])

    seen: set[str] = set()
    for enc in candidates:
        norm = enc.strip().lower()
        if not norm or norm in seen:
            continue
        seen.add(norm)
        # Treat gb2312/gbk as gb18030 superset so rare characters decode cleanly.
        codec = "gb18030" if norm in {"gb2312", "gbk"} else norm
        try:
            return data.decode(codec)
        except (LookupError, UnicodeDecodeError):
            continue

    return data.decode("utf-8", errors="replace")


class Fetcher(ABC):
    """Abstract async fetcher used by ScraperEngine and custom plugin hooks."""

    @abstractmethod
    async def get_text(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        encoding: str | None = None,
    ) -> str:
        """Fetch a URL and return decoded text."""

    @abstractmethod
    async def get_bytes(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> tuple[bytes, str]:
        """Fetch binary content and return (bytes, content_type)."""

    @abstractmethod
    async def close(self) -> None:
        """Release underlying network or browser resources."""

    async def __aenter__(self) -> Fetcher:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.close()


class HttpFetcher(Fetcher):
    """Async HTTP fetcher preferring curl_cffi TLS impersonation with httpx fallback."""

    def __init__(
        self,
        *,
        concurrency: int = 4,
        rate_limit_delay: float = 0.25,
        max_retries: int = 3,
        timeout: float = 25.0,
        default_headers: Mapping[str, str] | None = None,
    ) -> None:
        self._concurrency = max(1, concurrency)
        self._semaphore = asyncio.Semaphore(self._concurrency)
        self._rate_limit_delay = max(0.0, rate_limit_delay)
        self._max_retries = max(1, max_retries)
        self._timeout = timeout
        self._headers = {**DEFAULT_HEADERS, **(default_headers or {})}
        self._rate_lock = asyncio.Lock()
        self._client_lock = asyncio.Lock()
        self._last_request_at = 0.0
        self._backend: str | None = None
        self._client: object | None = None

    async def _ensure_client(self) -> tuple[str, object]:
        if self._client is not None and self._backend is not None:
            return self._backend, self._client

        async with self._client_lock:
            if self._client is not None and self._backend is not None:
                return self._backend, self._client

            pool_size = max(10, self._concurrency)
            try:
                from curl_cffi.requests import AsyncSession

                self._client = AsyncSession(
                    impersonate="chrome",
                    timeout=self._timeout,
                    headers=self._headers,
                    max_clients=pool_size,
                )
                self._backend = "curl_cffi"
            except ImportError:
                import httpx

                self._client = httpx.AsyncClient(
                    timeout=self._timeout,
                    headers={
                        "User-Agent": (
                            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                            "AppleWebKit/537.36 (KHTML, like Gecko) "
                            "Chrome/131.0.0.0 Safari/537.36"
                        ),
                        **self._headers,
                    },
                    limits=httpx.Limits(
                        max_connections=pool_size,
                        max_keepalive_connections=pool_size,
                    ),
                    follow_redirects=True,
                )
                self._backend = "httpx"

        return self._backend, self._client

    async def _respect_rate_limit(self) -> None:
        if self._rate_limit_delay <= 0:
            return
        async with self._rate_lock:
            now = time.monotonic()
            wait_for = self._last_request_at + self._rate_limit_delay - now
            if wait_for > 0:
                await asyncio.sleep(wait_for)
            self._last_request_at = time.monotonic()

    async def _request(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> tuple[bytes, dict[str, str]]:
        backend, client = await self._ensure_client()
        merged_headers = dict(headers) if headers else None

        last_exc: Exception | None = None
        async with self._semaphore:
            for attempt in range(1, self._max_retries + 1):
                await self._respect_rate_limit()
                try:
                    if backend == "curl_cffi":
                        resp = await client.get(  # type: ignore[attr-defined]
                            url,
                            headers=merged_headers,
                            allow_redirects=True,
                        )
                        status = int(resp.status_code)
                        content = bytes(resp.content)
                        resp_headers = {k.lower(): str(v) for k, v in resp.headers.items()}
                    else:
                        resp = await client.get(  # type: ignore[attr-defined]
                            url,
                            headers=merged_headers,
                        )
                        status = int(resp.status_code)
                        content = bytes(resp.content)
                        resp_headers = {k.lower(): str(v) for k, v in resp.headers.items()}

                    if status == 429 or 500 <= status < 600:
                        raise FetchError(f"HTTP {status} for {url}")
                    if status >= 400:
                        raise FetchError(f"HTTP {status} for {url}")
                    return content, resp_headers
                except FetchError as exc:
                    last_exc = exc
                    # Do not retry permanent 4xx errors other than 429.
                    if "HTTP 4" in str(exc) and "HTTP 429" not in str(exc):
                        break
                except Exception as exc:
                    last_exc = exc

                if attempt < self._max_retries:
                    await asyncio.sleep(min(8.0, 0.75 * (2 ** (attempt - 1))))

        raise FetchError(f"Failed to fetch {url}: {last_exc}") from last_exc

    async def get_text(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        encoding: str | None = None,
    ) -> str:
        content, resp_headers = await self._request(url, headers=headers)
        ctype = resp_headers.get("content-type", "")
        header_enc = None
        if "charset=" in ctype.lower():
            header_enc = ctype.lower().split("charset=")[-1].split(";")[0].strip()
        return decode_html_bytes(content, header_encoding=header_enc, forced_encoding=encoding)

    async def get_bytes(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> tuple[bytes, str]:
        content, resp_headers = await self._request(url, headers=headers)
        ctype = resp_headers.get("content-type", "application/octet-stream").split(";")[0].strip()
        return content, ctype

    async def close(self) -> None:
        if self._client is not None:
            close_fn = getattr(self._client, "close", None) or getattr(
                self._client, "aclose", None
            )
            if close_fn is not None:
                res = close_fn()
                if asyncio.iscoroutine(res):
                    await res
            self._client = None


class BrowserFetcher(Fetcher):
    """Optional Playwright headless browser fetcher for JS/anti-bot protected sites."""

    def __init__(
        self,
        *,
        concurrency: int = 2,
        rate_limit_delay: float = 0.5,
        timeout: float = 30.0,
    ) -> None:
        self._semaphore = asyncio.Semaphore(max(1, concurrency))
        self._rate_limit_delay = max(0.0, rate_limit_delay)
        self._timeout_ms = int(timeout * 1000)
        self._pw: object | None = None
        self._browser: object | None = None
        self._http_fallback = HttpFetcher(
            concurrency=concurrency, rate_limit_delay=rate_limit_delay
        )

    async def _ensure_browser(self) -> object:
        if self._browser is not None:
            return self._browser
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise RuntimeError(
                "This site requires browser automation. Install Playwright with:\n"
                '  pip install "novel-scrapers[browser]"\n'
                "  playwright install chromium"
            ) from exc

        self._pw = await async_playwright().start()
        self._browser = await self._pw.chromium.launch(headless=True)  # type: ignore[attr-defined]
        return self._browser

    async def get_text(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        encoding: str | None = None,
    ) -> str:
        browser = await self._ensure_browser()
        async with self._semaphore:
            if self._rate_limit_delay > 0:
                await asyncio.sleep(self._rate_limit_delay)
            page = await browser.new_page(  # type: ignore[attr-defined]
                extra_http_headers=dict(headers) if headers else None
            )
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=self._timeout_ms)
                return str(await page.content())
            finally:
                await page.close()

    async def get_bytes(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> tuple[bytes, str]:
        return await self._http_fallback.get_bytes(url, headers=headers)

    async def close(self) -> None:
        await self._http_fallback.close()
        if self._browser is not None:
            await self._browser.close()  # type: ignore[attr-defined]
            self._browser = None
        if self._pw is not None:
            await self._pw.stop()  # type: ignore[attr-defined]
            self._pw = None
