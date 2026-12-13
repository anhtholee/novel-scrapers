"""HTML parsing helpers backed by lxml."""

from __future__ import annotations

import copy
from collections.abc import Sequence
from urllib.parse import urljoin, urlparse

from lxml import html as lxml_html
from lxml.html import HtmlElement

_BLOCK_TAGS = frozenset(
    {"p", "div", "li", "blockquote", "pre", "h1", "h2", "h3", "h4", "h5", "h6"}
)
_IGNORED_TAGS = frozenset({"script", "style", "noscript", "iframe", "template"})


def clone_element(element: HtmlElement) -> HtmlElement:
    """Return a deep copy of an HtmlElement so destructive cleanup stays local."""
    return copy.deepcopy(element)


class HtmlDocument:
    """Ergonomic wrapper around an lxml HtmlElement for scraper plugins."""

    def __init__(self, html_text: str, base_url: str = "") -> None:
        self.base_url = base_url
        self.raw_html = html_text
        # Strip leading XML encoding declaration if passed as str so lxml doesn't reject it.
        cleaned = html_text.lstrip("\ufeff")
        self.root: HtmlElement = lxml_html.fromstring(cleaned)

    def select(self, css: str) -> list[HtmlElement]:
        """Return all elements matching a CSS selector."""
        return list(self.root.cssselect(css))

    def select_one(self, css: str) -> HtmlElement | None:
        """Return the first element matching a CSS selector, or None."""
        matches = self.root.cssselect(css)
        return matches[0] if matches else None

    def xpath(self, expr: str) -> list[object]:
        """Evaluate an XPath expression against the document root."""
        return list(self.root.xpath(expr))

    def text_of(self, css: str) -> str:
        """Return stripped text content of the first element matching css, or ''."""
        el = self.select_one(css)
        if el is None:
            return ""
        return " ".join(el.text_content().split())

    def attr_of(self, css: str, attr: str) -> str | None:
        """Return an attribute value from the first element matching css."""
        el = self.select_one(css)
        if el is None:
            return None
        val = el.get(attr)
        return val.strip() if isinstance(val, str) else None

    def resolve_url(self, href: str | None) -> str | None:
        """Resolve a relative or protocol-relative URL against base_url (http/https only)."""
        if not href:
            return None
        stripped = href.strip()
        if not stripped or stripped.startswith(("javascript:", "data:", "#")):
            return None
        resolved = urljoin(self.base_url, stripped) if self.base_url else stripped
        if urlparse(resolved).scheme.lower() not in {"http", "https"}:
            return None
        return resolved

    @staticmethod
    def remove_elements(root: HtmlElement, selectors: Sequence[str]) -> None:
        """Remove all descendants matching any CSS selector from root in place."""
        for selector in selectors:
            for el in list(root.cssselect(selector)):
                if el is not root and el.getparent() is not None:
                    el.drop_tree()

    @staticmethod
    def extract_paragraphs(element: HtmlElement) -> list[str]:
        """Convert <p>, <br>, and inline text inside element into paragraph strings."""
        lines: list[str] = []
        buf: list[str] = []

        def flush() -> None:
            text = "".join(buf).strip()
            buf.clear()
            if text:
                lines.append(text)

        def walk(node: HtmlElement) -> None:
            tag = node.tag.lower() if isinstance(node.tag, str) else ""
            if tag in _IGNORED_TAGS:
                return
            if tag == "br":
                flush()
                return

            is_block = tag in _BLOCK_TAGS and node is not element
            if is_block:
                flush()

            if node.text:
                buf.append(node.text)

            for child in node:
                walk(child)
                if child.tail:
                    buf.append(child.tail)

            if is_block:
                flush()

        walk(element)
        flush()

        # Split any remaining embedded newlines within text nodes into individual paragraphs.
        paragraphs: list[str] = []
        for chunk in lines:
            for part in chunk.splitlines():
                stripped = part.strip()
                if stripped:
                    paragraphs.append(stripped)
        return paragraphs
