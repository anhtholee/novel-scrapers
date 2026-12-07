"""Text normalization, boilerplate removal, and XHTML rendering."""

from __future__ import annotations

import re
from collections.abc import Sequence
from xml.sax.saxutils import escape

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff\u2060]")
_WHITESPACE_RUN_RE = re.compile(r"[ \t\u00a0\u3000]+")

_DEFAULT_NOISE_PATTERNS: tuple[str, ...] = (
    r"^\s*$",
    r"^\s*請記住本站域名.*$",
    r"^\s*手機閱讀.*$",
    r"^\s*天才一秒記住.*$",
    r"^\s*本章未完[，,。.]?\s*請點擊下一頁.*$",
)


class ContentCleaner:
    """Normalize chapter paragraphs and render clean XHTML."""

    def __init__(self, site_patterns: Sequence[str] = ()) -> None:
        self._patterns = [
            re.compile(pat, re.IGNORECASE)
            for pat in (*_DEFAULT_NOISE_PATTERNS, *site_patterns)
        ]

    def clean_line(self, text: str) -> str:
        """Clean a single paragraph string."""
        s = text.replace("\r\n", "\n").replace("\r", "\n")
        s = _CONTROL_RE.sub("", s)
        s = _ZERO_WIDTH_RE.sub("", s)
        s = s.replace("\u00a0", " ")
        # Collapse leading full-width/ASCII indentation; CSS handles paragraph indent.
        s = s.strip(" \t\n\u3000")
        s = _WHITESPACE_RUN_RE.sub(" ", s)
        return s.strip()

    def is_noise(self, line: str) -> bool:
        """Return True if a cleaned line matches any known watermark/noise pattern."""
        return any(pat.search(line) for pat in self._patterns)

    def clean_paragraphs(self, paragraphs: Sequence[str]) -> list[str]:
        """Clean, filter, and deduplicate blank lines across chapter paragraphs."""
        cleaned: list[str] = []
        for raw in paragraphs:
            for sub in raw.replace("\r\n", "\n").split("\n"):
                line = self.clean_line(sub)
                if not line or self.is_noise(line):
                    continue
                cleaned.append(line)
        return cleaned

    @staticmethod
    def paragraphs_to_xhtml(paragraphs: Sequence[str]) -> str:
        """Render cleaned paragraphs into XML-escaped XHTML <p> elements."""
        return "\n".join(f"<p>{escape(p)}</p>" for p in paragraphs)

    @staticmethod
    def paragraphs_to_text(paragraphs: Sequence[str]) -> str:
        """Join cleaned paragraphs into plain text separated by blank lines."""
        return "\n\n".join(paragraphs)
