"""Pure-Python Mobipocket (PDB + PalmDOC + MOBI6 + EXTH) exporter for PRC and MOBI."""

from __future__ import annotations

import struct
import time
from pathlib import Path
from xml.sax.saxutils import escape

from novel_scrapers.exporters import BaseExporter, select_export_chapters
from novel_scrapers.models import ChapterRecord, ExportResult, NovelRecord

_PALM_EPOCH_OFFSET = 2082844800  # Seconds between 1904-01-01 and 1970-01-01
_RECORD_MAX_BYTES = 4096
_TOC_MARKER = b"__TOC_FP__"


def _chapter_marker(idx: int) -> bytes:
    # Fixed 10-byte ASCII placeholder so patching byte offsets never shifts subsequent offsets.
    return f"F{idx:08d}P".encode("ascii")


def _pad4(data: bytes) -> bytes:
    rem = len(data) % 4
    return data if rem == 0 else data + (b"\x00" * (4 - rem))


def _mobi_locale(language: str) -> int:
    low = (language or "").lower()
    if any(tag in low for tag in ("hans", "zh-cn", "zh_cn")):
        return 0x0804  # zh-CN
    if any(tag in low for tag in ("zh", "hant", "zh-tw", "zh-hk")):
        return 0x0404  # zh-TW
    return 0x0009  # English default


def _split_utf8_records(data: bytes, max_size: int = _RECORD_MAX_BYTES) -> list[bytes]:
    """Split UTF-8 bytes into chunks <= max_size without bisecting multi-byte codepoints."""
    records: list[bytes] = []
    pos = 0
    total = len(data)
    while pos < total:
        end = min(pos + max_size, total)
        if end < total:
            while end > pos and (data[end] & 0xC0) == 0x80:
                end -= 1
            if end == pos:
                end = min(pos + max_size, total)
        records.append(data[pos:end])
        pos = end
    return records or [b""]


def _chapter_body_html(chapter: ChapterRecord) -> str:
    if chapter.content_html:
        return chapter.content_html
    if chapter.content_text:
        return "\n".join(
            f"<p>{escape(p.strip())}</p>"
            for p in chapter.content_text.split("\n\n")
            if p.strip()
        )
    return ""


def _build_html_payload(novel: NovelRecord, chapters: list[ChapterRecord]) -> bytes:
    """Build Mobipocket HTML body and patch exact 10-digit filepos TOC offsets."""
    parts: list[str] = [
        "<html><head>",
        f"<title>{escape(novel.title)}</title>",
        '<guide><reference type="toc" title="目錄" filepos="__TOC_FP__"/></guide>',
        "</head><body>",
        f"<h1>{escape(novel.title)}</h1>",
    ]
    if novel.author:
        parts.append(f"<p>作者：{escape(novel.author)}</p>")
    if novel.status:
        parts.append(f"<p>狀態：{escape(novel.status)}</p>")
    if novel.tags:
        parts.append(f"<p>類型：{escape(' / '.join(novel.tags))}</p>")
    if novel.description:
        for line in novel.description.splitlines():
            if line.strip():
                parts.append(f"<p>{escape(line.strip())}</p>")

    parts.append("<mbp:pagebreak/>")
    parts.append('<a name="toc"/><h2>目錄</h2>')

    current_vol: str | None = None
    for ch in chapters:
        vol = ch.volume.strip() if ch.volume else None
        if vol and vol != current_vol:
            current_vol = vol
            parts.append(f"<p><b>{escape(vol)}</b></p>")
        marker = _chapter_marker(ch.index).decode("ascii")
        parts.append(f'<p><a filepos="{marker}">{escape(ch.title)}</a></p>')

    parts.append("<mbp:pagebreak/>")

    for i, ch in enumerate(chapters):
        if i > 0:
            parts.append("<mbp:pagebreak/>")
        parts.append(f'<a name="ch_{ch.index}"/><h2>{escape(ch.title)}</h2>')
        parts.append(_chapter_body_html(ch))

    parts.append("</body></html>")
    raw = "".join(parts).encode("utf-8")

    # Patch TOC and chapter filepos offsets in place (10-byte markers -> 10-byte offsets).
    toc_anchor = b'<a name="toc"/>'
    toc_pos = raw.find(toc_anchor)
    if toc_pos >= 0:
        raw = raw.replace(_TOC_MARKER, f"{toc_pos:010d}".encode("ascii"), 1)

    for ch in chapters:
        anchor = f'<a name="ch_{ch.index}"/>'.encode("ascii")
        pos = raw.find(anchor)
        marker = _chapter_marker(ch.index)
        if pos >= 0:
            raw = raw.replace(marker, f"{pos:010d}".encode("ascii"), 1)

    return raw


def _build_exth_header(novel: NovelRecord, has_cover: bool) -> bytes:
    records: list[tuple[int, bytes]] = []
    if novel.author:
        records.append((100, novel.author.encode("utf-8")))
    if novel.description:
        records.append((103, novel.description.encode("utf-8")))
    if novel.tags:
        records.append((105, ", ".join(novel.tags).encode("utf-8")))
    records.append((503, novel.title.encode("utf-8")))
    records.append((524, (novel.language or "zh-Hant").encode("utf-8")))
    if has_cover:
        records.append((201, struct.pack(">I", 0)))  # CoverOffset relative to first_image_index
        records.append((203, struct.pack(">I", 0)))  # HasFakeCover = 0

    body = b"".join(
        struct.pack(">II", rec_type, 8 + len(payload)) + payload
        for rec_type, payload in records
    )
    total_len = 12 + len(body)
    unpadded = b"EXTH" + struct.pack(">II", total_len, len(records)) + body
    return _pad4(unpadded)


