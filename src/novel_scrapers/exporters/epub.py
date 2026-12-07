"""Pure-Python EPUB3 + EPUB2 NCX generator."""

from __future__ import annotations

import uuid
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from xml.sax.saxutils import escape

from novel_scrapers.exporters import BaseExporter, select_export_chapters
from novel_scrapers.models import ChapterRecord, ExportResult, NovelRecord

_MAIN_CSS = """\
@charset "utf-8";

body {
    font-family: "Noto Serif CJK TC", "Noto Serif TC", "Songti TC", "PMingLiU", serif;
    line-height: 1.75;
    margin: 5%;
    padding: 0;
    text-align: justify;
}

h1, h2 {
    font-weight: bold;
    line-height: 1.35;
    margin: 1em 0 0.8em 0;
    page-break-after: avoid;
}

h1.chapter-title {
    font-size: 1.35em;
    border-bottom: 1px solid #888;
    padding-bottom: 0.35em;
}

p {
    text-indent: 2em;
    margin: 0.5em 0;
}

.titlepage {
    text-align: center;
    margin-top: 1.5em;
}

.titlepage .cover-wrap {
    margin: 1em auto;
}

.titlepage img.cover {
    max-width: 75%;
    max-height: 60vh;
    height: auto;
}

.titlepage .meta {
    margin: 0.5em 0;
    text-indent: 0;
}

.titlepage .description {
    text-align: left;
    margin-top: 1.5em;
    border-top: 1px solid #aaa;
    padding-top: 1em;
}

nav#toc h1 {
    font-size: 1.4em;
    border-bottom: 1px solid #888;
    padding-bottom: 0.3em;
    margin-bottom: 0.8em;
}

nav#toc ol {
    list-style: none;
    padding-left: 0;
    margin: 0;
}

nav#toc ol ol {
    padding-left: 1.5em;
}

nav#toc li {
    margin: 0.35em 0;
    line-height: 1.5;
}

nav#toc a {
    text-decoration: none;
}
"""


def _guess_image_ext_and_mime(cover_bytes: bytes, cover_mime: str | None) -> tuple[str, str]:
    mime = (cover_mime or "").lower()
    if cover_bytes.startswith(b"\x89PNG"):
        return "png", "image/png"
    if cover_bytes.startswith(b"GIF8"):
        return "gif", "image/gif"
    if cover_bytes.startswith(b"RIFF") and cover_bytes[8:12] == b"WEBP":
        return "webp", "image/webp"
    if "png" in mime:
        return "png", "image/png"
    return "jpg", "image/jpeg"


def _render_titlepage_xhtml(novel: NovelRecord, cover_href: str | None) -> str:
    title = escape(novel.title)
    author = escape(novel.author)
    lang = escape(novel.language or "zh-Hant")

    cover_block = (
        f'<div class="cover-wrap"><img class="cover" src="{escape(cover_href)}" '
        f'alt="{title}"/></div>'
        if cover_href
        else ""
    )
    meta_parts: list[str] = []
    if author:
        meta_parts.append(f'<p class="meta">作者：{author}</p>')
    if novel.status:
        meta_parts.append(f'<p class="meta">狀態：{escape(novel.status)}</p>')
    if novel.tags:
        meta_parts.append(f'<p class="meta">類型：{escape(" / ".join(novel.tags))}</p>')

    desc_paras = [
        f"<p>{escape(line.strip())}</p>"
        for line in (novel.description or "").splitlines()
        if line.strip()
    ]
    desc_block = (
        f'<div class="description">{"".join(desc_paras)}</div>' if desc_paras else ""
    )

    return f"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="{lang}" lang="{lang}">
<head>
  <meta charset="utf-8"/>
  <title>{title}</title>
  <link rel="stylesheet" type="text/css" href="styles/main.css"/>
</head>
<body>
  <section class="titlepage">
    {cover_block}
    <h1>{title}</h1>
    {"".join(meta_parts)}
    {desc_block}
  </section>
