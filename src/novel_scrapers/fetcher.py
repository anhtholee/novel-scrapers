"""HTTP and optional browser fetching layer with retries, URL validation, and rate limiting."""

from __future__ import annotations

import asyncio
import ipaddress
import re
import time
from abc import ABC, abstractmethod
from collections.abc import Mapping
from urllib.parse import urlparse

_META_CHARSET_RE = re.compile(
    rb"""<meta[^>]+charset=["']?([a-zA-Z0-9_-]+)["']?""",
    re.IGNORECASE,
)

DEFAULT_MAX_RESPONSE_BYTES = 10 * 1024 * 1024  # 10 MB

DEFAULT_HEADERS: dict[str, str] = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-TW,zh;q=0.9,zh-CN;q=0.8,en-US;q=0.7,en;q=0.6",
    "Cache-Control": "no-cache",
}


class FetchError(RuntimeError):
    """Raised when fetching a URL fails or is rejected by URL/size policy."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retryable: bool = True,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable


def validate_url(url: str, *, allow_private: bool = False) -> None:
    """Ensure URL uses http/https and does not point to a local/private IP literal."""
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").strip().lower()
    if scheme not in {"http", "https"} or not host:
        raise FetchError(f"Unsupported or invalid URL: {url}", retryable=False)

    if allow_private:
        return

    if host == "localhost" or host.endswith(".localhost"):
        raise FetchError(f"Blocked local hostname URL: {url}", retryable=False)

    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return

    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        raise FetchError(f"Blocked non-public IP URL: {url}", retryable=False)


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
        max_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        allow_private_urls: bool = False,
        default_headers: Mapping[str, str] | None = None,
    ) -> None:
        self._concurrency = max(1, concurrency)
        self._semaphore = asyncio.Semaphore(self._concurrency)
        self._rate_limit_delay = max(0.0, rate_limit_delay)
        self._max_retries = max(1, max_retries)
        self._timeout = timeout
        self._max_bytes = max(1024, max_bytes)
        self._allow_private_urls = allow_private_urls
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
        validate_url(url, allow_private=self._allow_private_urls)
        backend, client = await self._ensure_client()
        merged_headers = dict(headers) if headers else None

        last_exc: Exception | None = None
        async with self._semaphore:
            for attempt in range(1, self._max_retries + 1):
                await self._respect_rate_limit()
                try:
                    kwargs: dict[str, object] = {"headers": merged_headers}
                    if backend == "curl_cffi":
                        kwargs["allow_redirects"] = True
                    resp = await client.get(url, **kwargs)  # type: ignore[attr-defined]

                    final_url = getattr(resp, "url", None)
                    if final_url:
                        validate_url(str(final_url), allow_private=self._allow_private_urls)

                    status = int(resp.status_code)
                    resp_headers = {k.lower(): str(v) for k, v in resp.headers.items()}

                    raw_len = resp_headers.get("content-length")
                    if raw_len and raw_len.isdigit() and int(raw_len) > self._max_bytes:
                        raise FetchError(
                            f"Response Content-Length ({raw_len} bytes) exceeds limit "
                            f"({self._max_bytes}) for {url}",
                            retryable=False,
                        )

                    if status == 429 or 500 <= status < 600:
                        raise FetchError(
                            f"HTTP {status} for {url}", status_code=status, retryable=True
                        )
                    if status >= 400:
                        raise FetchError(
                            f"HTTP {status} for {url}", status_code=status, retryable=False
                        )

                    content = bytes(resp.content)
                    if len(content) > self._max_bytes:
                        raise FetchError(
                            f"Response size ({len(content)} bytes) exceeds limit "
                            f"({self._max_bytes}) for {url}",
                            retryable=False,
                        )
                    return content, resp_headers
                except FetchError as exc:
                    last_exc = exc
                    if not exc.retryable:
                        break
                except Exception as exc:
                    last_exc = exc

                if attempt < self._max_retries:
                    await asyncio.sleep(min(8.0, 0.75 * (2 ** (attempt - 1))))

        if isinstance(last_exc, FetchError) and not last_exc.retryable:
            raise last_exc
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
        allow_private_urls: bool = False,
    ) -> None:
        self._semaphore = asyncio.Semaphore(max(1, concurrency))
        self._rate_limit_delay = max(0.0, rate_limit_delay)
        self._timeout_ms = int(timeout * 1000)
        self._allow_private_urls = allow_private_urls
        self._pw: object | None = None
        self._browser: object | None = None
        self._browser_lock = asyncio.Lock()
        self._rate_lock = asyncio.Lock()
        self._last_request_at = 0.0
        self._http_fallback = HttpFetcher(
            concurrency=concurrency,
            rate_limit_delay=rate_limit_delay,
            allow_private_urls=allow_private_urls,
        )

    async def _ensure_browser(self) -> object:
        if self._browser is not None:
            return self._browser
        async with self._browser_lock:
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

    async def _respect_rate_limit(self) -> None:
        if self._rate_limit_delay <= 0:
            return
        async with self._rate_lock:
            now = time.monotonic()
            wait_for = self._last_request_at + self._rate_limit_delay - now
            if wait_for > 0:
                await asyncio.sleep(wait_for)
            self._last_request_at = time.monotonic()

    async def get_text(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        encoding: str | None = None,
    ) -> str:
        validate_url(url, allow_private=self._allow_private_urls)
        browser = await self._ensure_browser()
        async with self._semaphore:
            await self._respect_rate_limit()
            page = await browser.new_page(  # type: ignore[attr-defined]
                extra_http_headers=dict(headers) if headers else None
            )
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=self._timeout_ms)
                if page.url:
                    validate_url(str(page.url), allow_private=self._allow_private_urls)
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
