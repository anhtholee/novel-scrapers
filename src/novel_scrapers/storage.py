"""SQLite local library cache and chapter range utilities."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager, nullcontext
from datetime import UTC, datetime
from pathlib import Path

from novel_scrapers.models import ChapterRecord, NovelInfo, NovelRecord

logger = logging.getLogger(__name__)


def _utc_now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def parse_chapter_range(spec: str, total: int) -> set[int]:
    """Parse 1-based inclusive chapter ranges like '1-50,55,60-' into a set of indices."""
    if total <= 0:
        return set()
    selected: set[int] = set()
    tokens = [t.strip() for t in spec.split(",") if t.strip()]
    if not tokens:
        raise ValueError("Chapter range cannot be empty.")

    for token in tokens:
        if "-" in token:
            parts = token.split("-", 1)
            start_s, end_s = parts[0].strip(), parts[1].strip()
            if not start_s and not end_s:
                raise ValueError(f"Invalid chapter range token: '{token}'")
            start = int(start_s) if start_s else 1
            end = int(end_s) if end_s else total
            if start < 1 or end < 1 or start > end:
                raise ValueError(
                    f"Invalid chapter range '{token}' (1-based start <= end required)."
                )
            if start > total:
                continue
            selected.update(range(start, min(end, total) + 1))
        else:
            idx = int(token)
            if idx < 1:
                raise ValueError(f"Chapter index must be >= 1, got {idx}.")
            if idx <= total:
                selected.add(idx)

    if not selected:
        raise ValueError(f"No chapters matched '{spec}' (total chapters: {total}).")
    return selected


class NovelStore:
    """SQLite persistence for scraped novels, covers, and chapters."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.Lock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    @contextmanager
    def _connect_ctx(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        lock_cm = self._write_lock if write else nullcontext()
        with lock_cm, closing(self._connect()) as conn:
            if write:
                with conn:
                    yield conn
            else:
                yield conn

    def _init_schema(self) -> None:
        with self._connect_ctx(write=True) as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS novels (
                    novel_key TEXT PRIMARY KEY,
                    site_id TEXT NOT NULL,
                    site_novel_id TEXT NOT NULL,
                    source_url TEXT NOT NULL,
                    title TEXT NOT NULL,
                    author TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    language TEXT NOT NULL DEFAULT 'zh-Hant',
                    status TEXT NOT NULL DEFAULT '',
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    cover_url TEXT,
                    cover_bytes BLOB,
                    cover_mime TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS chapters (
                    novel_key TEXT NOT NULL,
                    idx INTEGER NOT NULL,
                    chapter_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    url TEXT NOT NULL,
                    volume TEXT,
                    content_html TEXT,
                    content_text TEXT,
                    fetched_at TEXT,
                    PRIMARY KEY (novel_key, idx),
                    FOREIGN KEY (novel_key) REFERENCES novels(novel_key) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_chapters_id ON chapters(novel_key, chapter_id);
                """
            )

    @staticmethod
    def make_novel_key(site_id: str, site_novel_id: str) -> str:
        return f"{site_id}:{site_novel_id}"

    def upsert_novel_index(
        self,
        novel: NovelInfo,
        *,
        cover_bytes: bytes | None = None,
        cover_mime: str | None = None,
    ) -> NovelRecord:
        """Insert or update novel metadata and TOC while preserving already-fetched chapters."""
        novel_key = self.make_novel_key(novel.site_id, novel.site_novel_id)
        now = _utc_now_iso()

        with self._connect_ctx(write=True) as conn:
            existing_novel = conn.execute(
                "SELECT * FROM novels WHERE novel_key = ?",
                (novel_key,),
            ).fetchone()

            existing_chapters = conn.execute(
                "SELECT chapter_id, content_html, content_text, fetched_at, title "
                "FROM chapters WHERE novel_key = ?",
                (novel_key,),
            ).fetchall()

            cached_by_id: dict[str, tuple[str | None, str | None, str | None, str]] = {
                row["chapter_id"]: (
                    row["content_html"],
                    row["content_text"],
                    row["fetched_at"],
                    row["title"],
                )
                for row in existing_chapters
                if row["content_html"]
            }

            if existing_novel is None:
                conn.execute(
                    """
                    INSERT INTO novels (
                        novel_key, site_id, site_novel_id, source_url, title, author,
                        description, language, status, tags_json, cover_url, cover_bytes,
                        cover_mime, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        novel_key,
                        novel.site_id,
                        novel.site_novel_id,
                        novel.source_url,
                        novel.title,
                        novel.author,
                        novel.description,
                        novel.language,
                        novel.status,
                        json.dumps(novel.tags, ensure_ascii=False),
                        novel.cover_url,
                        cover_bytes,
                        cover_mime,
                        now,
                        now,
                    ),
                )
            else:
                final_cover_bytes = (
                    cover_bytes if cover_bytes is not None else existing_novel["cover_bytes"]
                )
                final_cover_mime = (
                    cover_mime if cover_mime is not None else existing_novel["cover_mime"]
                )
                conn.execute(
                    """
                    UPDATE novels
                    SET source_url = ?, title = ?, author = ?, description = ?,
                        language = ?, status = ?, tags_json = ?, cover_url = ?,
                        cover_bytes = ?, cover_mime = ?, updated_at = ?
                    WHERE novel_key = ?
                    """,
                    (
                        novel.source_url,
                        novel.title,
                        novel.author,
                        novel.description,
                        novel.language,
                        novel.status,
                        json.dumps(novel.tags, ensure_ascii=False),
                        novel.cover_url,
                        final_cover_bytes,
                        final_cover_mime,
                        now,
                        novel_key,
                    ),
                )

            if not novel.chapters and existing_chapters:
                logger.warning(
                    "Refreshed TOC for %s returned 0 chapters; preserving %d existing chapters.",
                    novel_key,
                    len(existing_chapters),
                )
            else:
                conn.execute("DELETE FROM chapters WHERE novel_key = ?", (novel_key,))
                rows_to_insert = []
                for ch in novel.chapters:
                    cached = cached_by_id.get(ch.chapter_id)
                    content_html = cached[0] if cached else None
                    content_text = cached[1] if cached else None
                    fetched_at = cached[2] if cached else None
                    title = ch.title or (cached[3] if cached else "")
                    rows_to_insert.append(
                        (
                            novel_key,
                            ch.index,
                            ch.chapter_id,
                            title,
                            ch.url,
                            ch.volume,
                            content_html,
                            content_text,
                            fetched_at,
                        )
                    )

                conn.executemany(
                    """
                    INSERT INTO chapters (
                        novel_key, idx, chapter_id, title, url, volume,
                        content_html, content_text, fetched_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows_to_insert,
                )

        record = self.get_novel(novel_key)
        if record is None:
            raise RuntimeError(f"Failed to load persisted novel '{novel_key}'.")
        return record

    def save_chapter_content(
        self,
        novel_key: str,
        idx: int,
        title: str,
        content_html: str,
        content_text: str,
    ) -> None:
        """Persist cleaned content for a single chapter immediately."""
        now = _utc_now_iso()
        with self._connect_ctx(write=True) as conn:
            conn.execute(
                """
                UPDATE chapters
                SET title = ?, content_html = ?, content_text = ?, fetched_at = ?
                WHERE novel_key = ? AND idx = ?
                """,
                (title, content_html, content_text, now, novel_key, idx),
            )
            conn.execute(
                "UPDATE novels SET updated_at = ? WHERE novel_key = ?",
                (now, novel_key),
            )

    def get_novel(self, identifier: str) -> NovelRecord | None:
        """Find a cached novel by novel_key, source_url, or title."""
        ident = identifier.strip()
        with self._connect_ctx() as conn:
            row = conn.execute(
                "SELECT * FROM novels WHERE novel_key = ? OR source_url = ?",
                (ident, ident),
            ).fetchone()
            if row is None:
                matches = conn.execute(
                    "SELECT * FROM novels WHERE LOWER(title) = LOWER(?) ORDER BY updated_at DESC",
                    (ident,),
                ).fetchall()
                if not matches:
                    escaped = _escape_like(ident)
                    matches = conn.execute(
                        "SELECT * FROM novels WHERE title LIKE ? ESCAPE '\\' "
                        "ORDER BY updated_at DESC",
                        (f"%{escaped}%",),
                    ).fetchall()
                if len(matches) > 1:
                    keys = ", ".join(f"{m['novel_key']} ({m['title']})" for m in matches)
                    raise ValueError(
                        f"Multiple cached novels matched '{identifier}': {keys}. "
                        "Specify the exact novel_key."
                    )
                row = matches[0] if matches else None

            if row is None:
                return None

            chapter_rows = conn.execute(
                "SELECT * FROM chapters WHERE novel_key = ? ORDER BY idx ASC",
                (row["novel_key"],),
            ).fetchall()

        chapters = [
            ChapterRecord(
                index=int(ch["idx"]),
                chapter_id=str(ch["chapter_id"]),
                title=str(ch["title"]),
                url=str(ch["url"]),
                volume=ch["volume"],
                content_html=ch["content_html"],
                content_text=ch["content_text"],
                fetched_at=ch["fetched_at"],
            )
            for ch in chapter_rows
        ]
        return NovelRecord(
            novel_key=str(row["novel_key"]),
            site_id=str(row["site_id"]),
            site_novel_id=str(row["site_novel_id"]),
            source_url=str(row["source_url"]),
            title=str(row["title"]),
            author=str(row["author"]),
            description=str(row["description"]),
            language=str(row["language"]),
            status=str(row["status"]),
            tags=list(json.loads(row["tags_json"] or "[]")),
            cover_url=row["cover_url"],
            cover_bytes=bytes(row["cover_bytes"]) if row["cover_bytes"] is not None else None,
            cover_mime=row["cover_mime"],
            chapters=chapters,
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    def list_novels(self) -> list[dict[str, object]]:
        """Return summary rows for all novels in the local library."""
        with self._connect_ctx() as conn:
            rows = conn.execute(
                """
                SELECT
                    n.novel_key,
                    n.site_id,
                    n.title,
                    n.author,
                    n.status,
                    n.source_url,
                    n.updated_at,
                    COUNT(c.idx) AS total_chapters,
                    SUM(CASE WHEN c.content_html IS NOT NULL AND c.content_html != ''
                        THEN 1 ELSE 0 END) AS fetched_chapters
                FROM novels n
                LEFT JOIN chapters c ON c.novel_key = n.novel_key
                GROUP BY n.novel_key
                ORDER BY n.updated_at DESC
                """
            ).fetchall()
        return [dict(r) for r in rows]