</body>
</html>
"""


def _render_chapter_xhtml(chapter: ChapterRecord, language: str) -> str:
    lang = escape(language or "zh-Hant")
    title = escape(chapter.title)
    body_html = chapter.content_html or ""
    return f"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="{lang}" lang="{lang}">
<head>
  <meta charset="utf-8"/>
  <title>{title}</title>
  <link rel="stylesheet" type="text/css" href="../styles/main.css"/>
</head>
<body>
  <section>
    <h1 class="chapter-title">{title}</h1>
    {body_html}
  </section>
</body>
</html>
"""


def _render_nav_xhtml(novel: NovelRecord, chapter_files: list[tuple[ChapterRecord, str]]) -> str:
    lang = escape(novel.language or "zh-Hant")
    items: list[str] = ['      <li><a href="titlepage.xhtml">書籍資訊</a></li>']

    current_vol: str | None = None
    in_vol_list = False

    for ch, href in chapter_files:
        vol = ch.volume.strip() if ch.volume else None
        if vol and vol != current_vol:
            if in_vol_list:
                items.append("        </ol>\n      </li>")
            items.append(f"      <li><span>{escape(vol)}</span>\n        <ol>")
            current_vol = vol
            in_vol_list = True
        elif not vol and in_vol_list:
            items.append("        </ol>\n      </li>")
            current_vol = None
            in_vol_list = False

        indent = "          " if in_vol_list else "      "
        items.append(f'{indent}<li><a href="{escape(href)}">{escape(ch.title)}</a></li>')

    if in_vol_list:
        items.append("        </ol>\n      </li>")

    nav_list = "\n".join(items)
    return f"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"
      xml:lang="{lang}" lang="{lang}">
<head>
  <meta charset="utf-8"/>
  <title>目錄</title>
  <link rel="stylesheet" type="text/css" href="styles/main.css"/>
</head>
<body>
  <nav epub:type="toc" id="toc">
    <h1>目錄</h1>
    <ol>
{nav_list}
    </ol>
  </nav>
</body>
</html>
"""


def _render_toc_ncx(
    book_uid: str,
    novel: NovelRecord,
    chapter_files: list[tuple[ChapterRecord, str]],
) -> str:
    nav_points: list[str] = [
        """    <navPoint id="navPoint-0" playOrder="1">
      <navLabel><text>書籍資訊</text></navLabel>
      <content src="titlepage.xhtml"/>
    </navPoint>"""
    ]
    for i, (ch, href) in enumerate(chapter_files, start=2):
        nav_points.append(
            f"""    <navPoint id="navPoint-{i}" playOrder="{i}">
      <navLabel><text>{escape(ch.title)}</text></navLabel>
      <content src="{escape(href)}"/>
    </navPoint>"""
        )

    return f"""<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <head>
    <meta name="dtb:uid" content="{escape(book_uid)}"/>
    <meta name="dtb:depth" content="1"/>
    <meta name="dtb:totalPageCount" content="0"/>
    <meta name="dtb:maxPageNumber" content="0"/>
  </head>
  <docTitle><text>{escape(novel.title)}</text></docTitle>
  <navMap>
{chr(10).join(nav_points)}
  </navMap>
