"""Integration tests for ScraperEngine and CLI commands using mocked HTTP fetcher."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from novel_scrapers.cli import app
from novel_scrapers.config import load_config
from novel_scrapers.engine import ScraperEngine
from novel_scrapers.fetcher import Fetcher, FetchError, HttpFetcher
from novel_scrapers.registry import PluginRegistry
from novel_scrapers.storage import NovelStore

_NOVEL_HTML = """\
<!DOCTYPE html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>測試小說</title></head>
<body>
  <div class="book-intro">
    <div class="book-img">
      <img class="lazy" src="/static/nocover.jpg" data-original="https://image.xbanxia.cc/1/1s.jpg"/>
    </div>
    <div class="book-describe">
      <h1>測試小說名稱</h1>
      <p>作者︰<a href="/author/a/">測試作者</a></p>
      <p>類型︰科幻網游</p>
      <p>狀態︰連載中</p>
      <div class="describe-html">
        <div id="bn-0"><script>bad()</script></div>
        <span style="color:red">如有惡意廣告，請發送至...</span>
        <p>這是簡介第一段。<br/>這是簡介第二段。</p>
      </div>
    </div>
  </div>
  <div class="book-list">
    <ul>
      <li><a href="/books/999/1001.html" title="第1章 開端">第1章 開端</a></li>
      <li><a href="/books/999/1002.html" title="第2章 繼續">第2章 繼續</a></li>
      <li><a href="/books/999/1003.html" title="第3章 發展">第3章 發展</a></li>
    </ul>
  </div>
</body>
</html>
"""


def _chapter_html(title: str, body: str) -> str:
    return f"""\
<!DOCTYPE html>
<html>
<head><meta charset="utf-8"></head>
<body>
  <article class="post">
    <header><h1 id="nr_title">{title}</h1></header>
    <div id="nr1">
      {body}<br /><br />
      <span>半夏小說，快樂很多</span><br />
      <div id="bn-1"><div id="bn-1"></div>
        <div class="outbt"><a href="#" id="complaint-button">錯誤提交</a></div>
        <div id="complaint-form-container"><form><label>問題類型:</label></form></div>
    </div>
  </article>
</body>
</html>
"""


class FakeFetcher(Fetcher):
    def __init__(self, responses: dict[str, str]) -> None:
        self.responses = responses
        self.requested_urls: list[str] = []

    async def get_text(self, url: str, *, headers=None, encoding=None) -> str:
        self.requested_urls.append(url)
        if url not in self.responses:
            raise RuntimeError(f"Unexpected URL: {url}")
        return self.responses[url]

    async def get_bytes(self, url: str, *, headers=None) -> tuple[bytes, str]:
        self.requested_urls.append(url)
        return (b"\xff\xd8\xff\xe0FAKEJPEG", "image/jpeg")

    async def close(self) -> None:
        return None


@pytest.mark.asyncio
async def test_engine_scrape_resume_and_update(tmp_path: Path) -> None:
    cfg = load_config(tmp_path / "missing.toml")
    cfg.data_dir = tmp_path / "data"
    cfg.cache_db = cfg.data_dir / "library.db"
    registry = PluginRegistry(cfg)
    store = NovelStore(cfg.cache_db)
    engine = ScraperEngine(cfg, registry, store)

    responses = {
        "https://www.xbanxia.cc/books/999.html": _NOVEL_HTML,
        "https://www.xbanxia.cc/books/999/1001.html": _chapter_html("第1章 開端", "第一章正文。"),
        "https://www.xbanxia.cc/books/999/1002.html": _chapter_html("第2章 繼續", "第二章正文。"),
        "https://www.xbanxia.cc/books/999/1003.html": _chapter_html("第3章 發展", "第三章正文。"),
    }
    fake_fetcher = FakeFetcher(responses)

    with patch.object(engine, "_build_fetcher", return_value=fake_fetcher):
        rec1, stats1 = await engine.scrape(
            "https://www.xbanxia.cc/books/999.html",
            chapters_spec="1-2",
        )

    assert stats1.downloaded == 2
    assert stats1.cached_skipped == 0
    assert rec1.chapters[0].is_fetched is True
    assert rec1.chapters[1].is_fetched is True
    assert rec1.chapters[2].is_fetched is False

    # Now update/resume requesting 1-3: chapters 1 and 2 must NOT be re-fetched!
    fake_fetcher.requested_urls.clear()
    with patch.object(engine, "_build_fetcher", return_value=fake_fetcher):
        rec2, stats2 = await engine.update("xbanxia:999", chapters_spec="1-3")

    assert stats2.cached_skipped == 2
    assert stats2.downloaded == 1
    assert "https://www.xbanxia.cc/books/999/1001.html" not in fake_fetcher.requested_urls
    assert "https://www.xbanxia.cc/books/999/1002.html" not in fake_fetcher.requested_urls
    assert "https://www.xbanxia.cc/books/999/1003.html" in fake_fetcher.requested_urls
    assert rec2.chapters[2].is_fetched is True


@pytest.mark.asyncio
async def test_engine_fetches_chapters_concurrently(tmp_path: Path) -> None:
    cfg = load_config(tmp_path / "missing.toml")
    cfg.data_dir = tmp_path / "data"
    cfg.cache_db = cfg.data_dir / "library.db"
    registry = PluginRegistry(cfg)
    store = NovelStore(cfg.cache_db)
    engine = ScraperEngine(cfg, registry, store)

    toc_html = """\
