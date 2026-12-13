# novel-scrapers

A plugin-based web novel scraper and e-reader exporter built with Python 3.12+. Scrape novels from supported sites into a local SQLite library cache and export clean **EPUB**, **PRC**, **PDF**, **MOBI**, or **AZW3** files for Kindle, Kobo, and other e-readers.

## Table of Contents

- [Installation](#installation)
- [Quick Start](#quick-start)
- [Selecting Chapters (All, Specific, Ranges)](#selecting-chapters-all-specific-ranges)
- [Output Formats & Setting a Default Output Folder](#output-formats--setting-a-default-output-folder)
- [Resuming, Updating, and Offline Re-Export](#resuming-updating-and-offline-re-export)
- [Handling Domain / Mirror Changes](#handling-domain--mirror-changes)
- [CLI Command Reference](#cli-command-reference)
- [Configuration & Environment Variables](#configuration--environment-variables)
- [Writing a New Site Plugin](#writing-a-new-site-plugin)

---

## Installation

Requires **Python 3.12+**.

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -e .
```

This installs both `novel-scraper` and its short alias `nscrape`.

### Optional: Browser Automation (for JS / Cloudflare-gated plugins)

```powershell
pip install -e ".[browser]"
playwright install chromium
```

### Optional: Calibre (for AZW3 or enhanced PRC / PDF conversion)

**EPUB**, **PDF**, **PRC**, and **MOBI** all work out-of-the-box using native Python exporters with zero external tools required:
- **EPUB**: Pure-Python EPUB3 generator (`zipfile`).
- **PDF**: Native Python PDF generator via `reportlab` (A5 e-reader layout, CJK fonts, embedded cover, clickable outline bookmarks).
- **PRC / MOBI**: Pure-Python Mobipocket (PalmDOC + MOBI6 + EXTH + `filepos` TOC) writer.

If [Calibre](https://calibre-ebook.com/download) (`ebook-convert`) is installed, `novel-scrapers` uses it automatically for **PRC**, **PDF**, **MOBI**, and **AZW3** (and falls back to the native Python exporters for PDF/PRC/MOBI whenever Calibre is not found; **AZW3** requires Calibre). `novel-scrapers` checks:
1. `calibre_path` in `config.toml` (or `NOVEL_SCRAPERS_CALIBRE_PATH`)
2. `ebook-convert` on your system `PATH`
3. Standard Windows install paths (`C:\Program Files\Calibre2\ebook-convert.exe`, `C:\Program Files (x86)\Calibre2\ebook-convert.exe`, `%LOCALAPPDATA%\Programs\Calibre2\ebook-convert.exe`)

---

## Quick Start

```powershell
# Scrape all chapters of a novel to EPUB
novel-scraper scrape https://www.xbanxia.cc/books/255694.html

# Scrape only chapters 1 to 10 to a specific folder
novel-scraper scrape https://www.xbanxia.cc/books/255694.html -c 1-10 -o D:\Ebooks

# Export EPUB, PRC, and PDF at the same time
novel-scraper scrape https://www.xbanxia.cc/books/255694.html -f epub,prc,pdf
```

---

## Selecting Chapters (All, Specific, Ranges)

Use `--chapters` / `-c` to choose which chapters to download and export. Indices are **1-based** and **inclusive**, matching the order listed in the novel's table of contents.

| Goal | Command |
| :--- | :--- |
| **Scrape all chapters** | Omit `-c`: `novel-scraper scrape <url>` |
| **Specific chapters** (1, 3, and 5) | `novel-scraper scrape <url> -c 1,3,5` |
| **A single chapter** (chapter 7) | `novel-scraper scrape <url> -c 7` |
| **A range** (chapters 1 through 50) | `novel-scraper scrape <url> -c 1-50` |
| **From a chapter to the end** (100 to last) | `novel-scraper scrape <url> -c 100-` |
| **From the start to a chapter** (1 to 20) | `novel-scraper scrape <url> -c -20` |
| **Combined** (1, 3, and 10 through 25) | `novel-scraper scrape <url> -c 1,3,10-25` |

> **Tip:** Some novels include a front-matter entry like `作品相關` as item `#1` in the table of contents, making `第1章` item `#2`. Also, if you pass a chapter URL (e.g. `https://www.xbanxia.cc/books/255694/43355892.html`) to `xbanxia`, it automatically resolves to the novel's index page.

---

## Output Formats & Setting a Default Output Folder

Exported files are named `<Title> - <Author>.<ext>` (sanitized for Windows filenames).

### Choosing Formats (`--format` / `-f`)

- Default format is `epub` (configurable via `default_formats` in `config.toml`).
- Supported formats: `epub`, `prc`, `pdf`, `mobi`, `azw3`.
- Pass multiple formats comma-separated or by repeating `-f`:
  ```powershell
  novel-scraper scrape <url> -f epub,prc,pdf
  novel-scraper scrape <url> -f epub -f pdf
  ```
- Use `--no-export` if you only want to download chapters into the local cache without creating an e-book yet.

### Setting a Default Output Folder

By default, e-books are written to your current working directory (`.`). You can set a permanent default folder in three ways (in order of precedence):

1. **Per-command flag (`-o` / `--output`)** — always wins for that run:
   ```powershell
   novel-scraper scrape <url> -o "D:\Ebooks\Novels"
   ```
2. **`config.toml` (`default_output_dir`)** — recommended for a permanent default:
   First, initialize your config file and see where it lives:
   ```powershell
   novel-scraper config --init
   ```
   Open the printed `config.toml` path (typically `%APPDATA%\novel-scrapers\config.toml` on Windows) and set:
   ```toml
   default_output_dir = "D:/Ebooks"
   default_formats = ["epub"]
   ```
   *(Use forward slashes `/` or escaped backslashes `\\` in TOML strings.)*
3. **Environment variable (`NOVEL_SCRAPERS_OUTPUT_DIR`)** — overrides `config.toml` when `-o` is omitted:
   ```powershell
   $env:NOVEL_SCRAPERS_OUTPUT_DIR = "D:\Ebooks"
   ```

Run `novel-scraper config` at any time to verify the active `Default output` path.

---

## Resuming, Updating, and Offline Re-Export

Every downloaded chapter is saved immediately to your local SQLite cache (`library.db`).

- **Resume an interrupted scrape:** Run the same `scrape` command again. Already-downloaded chapters are automatically skipped (`reused from cache`), and only missing chapters are fetched.
- **Re-download from scratch:** Add `--force` to re-fetch chapters and the cover image.
- **Update an ongoing novel** (fetch newly published chapters):
  ```powershell
  # Look up the novel_key or title in your cache
  novel-scraper library

  # Update by novel_key (e.g. xbanxia:255694) or by title
  novel-scraper update xbanxia:255694
  ```
- **Offline re-export** (convert a cached novel to PRC/PDF/EPUB or a different chapter subset without hitting the website):
  ```powershell
  novel-scraper export xbanxia:255694 -f prc,pdf
  novel-scraper export xbanxia:255694 -c 1-50 -f epub -o D:\Ebooks\Part1
  ```

---

## Handling Domain / Mirror Changes

Web novel sites frequently move to new domains. `novel-scrapers` supports 3-layer domain routing so you can keep scraping without editing code, and your cached chapters remain intact (keyed by `<site_id>:<novel_id>`):

1. **One-off CLI override (`--site` / `-s`):**
   ```powershell
   novel-scraper scrape https://new-mirror.example/books/255694.html --site xbanxia
   ```
   When updating a cached novel whose domain changed:
   ```powershell
   novel-scraper update xbanxia:255694 --url https://new-mirror.example/books/255694.html
   ```
2. **Permanent domain override in `config.toml`:**
   ```toml
   [domains]
   xbanxia = ["xbanxia.cc", "new-mirror.example"]
   ```

---

## CLI Command Reference

| Command | Description |
| :--- | :--- |
| `novel-scraper scrape <url>` | Scrape novel metadata & chapters into cache and export e-book(s). Options: `-f/--format`, `-c/--chapters`, `-s/--site`, `-o/--output`, `--force`, `--concurrency`, `--delay`, `--no-export`, `--config`. |
| `novel-scraper update <novel>` | Refresh TOC for a cached novel (`novel_key`, URL, or title) and download new/missing chapters. Options: `--url`, `-s/--site`, `-f/--format`, `-c/--chapters`, `-o/--output`, `--force`, `--no-export`, `--config`. |
| `novel-scraper export <novel>` | Re-export a cached novel offline. Options: `-f/--format`, `-c/--chapters`, `-o/--output`, `--config`. |
| `novel-scraper plugins` | List all discovered site plugins, their source (`builtin`, `user:...`, `entry-point:...`), domains, and browser requirement. |
| `novel-scraper library` | List all cached novels with `fetched/total` chapter counts. |
| `novel-scraper config` | Display active config path, cache DB, plugins directory, default output directory, and Calibre detection. Pass `--init` to create `config.toml` and the `plugins` directory. |

Global option: pass `--verbose` / `-v` before any command (e.g. `novel-scraper -v scrape <url>`) to see detailed HTTP, cover download, and plugin-loading diagnostics.

---

## Configuration & Environment Variables

### `config.toml` Example

```toml
# Path to Calibre's ebook-convert executable (required only for PRC / PDF / MOBI / AZW3).
# calibre_path = "C:/Program Files/Calibre2/ebook-convert.exe"

# Default export formats when --format is omitted.
default_formats = ["epub"]

# Default directory where exported e-books are saved when --output / -o is omitted.
# default_output_dir = "D:/Ebooks"

# Optional global overrides for scraper concurrency and polite delay (seconds).
# default_concurrency = 4
# default_delay = 0.25

# Optional CJK font family name (for Calibre) or .ttf/.otf/.ttc font file path (for native PDF).
# pdf_font_family = "Noto Serif CJK TC"
# pdf_font_path = "C:/Windows/Fonts/msjh.ttc"

# Per-site mirror/domain overrides when a site changes URL.
[domains]
# xbanxia = ["xbanxia.cc", "xbanxia.org"]
```

### Environment Variables

- `NOVEL_SCRAPERS_CONFIG` — custom path to `config.toml`
- `NOVEL_SCRAPERS_DATA_DIR` — custom directory for `library.db`
- `NOVEL_SCRAPERS_PLUGINS_DIR` — custom directory for external `.py` plugins
- `NOVEL_SCRAPERS_OUTPUT_DIR` — default export directory when `-o` is omitted
- `NOVEL_SCRAPERS_CALIBRE_PATH` — path to `ebook-convert`
- `NOVEL_SCRAPERS_PDF_FONT_PATH` — path to a `.ttf`/`.otf`/`.ttc` font file for native PDF export

---

## Writing a New Site Plugin

> **Security Note:** External `.py` plugins in your plugins directory execute Python code with your local user privileges during scraping commands (`scrape`, `update`, `plugins`). Only install plugins you wrote or trust. Offline commands (`export`, `library`) do not load external plugins.

Plugins are discovered automatically from three places:
1. **Built-in plugins:** `src/novel_scrapers/plugins/*.py`
2. **User plugins folder:** drop any `.py` file into your `Plugins dir` (check `novel-scraper config`)
3. **Installed Python packages:** entry-point group `novel_scrapers.plugins` in `pyproject.toml`

Create a subclass of `BaseScraper` and implement `parse_novel` and `parse_chapter`:

```python
from novel_scrapers.base import BaseScraper
from novel_scrapers.models import ChapterContent, ChapterRef, NovelInfo
from novel_scrapers.parser import HtmlDocument, clone_element


class MySiteScraper(BaseScraper):
    site_id = "mysite"
    name = "My Novel Site"
    default_domains = ("mysite.com",)
    language = "zh-Hant"
    concurrency = 4
    rate_limit_delay = 0.25

    def parse_novel(self, doc: HtmlDocument, url: str) -> NovelInfo:
        title = doc.text_of("h1.book-title")
        author = doc.text_of("span.author")
        chapters = [
            ChapterRef(
                index=i + 1,
                chapter_id=self.extract_chapter_id(href),
                title=a.text_content().strip(),
                url=href,
            )
            for i, a in enumerate(doc.select("ul.chapter-list a"))
            if (href := doc.resolve_url(a.get("href")))
        ]
        return NovelInfo(
            site_id=self.site_id,
            site_novel_id=self.extract_novel_id(url),
            source_url=url,
            title=title,
            author=author,
            chapters=chapters,
        )

    def parse_chapter(self, doc: HtmlDocument, url: str) -> ChapterContent:
        title = doc.text_of("h1.chapter-title")
        body = clone_element(doc.select_one("div#chapter-content"))
        doc.remove_elements(body, ("script", "div.ads"))
        return ChapterContent(title=title, paragraphs=doc.extract_paragraphs(body))
```

### Advanced Plugin Hooks

- **Multi-page chapters:** Return `ChapterContent(title=..., paragraphs=..., next_page_url=next_url)` and `BaseScraper.fetch_chapter` will automatically follow and merge pages (up to 20 pages).
- **Custom site watermarks:** Override `site_cleanup_patterns(self) -> list[str]` to strip regex-matched noise lines.
- **JS-rendered / anti-bot sites:** Set `requires_browser = True` on your subclass to use Playwright (`BrowserFetcher`).
- **JSON APIs or multi-page TOCs:** Override `async def fetch_novel(self, url: str, fetcher: Fetcher) -> NovelInfo` or `async def fetch_chapter(self, chapter: ChapterRef, fetcher: Fetcher) -> ChapterContent`.

---

## Disclaimer

This tool is intended for personal archiving and offline e-reader reading of publicly accessible web novels. Please respect site rate limits, target site terms of service, and author copyrights.