</ncx>
"""


def _render_content_opf(
    book_uid: str,
    novel: NovelRecord,
    chapter_files: list[tuple[ChapterRecord, str]],
    cover_filename: str | None,
    cover_mime: str | None,
) -> str:
    modified = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    lang = escape(novel.language or "zh-Hant")
    author_el = f"    <dc:creator>{escape(novel.author)}</dc:creator>\n" if novel.author else ""
    desc_el = (
        f"    <dc:description>{escape(novel.description)}</dc:description>\n"
        if novel.description
        else ""
    )
    subject_els = "".join(
        f"    <dc:subject>{escape(tag)}</dc:subject>\n" for tag in novel.tags if tag
    )
    cover_meta = '    <meta name="cover" content="cover-image"/>\n' if cover_filename else ""

    manifest_items = [
        '    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
        '    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>',
        '    <item id="css" href="styles/main.css" media-type="text/css"/>',
        '    <item id="titlepage" href="titlepage.xhtml" media-type="application/xhtml+xml"/>',
    ]
    if cover_filename and cover_mime:
        manifest_items.append(
            f'    <item id="cover-image" href="{escape(cover_filename)}" '
            f'media-type="{escape(cover_mime)}" properties="cover-image"/>'
        )

    spine_items = [
        '    <itemref idref="titlepage"/>',
        '    <itemref idref="nav"/>',
    ]
    for idx, (_, href) in enumerate(chapter_files, start=1):
        item_id = f"ch_{idx:05d}"
        manifest_items.append(
            f'    <item id="{item_id}" href="{escape(href)}" media-type="application/xhtml+xml"/>'
        )
        spine_items.append(f'    <itemref idref="{item_id}"/>')

    return f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="bookid">{escape(book_uid)}</dc:identifier>
    <dc:title>{escape(novel.title)}</dc:title>
    <dc:language>{lang}</dc:language>
{author_el}{desc_el}{subject_els}    <meta property="dcterms:modified">{modified}</meta>
{cover_meta}  </metadata>
  <manifest>
{chr(10).join(manifest_items)}
  </manifest>
  <spine toc="ncx">
{chr(10).join(spine_items)}
  </spine>
  <guide>
    <reference type="toc" title="目錄" href="nav.xhtml"/>
  </guide>
</package>
"""


class EpubExporter(BaseExporter):
    """Generates clean, standards-compliant EPUB3 archives using Python stdlib zipfile."""

    format_name = "epub"
    extension = "epub"

    def export(
        self,
        novel: NovelRecord,
        output_path: Path,
        *,
        chapter_indices: set[int] | None = None,
    ) -> ExportResult:
        chapters = select_export_chapters(novel, chapter_indices)
        output_path.parent.mkdir(parents=True, exist_ok=True)

        book_uid = f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, novel.novel_key)}"
        chapter_files = [
            (ch, f"chapters/ch_{ch.index:05d}.xhtml")
            for ch in chapters
        ]

        cover_filename: str | None = None
        cover_mime: str | None = None
        if novel.cover_bytes:
            ext, cover_mime = _guess_image_ext_and_mime(novel.cover_bytes, novel.cover_mime)
            cover_filename = f"images/cover.{ext}"

        container_xml = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
"""

        with zipfile.ZipFile(output_path, "w") as zf:
            # EPUB specification requires mimetype first and uncompressed.
            zf.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
            zf.writestr(
                "META-INF/container.xml",
                container_xml.encode("utf-8"),
                compress_type=zipfile.ZIP_DEFLATED,
            )
            zf.writestr(
                "OEBPS/styles/main.css",
                _MAIN_CSS.encode("utf-8"),
                compress_type=zipfile.ZIP_DEFLATED,
            )
            if cover_filename and novel.cover_bytes:
                zf.writestr(
                    f"OEBPS/{cover_filename}",
                    novel.cover_bytes,
                    compress_type=zipfile.ZIP_DEFLATED,
                )
            zf.writestr(
                "OEBPS/titlepage.xhtml",
                _render_titlepage_xhtml(novel, cover_filename).encode("utf-8"),
                compress_type=zipfile.ZIP_DEFLATED,
            )
            zf.writestr(
                "OEBPS/nav.xhtml",
                _render_nav_xhtml(novel, chapter_files).encode("utf-8"),
                compress_type=zipfile.ZIP_DEFLATED,
            )
            zf.writestr(
                "OEBPS/toc.ncx",
                _render_toc_ncx(book_uid, novel, chapter_files).encode("utf-8"),
                compress_type=zipfile.ZIP_DEFLATED,
            )
            zf.writestr(
                "OEBPS/content.opf",
                _render_content_opf(
                    book_uid, novel, chapter_files, cover_filename, cover_mime
                ).encode("utf-8"),
                compress_type=zipfile.ZIP_DEFLATED,
            )
            for ch, rel_href in chapter_files:
                zf.writestr(
                    f"OEBPS/{rel_href}",
                    _render_chapter_xhtml(ch, novel.language).encode("utf-8"),
                    compress_type=zipfile.ZIP_DEFLATED,
                )

        return ExportResult(format="epub", path=output_path)
