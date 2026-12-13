"""Typer + Rich CLI for novel-scrapers."""

from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import typer
from rich.console import Console
from rich.progress import BarColumn, MofNCompleteColumn, Progress, SpinnerColumn, TextColumn
from rich.table import Table

from novel_scrapers.config import AppConfig, ensure_default_config, load_config
from novel_scrapers.engine import ProgressCallback, ScraperEngine, ScrapeStats
from novel_scrapers.exporters import ExporterUnavailableError, export_novel
from novel_scrapers.exporters.calibre import find_calibre
from novel_scrapers.models import NovelRecord
from novel_scrapers.registry import PluginNotFoundError, PluginRegistry
from novel_scrapers.storage import NovelStore, parse_chapter_range


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass


app = typer.Typer(
    name="novel-scraper",
    help="Scrape web novels via site plugins and export to EPUB, PRC, or PDF.",
    no_args_is_help=True,
)
console = Console()
err_console = Console(stderr=True)


@app.callback()
def main(
    verbose: bool = typer.Option(
        False,
        "--verbose",
        "-v",
        help="Enable debug logging for HTTP, cover downloads, and plugin loading.",
    ),
) -> None:
    """Configure console UTF-8 output and logging level."""
    _configure_stdio()
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )


def _parse_formats(raw_formats: list[str] | None, config: AppConfig) -> list[str]:
    if not raw_formats:
        return list(config.default_formats)
    parsed: list[str] = []
    for item in raw_formats:
        for part in item.split(","):
            fmt = part.strip().lower().lstrip(".")
            if fmt and fmt not in parsed:
                parsed.append(fmt)
    return parsed or list(config.default_formats)


def _build_scrape_services(
    config_file: Path | None = None,
) -> tuple[AppConfig, PluginRegistry, NovelStore, ScraperEngine]:
    config = load_config(config_file)
    registry = PluginRegistry(config)
    store = NovelStore(config.cache_db)
    engine = ScraperEngine(config, registry, store)
    return config, registry, store, engine


def _report_scrape_summary(record: NovelRecord, stats: ScrapeStats) -> None:
    console.print(
        f"[bold green]Cached:[/bold green] {record.title} "
        f"({record.author or 'Unknown'}) — "
        f"{stats.downloaded} downloaded, {stats.cached_skipped} reused from cache, "
        f"{len(stats.failed)} failed (total chapters in TOC: {len(record.chapters)})."
    )
    if stats.failed:
        err_console.print("[yellow]Failed chapters (re-run scrape/update to retry):[/yellow]")
        for idx, ch_title, reason in stats.failed[:10]:
            err_console.print(f"  - #{idx} {ch_title}: {reason}")
        if len(stats.failed) > 10:
            err_console.print(f"  ... and {len(stats.failed) - 10} more.")


def _run_export(
    record: NovelRecord,
    formats: list[str],
    output_dir: Path,
    config: AppConfig,
    chapters_spec: str | None,
) -> None:
    indices = (
        parse_chapter_range(chapters_spec, len(record.chapters))
        if chapters_spec
        else None
    )
    results = export_novel(
        record,
        formats=formats,
        output_dir=output_dir,
        config=config,
        chapter_indices=indices,
    )
    for res in results:
        console.print(
            f"[bold cyan]Exported {res.format.upper()} ({res.backend}):[/bold cyan] {res.path}"
        )


def _run_scrape_and_export(
    *,
    initial_status: str,
    coro_factory: Callable[
        [ProgressCallback], Coroutine[Any, Any, tuple[NovelRecord, ScrapeStats]]
    ],
    formats: list[str],
    output: Path | None,
    config: AppConfig,
    chapters: str | None,
    no_export: bool,
) -> None:
    try:
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            MofNCompleteColumn(),
            console=console,
        ) as progress:
            task_id = progress.add_task(initial_status, total=None)

            def on_progress(done: int, total: int, label: str) -> None:
                progress.update(task_id, total=total, completed=done, description=label[:45])

            record, stats = asyncio.run(coro_factory(on_progress))
    except (LookupError, PluginNotFoundError, ValueError, RuntimeError) as exc:
        err_console.print(f"[bold red]Error:[/bold red] {exc}")
        raise typer.Exit(code=1) from exc

    _report_scrape_summary(record, stats)

    if not no_export:
        target_output = output or config.default_output_dir or Path(".")
        try:
            _run_export(record, formats, target_output, config, chapters)
        except (ExporterUnavailableError, ValueError, RuntimeError) as exc:
            err_console.print(f"[bold red]Export error:[/bold red] {exc}")
            raise typer.Exit(code=1) from exc


