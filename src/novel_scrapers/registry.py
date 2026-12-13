"""Plugin discovery and 3-layer domain routing."""

from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import inspect
import logging
import pkgutil
import sys
from dataclasses import dataclass
from pathlib import Path

from novel_scrapers.base import BaseScraper
from novel_scrapers.config import AppConfig

logger = logging.getLogger(__name__)


class PluginNotFoundError(LookupError):
    """Raised when no scraper plugin matches a URL or requested site_id."""


@dataclass(slots=True)
class PluginMeta:
    """Metadata describing a registered scraper plugin."""

    scraper_cls: type[BaseScraper]
    source: str
    domains: list[str]

    @property
    def site_id(self) -> str:
        return self.scraper_cls.site_id

    @property
    def name(self) -> str:
        return self.scraper_cls.name or self.scraper_cls.site_id


def _is_valid_scraper_cls(obj: object) -> bool:
    return (
        isinstance(obj, type)
        and issubclass(obj, BaseScraper)
        and obj is not BaseScraper
        and not inspect.isabstract(obj)
        and bool(getattr(obj, "site_id", "").strip())
    )


class PluginRegistry:
    """Discovers built-in, local-directory, and entry-point site plugins."""

    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self._plugins: dict[str, PluginMeta] = {}
        self.discover()

    def discover(self) -> None:
        """Scan built-in plugins, external plugin folder, and Python entry points."""
        self._plugins.clear()
        self._load_builtin_plugins()
        self._load_entry_point_plugins()
        self._load_directory_plugins(self._config.plugins_dir)

    def _register_class(self, cls: type[BaseScraper], source: str) -> None:
        site_id = cls.site_id.strip().lower()
        overrides = self._config.domains.get(site_id, [])
        merged_domains: list[str] = []
        for dom in [*overrides, *cls.default_domains]:
            low = dom.strip().lower()
            if low and low not in merged_domains:
                merged_domains.append(low)
        self._plugins[site_id] = PluginMeta(
            scraper_cls=cls,
            source=source,
            domains=merged_domains,
        )

    def _register_module_classes(self, module: object, source: str) -> None:
        for _, obj in inspect.getmembers(module, _is_valid_scraper_cls):
            self._register_class(obj, source)

    def _load_builtin_plugins(self) -> None:
        import novel_scrapers.plugins as plugins_pkg

        for mod_info in pkgutil.iter_modules(plugins_pkg.__path__):
            if mod_info.name.startswith("_"):
                continue
            mod = importlib.import_module(f"novel_scrapers.plugins.{mod_info.name}")
            self._register_module_classes(mod, "builtin")

    def _load_entry_point_plugins(self) -> None:
        try:
            eps = importlib.metadata.entry_points(group="novel_scrapers.plugins")
        except Exception:
            return
        for ep in eps:
            try:
                loaded = ep.load()
            except Exception:
                continue
            if _is_valid_scraper_cls(loaded):
                # Do not override built-in source tag if entry point points to built-in class.
                existing = self._plugins.get(loaded.site_id.strip().lower())
                if existing and existing.scraper_cls is loaded:
                    continue
                self._register_class(loaded, f"entry-point:{ep.name}")

    def _load_directory_plugins(self, plugins_dir: Path) -> None:
        if not plugins_dir.is_dir():
            return
        for py_file in sorted(plugins_dir.glob("*.py")):
            if py_file.name.startswith("_"):
                continue
            mod_name = f"novel_scrapers_user_plugin_{py_file.stem}"
            spec = importlib.util.spec_from_file_location(mod_name, py_file)
            if spec is None or spec.loader is None:
                continue
            module = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = module
            try:
                spec.loader.exec_module(module)
            except Exception as exc:
                sys.modules.pop(mod_name, None)
                logger.warning("Failed to load user plugin %s: %s", py_file, exc)
                continue
            self._register_module_classes(module, f"user:{py_file.name}")

    def list_plugins(self) -> list[PluginMeta]:
        """Return all registered plugins sorted by site_id."""
        return [self._plugins[k] for k in sorted(self._plugins)]

    def get(self, site_id: str) -> BaseScraper:
        """Instantiate and return a plugin by exact site_id."""
        key = site_id.strip().lower()
        meta = self._plugins.get(key)
        if meta is None:
            available = ", ".join(sorted(self._plugins)) or "(none)"
            raise PluginNotFoundError(
                f"Unknown site plugin '{site_id}'. Available plugins: {available}"
            )
        return meta.scraper_cls()

    def resolve(self, url: str, site_override: str | None = None) -> BaseScraper:
        """Resolve a scraper plugin using --site override, config domains, or default domains."""
        if site_override:
            return self.get(site_override)

        # Layer 2: check user config domain overrides first.
        for site_id, meta in self._plugins.items():
            extra_domains = self._config.domains.get(site_id, [])
            if extra_domains:
                instance = meta.scraper_cls()
                if instance.matches_url(url, extra_domains=extra_domains):
                    return instance

        # Layer 1: check plugin default domains.
        for meta in self._plugins.values():
            instance = meta.scraper_cls()
            if instance.matches_url(url):
                return instance

        available = ", ".join(sorted(self._plugins)) or "(none)"
        raise PluginNotFoundError(
            f"No site plugin matched URL: {url}\n"
            f"Available plugins: {available}\n"
            "If this is a new mirror domain, pass --site <site_id> or add it under "
            "[domains] in your config.toml."
        )