<!DOCTYPE html>
<html><head><meta charset="utf-8"></head><body>
  <div class="book-describe"><h1>並發測試</h1><p>作者︰測試</p></div>
  <div class="book-list"><ul>
    <li><a href="/books/888/1.html">第1章</a></li>
    <li><a href="/books/888/2.html">第2章</a></li>
    <li><a href="/books/888/3.html">第3章</a></li>
    <li><a href="/books/888/4.html">第4章</a></li>
    <li><a href="/books/888/5.html">第5章</a></li>
    <li><a href="/books/888/6.html">第6章</a></li>
  </ul></div>
</body></html>
"""

    class ConcurrentFakeFetcher(Fetcher):
        def __init__(self) -> None:
            self.in_flight = 0
            self.max_in_flight = 0

        async def get_text(self, url: str, *, headers=None, encoding=None) -> str:
            if url.endswith("888.html"):
                return toc_html
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
            try:
                await asyncio.sleep(0.05)
                ch_num = url.rsplit("/", 1)[-1].split(".")[0]
                return _chapter_html(f"第{ch_num}章", f"第{ch_num}章內容。")
            finally:
                self.in_flight -= 1

        async def get_bytes(self, url: str, *, headers=None) -> tuple[bytes, str]:
            return (b"", "image/jpeg")

        async def close(self) -> None:
            return None

    fake = ConcurrentFakeFetcher()
    with patch.object(engine, "_build_fetcher", return_value=fake):
        record, stats = await engine.scrape(
            "https://www.xbanxia.cc/books/888.html",
            concurrency=4,
            delay=0.0,
        )

    assert stats.downloaded == 6
    assert all(ch.is_fetched for ch in record.chapters)
    assert fake.max_in_flight >= 3


def test_cli_plugins_config_and_export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVEL_SCRAPERS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("NOVEL_SCRAPERS_CONFIG", str(tmp_path / "cfg" / "config.toml"))
    monkeypatch.setenv("NOVEL_SCRAPERS_PLUGINS_DIR", str(tmp_path / "cfg" / "plugins"))

    runner = CliRunner()

    res_plugins = runner.invoke(app, ["plugins"])
    assert res_plugins.exit_code == 0
    assert "xbanxia" in res_plugins.stdout

    res_cfg = runner.invoke(app, ["config", "--init"])
    assert res_cfg.exit_code == 0
    assert (tmp_path / "cfg" / "config.toml").is_file()

    # Pre-populate cache and test offline `export` + `library` CLI commands
    store = NovelStore(tmp_path / "data" / "library.db")
    from novel_scrapers.models import ChapterRef, NovelInfo

    rec = store.upsert_novel_index(
        NovelInfo(
            site_id="xbanxia",
            site_novel_id="999",
            source_url="https://www.xbanxia.cc/books/999.html",
            title="離線測試書",
            author="測試者",
            chapters=[ChapterRef(1, "1001", "第1章", "https://www.xbanxia.cc/books/999/1001.html")],
        )
    )
    store.save_chapter_content(rec.novel_key, 1, "第1章", "<p>內容段落。</p>", "內容段落。")

    res_lib = runner.invoke(app, ["library"])
    assert res_lib.exit_code == 0
    assert "xbanxia:999" in res_lib.stdout

    out_dir = tmp_path / "out"
    res_exp = runner.invoke(app, ["export", "xbanxia:999", "-f", "epub", "-o", str(out_dir)])
    assert res_exp.exit_code == 0
    assert (out_dir / "離線測試書 - 測試者.epub").is_file()

    # Verify default_output_dir in config.toml is used when -o is omitted
    default_out = tmp_path / "default_ebooks"
    cfg_path = tmp_path / "cfg" / "config.toml"
    cfg_path.write_text(f'default_output_dir = "{default_out.as_posix()}"\n', encoding="utf-8")

    # Offline export must not instantiate PluginRegistry / load external plugins.
    with patch("novel_scrapers.cli.PluginRegistry", side_effect=AssertionError("should not run")):
        res_default_exp = runner.invoke(app, ["export", "xbanxia:999", "-f", "epub"])
    assert res_default_exp.exit_code == 0
    assert (default_out / "離線測試書 - 測試者.epub").is_file()


@pytest.mark.asyncio
async def test_http_fetcher_size_limit_and_non_retry_404() -> None:
    calls = 0

    class _FakeResp:
        def __init__(self, status: int, content: bytes) -> None:
            self.status_code = status
            self.content = content
            self.headers = {"content-type": "text/html; charset=utf-8"}
            self.url = "https://example.com/ch1.html"

    class _FakeClient:
        async def get(self, url: str, **kwargs: object) -> _FakeResp:
            nonlocal calls
            calls += 1
            if "404" in url:
                return _FakeResp(404, b"not found")
            return _FakeResp(200, b"x" * 2048)

        async def close(self) -> None:
            return None

    fetcher = HttpFetcher(max_retries=3, rate_limit_delay=0.0, max_bytes=1024)
    fetcher._client = _FakeClient()
    fetcher._backend = "curl_cffi"

    with pytest.raises(FetchError) as exc_404:
        await fetcher.get_text("https://example.com/404")
    assert exc_404.value.status_code == 404
    assert calls == 1  # 404 must not be retried

    with pytest.raises(FetchError, match="exceeds limit"):
        await fetcher.get_text("https://example.com/big")
