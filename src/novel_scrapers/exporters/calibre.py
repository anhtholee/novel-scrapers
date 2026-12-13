"""Calibre (ebook-convert) exporter for PRC, PDF, MOBI, and AZW3."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from novel_scrapers.config import AppConfig
from novel_scrapers.exporters import BaseExporter, ExporterUnavailableError
from novel_scrapers.exporters.epub import EpubExporter
from novel_scrapers.models import ExportResult, NovelRecord


def find_calibre(config: AppConfig | None = None) -> Path | None:
    """Locate Calibre's ebook-convert binary across config, PATH, and standard Windows dirs."""
    if config and config.calibre_path:
        configured = Path(config.calibre_path)
        if configured.is_file():
            return configured

    on_path = shutil.which("ebook-convert")
    if on_path:
        return Path(on_path)

    candidates: list[Path] = [
        Path(r"C:\Program Files\Calibre2\ebook-convert.exe"),
        Path(r"C:\Program Files (x86)\Calibre2\ebook-convert.exe"),
    ]
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        candidates.append(Path(local_app) / "Programs" / "Calibre2" / "ebook-convert.exe")
        candidates.append(Path(local_app) / "Calibre2" / "ebook-convert.exe")

    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


class CalibreExporter(BaseExporter):
    """Converts canonical EPUB into PRC, PDF, MOBI, or AZW3 via Calibre's ebook-convert."""

    def __init__(self, format_name: str, config: AppConfig) -> None:
        self.format_name = format_name.lower().lstrip(".")
        self.extension = self.format_name
        self.config = config

    def _require_calibre(self) -> Path:
        exe = find_calibre(self.config)
        if exe is None:
            raise ExporterUnavailableError(
                f"Exporting to '{self.format_name.upper()}' requires Calibre's `ebook-convert`, "
                "which was not found.\n"
                "Install Calibre (https://calibre-ebook.com/download) or set `calibre_path` "
                f"in {self.config.config_file}."
            )
        return exe

    def convert_from_epub(self, epub_path: Path, output_path: Path) -> ExportResult:
        """Run ebook-convert on an existing EPUB file to produce output_path."""
        exe = self._require_calibre()
        src_epub = epub_path.resolve()
        dst_out = output_path.resolve()
        dst_out.parent.mkdir(parents=True, exist_ok=True)

        if self.format_name == "prc":
            # Calibre expects .mobi extension when producing Mobipocket PRC ('old' mobi).
            with tempfile.TemporaryDirectory(prefix="novel_scrapers_prc_") as tmp_dir:
                temp_mobi = (Path(tmp_dir) / "output.mobi").resolve()
                cmd = [
                    str(exe),
                    str(src_epub),
                    str(temp_mobi),
                    "--mobi-file-type",
                    "old",
                    "--mobi-toc-at-start",
                    "--max-toc-links",
                    "0",
                ]
                self._run_convert(cmd)
                shutil.move(str(temp_mobi), str(dst_out))
        elif self.format_name == "mobi":
            cmd = [
                str(exe),
                str(src_epub),
                str(dst_out),
                "--mobi-file-type",
                "both",
                "--mobi-toc-at-start",
                "--max-toc-links",
                "0",
            ]
            self._run_convert(cmd)
        elif self.format_name == "pdf":
            cmd = [
                str(exe),
                str(src_epub),
                str(dst_out),
                "--paper-size",
                "a5",
                "--pdf-page-margin-left",
                "36",
                "--pdf-page-margin-right",
                "36",
                "--pdf-page-margin-top",
                "36",
                "--pdf-page-margin-bottom",
                "36",
                "--preserve-cover-aspect-ratio",
                "--max-toc-links",
                "0",
            ]
            if self.config.pdf_font_family:
                cmd.extend(
                    ["--pdf-serif-family", self.config.pdf_font_family, "--embed-all-fonts"]
                )
            self._run_convert(cmd)
        else:
            cmd = [str(exe), str(src_epub), str(dst_out), "--max-toc-links", "0"]
            self._run_convert(cmd)

        return ExportResult(format=self.format_name, path=output_path, backend="calibre")

    @staticmethod
    def _run_convert(cmd: list[str], timeout_sec: int = 300) -> None:
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"ebook-convert timed out after {timeout_sec}s") from exc
        if proc.returncode != 0:
            err = proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
            raise RuntimeError(f"ebook-convert failed: {err}")

    def export(
        self,
        novel: NovelRecord,
        output_path: Path,
        *,
        chapter_indices: set[int] | None = None,
    ) -> ExportResult:
        with tempfile.TemporaryDirectory(prefix="novel_scrapers_calibre_") as tmp_dir:
            temp_epub = Path(tmp_dir) / "source.epub"
            EpubExporter().export(novel, temp_epub, chapter_indices=chapter_indices)
            return self.convert_from_epub(temp_epub, output_path)