@app.command()
def scrape(
    url: str = typer.Argument(..., help="Novel index URL (or chapter URL if plugin supports it)."),
    format: list[str] | None = typer.Option(
        None,
        "--format",
        "-f",
        help="Output format(s): epub, prc, pdf, mobi, azw3 (comma-separated or repeatable).",
    ),
    chapters: str | None = typer.Option(
        None,
        "--chapters",
        "-c",
        help="1-based chapter range, e.g. '1-50', '10-', or '1,3,5-10'.",
    ),
    site: str | None = typer.Option(
        None,
        "--site",
        "-s",
        help="Force a specific plugin site_id (useful when a site moves to a new mirror domain).",
    ),
    output: Path | None = typer.Option(
        None,
        "--output",
        "-o",
        help="Directory where generated e-book files are written (defaults to config or '.').",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Re-download selected chapters and cover even if already cached.",
    ),
    concurrency: int | None = typer.Option(
        None,
        "--concurrency",
        min=1,
        help="Override concurrent chapter downloads.",
    ),
    delay: float | None = typer.Option(
        None,
        "--delay",
        min=0.0,
        help="Override polite delay (seconds) between HTTP requests.",
    ),
    no_export: bool = typer.Option(
        False,
        "--no-export",
        help="Only scrape into the local cache without exporting an e-book.",
    ),
    config_file: Path | None = typer.Option(
        None,
        "--config",
        help="Path to custom config.toml.",
    ),
) -> None:
    """Scrape a novel from a supported URL and export it for e-readers."""
    config, _, _, engine = _build_scrape_services(config_file)
    formats = _parse_formats(format, config)
    _run_scrape_and_export(
        initial_status="Fetching novel metadata...",
        coro_factory=lambda cb: engine.scrape(
            url,
            site=site,
            chapters_spec=chapters,
            force=force,
            concurrency=concurrency,
            delay=delay,
            progress_callback=cb,
        ),
        formats=formats,
        output=output,
        config=config,
        chapters=chapters,
        no_export=no_export,
    )


@app.command()
def update(
    novel: str = typer.Argument(..., help="Cached novel_key (e.g. xbanxia:255694), URL, or title."),
    url: str | None = typer.Option(
        None,
        "--url",
        help="Override source URL (for example when the site moved to a new mirror domain).",
    ),
    site: str | None = typer.Option(None, "--site", "-s", help="Override plugin site_id."),
    format: list[str] | None = typer.Option(
        None,
        "--format",
        "-f",
        help="Output format(s): epub, prc, pdf, mobi, azw3.",
    ),
    chapters: str | None = typer.Option(
        None,
        "--chapters",
        "-c",
        help="Optional chapter range to fetch/export.",
    ),
    output: Path | None = typer.Option(
        None,
        "--output",
        "-o",
        help="Output directory (defaults to config or '.').",
    ),
    force: bool = typer.Option(False, "--force", help="Force re-download of chapters."),
    no_export: bool = typer.Option(False, "--no-export", help="Update cache only."),
    config_file: Path | None = typer.Option(None, "--config", help="Path to custom config.toml."),
) -> None:
    """Update a cached novel with newly published or missing chapters."""
    config, _, _, engine = _build_scrape_services(config_file)
    formats = _parse_formats(format, config)
    _run_scrape_and_export(
        initial_status="Checking for new chapters...",
        coro_factory=lambda cb: engine.update(
            novel,
            url_override=url,
            site=site,
            chapters_spec=chapters,
            force=force,
            progress_callback=cb,
        ),
        formats=formats,
        output=output,
        config=config,
        chapters=chapters,
        no_export=no_export,
    )


