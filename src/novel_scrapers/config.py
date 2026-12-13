"""Configuration loading and path management."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from platformdirs import PlatformDirs

_APP_NAME = "novel-scrapers"

DEFAULT_CONFIG_TEMPLATE = """\
# novel-scrapers configuration
# All paths are optional; defaults use your OS user app data/config directories.

# Optional path to Calibre's ebook-convert (needed for AZW3 or optional Calibre PDF/PRC).
# calibre_path = "C:/Program Files/Calibre2/ebook-convert.exe"

# Default export formats when --format is omitted.
default_formats = ["epub"]

# Default directory where exported e-books are saved when --output / -o is omitted.
# Supports ~ expansion. Defaults to the current working directory (".").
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
"""


@dataclass(slots=True)
class AppConfig:
    """Resolved application paths and user preferences."""

    config_dir: Path
    data_dir: Path
    config_file: Path
    cache_db: Path
    plugins_dir: Path
    calibre_path: str | None = None
    default_formats: list[str] = field(default_factory=lambda: ["epub"])
    default_output_dir: Path | None = None
    default_concurrency: int | None = None
    default_delay: float | None = None
    pdf_font_family: str | None = None
    pdf_font_path: str | None = None
    domains: dict[str, list[str]] = field(default_factory=dict)


def _normalize_domains(raw_domains: object) -> dict[str, list[str]]:
    if not isinstance(raw_domains, dict):
        return {}
    normalized: dict[str, list[str]] = {}
    for site_id, values in raw_domains.items():
        key = str(site_id).strip().lower()
        if isinstance(values, str):
            items = [values.strip().lower()] if values.strip() else []
        elif isinstance(values, list):
            items = [str(v).strip().lower() for v in values if str(v).strip()]
        else:
            items = []
        if key and items:
            normalized[key] = items
    return normalized


def load_config(config_path: Path | None = None) -> AppConfig:
    """Load configuration from TOML file and environment overrides."""
    dirs = PlatformDirs(appname=_APP_NAME, appauthor=False)
    config_dir = Path(dirs.user_config_dir)
    data_dir = Path(os.environ.get("NOVEL_SCRAPERS_DATA_DIR") or dirs.user_data_dir)
    plugins_dir = Path(os.environ.get("NOVEL_SCRAPERS_PLUGINS_DIR") or (config_dir / "plugins"))

    env_cfg = os.environ.get("NOVEL_SCRAPERS_CONFIG")
    resolved_cfg = config_path or (Path(env_cfg) if env_cfg else config_dir / "config.toml")
    if config_path is not None:
        config_dir = config_path.parent

    raw: dict[str, object] = {}
    if resolved_cfg.is_file():
        with resolved_cfg.open("rb") as fh:
            raw = tomllib.load(fh)

    calibre_path = os.environ.get("NOVEL_SCRAPERS_CALIBRE_PATH") or (
        str(raw["calibre_path"]) if raw.get("calibre_path") else None
    )

    raw_formats = raw.get("default_formats")
    if isinstance(raw_formats, list) and raw_formats:
        default_formats = [str(fmt).strip().lower() for fmt in raw_formats if str(fmt).strip()]
    else:
        default_formats = ["epub"]

    raw_output_dir = os.environ.get("NOVEL_SCRAPERS_OUTPUT_DIR") or (
        str(raw["default_output_dir"]) if raw.get("default_output_dir") else None
    )
    default_output_dir = Path(raw_output_dir).expanduser() if raw_output_dir else None

    raw_conc = raw.get("default_concurrency")
    default_concurrency = (
        int(raw_conc)
        if isinstance(raw_conc, int) and not isinstance(raw_conc, bool) and raw_conc > 0
        else None
    )

    raw_delay = raw.get("default_delay")
    default_delay = (
        float(raw_delay)
        if isinstance(raw_delay, (int, float))
        and not isinstance(raw_delay, bool)
        and float(raw_delay) >= 0
        else None
    )

    pdf_font = str(raw["pdf_font_family"]).strip() if raw.get("pdf_font_family") else None
    raw_font_path = os.environ.get("NOVEL_SCRAPERS_PDF_FONT_PATH") or (
        str(raw["pdf_font_path"]).strip() if raw.get("pdf_font_path") else None
    )

    return AppConfig(
        config_dir=config_dir,
        data_dir=data_dir,
        config_file=resolved_cfg,
        cache_db=data_dir / "library.db",
        plugins_dir=plugins_dir,
        calibre_path=calibre_path,
        default_formats=default_formats,
        default_output_dir=default_output_dir,
        default_concurrency=default_concurrency,
        default_delay=default_delay,
        pdf_font_family=pdf_font,
        pdf_font_path=raw_font_path,
        domains=_normalize_domains(raw.get("domains")),
    )


def ensure_default_config(config: AppConfig) -> Path:
    """Create the default config.toml and plugins directory if they do not exist."""
    config.config_file.parent.mkdir(parents=True, exist_ok=True)
    config.plugins_dir.mkdir(parents=True, exist_ok=True)
    if not config.config_file.exists():
        config.config_file.write_text(DEFAULT_CONFIG_TEMPLATE, encoding="utf-8")
    return config.config_file