def _pack_record0(
    novel: NovelRecord,
    text_length: int,
    text_record_count: int,
    has_cover: bool,
) -> bytes:
    # PalmDOC header: compression(H), unused(H), text_length(I), record_count(H),
    # record_size(H), encryption_type(H), unknown(H) => 16 bytes.
    palmdoc = struct.pack(
        ">HHIHHHH",
        1,
        0,
        text_length,
        text_record_count,
        _RECORD_MAX_BYTES,
        0,
        0,
    )

    exth = _build_exth_header(novel, has_cover=has_cover)
    title_bytes = novel.title.encode("utf-8")
    mobi_header_len = 232
    first_non_book = 1 + text_record_count
    first_image = first_non_book if has_cover else 0xFFFFFFFF
    full_name_offset = len(palmdoc) + mobi_header_len + len(exth)

    mobi_header = struct.pack(
        ">4sIIIIIIIIIIIIIIIII",
        b"MOBI",
        mobi_header_len,
        2,  # mobi_type = 2 (Mobipocket book)
        65001,  # text_encoding = UTF-8
        1,  # unique_id
        6,  # file_version
        0xFFFFFFFF,  # orthographic_index
        0xFFFFFFFF,  # inflection_index
        0xFFFFFFFF,  # index_names
        0xFFFFFFFF,  # index_keys
        0xFFFFFFFF,  # extra_index_0
        0xFFFFFFFF,  # extra_index_1
        0xFFFFFFFF,  # extra_index_2
        0xFFFFFFFF,  # extra_index_3
        0xFFFFFFFF,  # extra_index_4
        0xFFFFFFFF,  # extra_index_5
        first_non_book,
        full_name_offset,
    )
    mobi_header += struct.pack(
        ">IIIIIIIIIII",
        len(title_bytes),
        _mobi_locale(novel.language),
        0,  # input_language
        0,  # output_language
        6,  # min_version
        first_image,
        0,  # huffman_record_offset
        0,  # huffman_record_count
        0,  # huffman_table_offset
        0,  # huffman_table_length
        0x40,  # exth_flags (bit 6 = EXTH present)
    )
    mobi_header += b"\x00" * 36  # unknown / reserved (0x84..0xA8)
    mobi_header += struct.pack(
        ">IIII",
        0xFFFFFFFF,  # drm_offset
        0,  # drm_count
        0,  # drm_size
        0,  # drm_flags
    )
    mobi_header += b"\x00" * 8
    mobi_header += struct.pack(
        ">HHIIIIIIIII",
        1,  # first_content_record
        text_record_count,  # last_content_record
        1,  # unknown
        0xFFFFFFFF,  # fcis_record
        0,  # fcis_count
        0xFFFFFFFF,  # flis_record
        0,  # flis_count
        0,  # unknown
        0,  # unknown
        0xFFFFFFFF,  # first_comp_data
        0,  # num_comp_data
    )
    mobi_header += struct.pack(">IIII", 0xFFFFFFFF, 0, 0, 0xFFFFFFFF)

    assert len(mobi_header) == mobi_header_len
    return palmdoc + mobi_header + exth + _pad4(title_bytes)


def _wrap_pdb(title: str, records: list[bytes]) -> bytes:
    """Wrap records inside a PalmDB (PDB) container with type BOOK / creator MOBI."""
    raw_name = title.encode("ascii", errors="ignore")[:31] or b"Novel"
    db_name = raw_name.ljust(32, b"\x00")
    now_palm = int(time.time()) + _PALM_EPOCH_OFFSET

    header_prefix = struct.pack(
        ">32sHHIIIIII4s4sIIH",
        db_name,
        0,  # attributes
        0,  # version
        now_palm,
        now_palm,
        0,  # backup_date
        0,  # modification_number
        0,  # app_info_id
        0,  # sort_info_id
        b"BOOK",
        b"MOBI",
        1,  # unique_id_seed
        0,  # next_record_list_id
        len(records),
    )

    record_table_size = len(records) * 8
    data_offset = len(header_prefix) + record_table_size + 2  # 2-byte gap after record table

    entries: list[bytes] = []
    cur = data_offset
    for idx, rec in enumerate(records):
        entries.append(struct.pack(">II", cur, idx))
        cur += len(rec)

    return header_prefix + b"".join(entries) + b"\x00\x00" + b"".join(records)


class PrcExporter(BaseExporter):
    """Pure-Python Mobipocket (.prc / .mobi) writer with zero external dependencies."""

    def __init__(self, format_name: str = "prc") -> None:
        self.format_name = format_name.lower().lstrip(".")
        self.extension = self.format_name

    def export(
        self,
        novel: NovelRecord,
        output_path: Path,
        *,
        chapter_indices: set[int] | None = None,
    ) -> ExportResult:
        chapters = select_export_chapters(novel, chapter_indices)
        output_path.parent.mkdir(parents=True, exist_ok=True)

        html_bytes = _build_html_payload(novel, chapters)
        text_records = _split_utf8_records(html_bytes)
        has_cover = bool(novel.cover_bytes)

        record0 = _pack_record0(
            novel,
            text_length=len(html_bytes),
            text_record_count=len(text_records),
            has_cover=has_cover,
        )

        records: list[bytes] = [record0, *text_records]
        if novel.cover_bytes:
            records.append(novel.cover_bytes)
        records.append(b"\xe9\x8e\x0d\x0a")  # Mobipocket EOF record

        pdb_bytes = _wrap_pdb(novel.title, records)
        output_path.write_bytes(pdb_bytes)
        return ExportResult(format=self.format_name, path=output_path, backend="native")