@app.command(name="export")
def export_cmd(
    novel: str = typer.Argument(..., help="Cached novel_key, URL, or title."),
    format: list[str] | None = typer.Option(
        None,
        "--format",
        "-f",
        help="Output format(s): epub, prc, pdf, mobi, azw3.",
    ),
    chapters: str | None = typer.Option(
        None,
        "--chapters",
        "-c",
        help="Optional 1-based chapter range to include.",
    ),
    output: Path | None = typer.Option(
        None,
        "--output",
        "-o",
        help="Output directory (defaults to config or '.').",
    ),
    config_file: Path | None = typer.Option(None, "--config", help="Path to custom config.toml."),
) -> None:
    """Re-export a cached novel offline without re-scraping."""
    config = load_config(config_file)
    store = NovelStore(config.cache_db)
    formats = _parse_formats(format, config)

    target_output = output or config.default_output_dir or Path(".")
    try:
        record = store.get_novel(novel)
        if record is None:
            raise LookupError(f"No cached novel found matching '{novel}'.")
        _run_export(record, formats, target_output, config, chapters)
    except (LookupError, ExporterUnavailableError, ValueError, RuntimeError) as exc:
        err_console.print(f"[bold red]Error:[/bold red] {exc}")
        raise typer.Exit(code=1) from exc


@app.command()
def plugins(
    config_file: Path | None = typer.Option(None, "--config", help="Path to custom config.toml."),
) -> None:
    """List all discovered site scraper plugins."""
    config = load_config(config_file)
    registry = PluginRegistry(config)
    items = registry.list_plugins()

    table = Table(title="Available Site Plugins")
    table.add_column("site_id", style="cyan", no_wrap=True)
    table.add_column("Name", style="bold")
    table.add_column("Source", style="green")
    table.add_column("Domains")
    table.add_column("Browser", justify="center")

    for meta in items:
        table.add_row(
            meta.site_id,
            meta.name,
            meta.source,
            ", ".join(meta.domains) or "-",
            "Yes" if meta.scraper_cls.requires_browser else "No",
        )
    console.print(table)


@app.command()
def library(
    config_file: Path | None = typer.Option(None, "--config", help="Path to custom config.toml."),
) -> None:
    """List novels stored in the local SQLite cache."""
    config = load_config(config_file)
    store = NovelStore(config.cache_db)
    novels = store.list_novels()

    if not novels:
        console.print("[dim]Local library is empty. Run `novel-scraper scrape <url>` first.[/dim]")
        return

    table = Table(title="Cached Novels")
    table.add_column("novel_key", style="cyan", no_wrap=True)
    table.add_column("Title", style="bold")
    table.add_column("Author")
    table.add_column("Chapters", justify="right")
    table.add_column("Status")
    table.add_column("Updated")

    for row in novels:
        fetched = row["fetched_chapters"] or 0
        total = row["total_chapters"] or 0
        table.add_row(
            str(row["novel_key"]),
            str(row["title"]),
            str(row["author"] or "-"),
            f"{fetched}/{total}",
            str(row["status"] or "-"),
            str(row["updated_at"]),
        )
    console.print(table)


@app.command(name="config")
def config_cmd(
    init: bool = typer.Option(
        False,
        "--init",
        help="Create the default config.toml and user plugins folder if missing.",
    ),
    config_file: Path | None = typer.Option(None, "--config", help="Path to custom config.toml."),
) -> None:
    """Show active configuration paths and detected external tools."""
    cfg = load_config(config_file)
    if init:
        created = ensure_default_config(cfg)
        console.print(f"[green]Config initialized at:[/green] {created}")

    calibre = find_calibre(cfg)
    status_label = "exists" if cfg.config_file.exists() else "not created"
    console.print(f"Config file   : {cfg.config_file} ({status_label})")
    console.print(f"Cache DB      : {cfg.cache_db}")
    console.print(f"Plugins dir   : {cfg.plugins_dir}")
    console.print(f"Default output: {cfg.default_output_dir or Path('.')} (when -o is omitted)")
    calibre_label = (
        str(calibre)
        if calibre
        else "Not found (using native Python fallback for EPUB, PDF, PRC, MOBI)"
    )
    console.print(f"Calibre (optional): {calibre_label}")
    if cfg.domains:
        console.print(f"Domain overrides : {cfg.domains}")


if __name__ == "__main__":
    app()
