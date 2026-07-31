"""SQLite storage: channels, poll cursor, settings, messages, seen state."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Iterator

from newsdesk import config
from newsdesk.config import DB_PATH


class NewsFilter(str, Enum):
    ALL = "all"
    UNSEEN = "unseen"
    SEEN = "seen"
    FAVORITES = "favorites"


@dataclass(frozen=True)
class NewsRow:
    channel_key: str
    channel_label: str
    message_id: int
    date_utc: str
    text: str
    is_seen: bool
    link_fetches: str = "[]"
    is_favorite: bool = False
    favorite_note: str = ""


@dataclass(frozen=True)
class ChannelRow:
    id: int
    channel_key: str
    display_username: str
    enabled: bool


def _pragma_fk(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA foreign_keys=ON")


def _ensure_link_fetches_column(conn: sqlite3.Connection) -> None:
    cols = {row[1] for row in conn.execute("PRAGMA table_info(messages)").fetchall()}
    if "link_fetches" not in cols:
        conn.execute(
            "ALTER TABLE messages ADD COLUMN link_fetches TEXT NOT NULL DEFAULT '[]'"
        )


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    _pragma_fk(conn)
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    _pragma_fk(conn)
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS channels (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel_key TEXT NOT NULL UNIQUE,
            display_username TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS channel_poll_state (
            channel_key TEXT PRIMARY KEY,
            last_message_id INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (channel_key) REFERENCES channels(channel_key) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS messages (
            channel_key TEXT NOT NULL,
            message_id INTEGER NOT NULL,
            channel_label TEXT,
            date_utc TEXT NOT NULL DEFAULT '',
            text TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (channel_key, message_id)
        );
        CREATE TABLE IF NOT EXISTS seen (
            channel_key TEXT NOT NULL,
            message_id INTEGER NOT NULL,
            seen_at TEXT NOT NULL,
            PRIMARY KEY (channel_key, message_id)
        );
        CREATE INDEX IF NOT EXISTS idx_messages_date ON messages(date_utc DESC);
        CREATE INDEX IF NOT EXISTS idx_seen_lookup ON seen(channel_key, message_id);
        CREATE TABLE IF NOT EXISTS favorites (
            channel_key TEXT NOT NULL,
            message_id INTEGER NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            PRIMARY KEY (channel_key, message_id)
        );
        CREATE INDEX IF NOT EXISTS idx_favorites_created ON favorites(created_at DESC);
        """
    )
    _ensure_link_fetches_column(conn)
    conn.execute("PRAGMA journal_mode=WAL")
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "INSERT OR IGNORE INTO settings (key, value) VALUES ('poll_interval_sec', ?)",
        (str(config.POLL_INTERVAL_SEC),),
    )
    conn.commit()


def bootstrap_channels_and_poll_state(conn: sqlite3.Connection) -> None:
    """One-time: legacy JSON poll file, else default channel list."""
    n = int(conn.execute("SELECT COUNT(*) AS c FROM channels").fetchone()["c"])
    if n > 0:
        _merge_legacy_poll_json_if_any(conn)
        return
    p = config.POLL_STATE_PATH
    if p.is_file():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            data = {}
        for key, mid in data.items():
            ck = key.lstrip("@")
            disp = f"@{ck}"
            conn.execute(
                """
                INSERT OR IGNORE INTO channels (channel_key, display_username, enabled, created_at)
                VALUES (?, ?, 1, ?)
                """,
                (ck, disp, now_iso()),
            )
            conn.execute(
                """
                INSERT INTO channel_poll_state (channel_key, last_message_id) VALUES (?, ?)
                ON CONFLICT(channel_key) DO UPDATE SET last_message_id = excluded.last_message_id
                """,
                (ck, int(mid)),
            )
        conn.commit()
    n2 = int(conn.execute("SELECT COUNT(*) AS c FROM channels").fetchone()["c"])
    if n2 == 0:
        for u in config.DEFAULT_CHANNEL_USERNAMES:
            add_channel(conn, u, commit=False)
        conn.commit()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _merge_legacy_poll_json_if_any(conn: sqlite3.Connection) -> None:
    p = config.POLL_STATE_PATH
    if not p.is_file():
        return
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return
    for key, mid in data.items():
        ck = key.lstrip("@")
        row = conn.execute(
            "SELECT 1 FROM channels WHERE channel_key = ?", (ck,)
        ).fetchone()
        if not row:
            continue
        conn.execute(
            """
            INSERT INTO channel_poll_state (channel_key, last_message_id) VALUES (?, ?)
            ON CONFLICT(channel_key) DO UPDATE SET last_message_id = excluded.last_message_id
            """,
            (ck, int(mid)),
        )
    conn.commit()


def normalize_username_input(raw: str) -> tuple[str, str]:
    """Return (display_username with @, channel_key without @)."""
    s = (raw or "").strip()
    if not s:
        raise ValueError("Empty username")
    if not s.startswith("@"):
        s = "@" + s
    key = s[1:]
    if not key or len(key) > 64:
        raise ValueError("Invalid username")
    return s, key


def add_channel(conn: sqlite3.Connection, username_input: str, *, commit: bool = True) -> tuple[bool, str]:
    try:
        disp, ck = normalize_username_input(username_input)
    except ValueError as e:
        return False, str(e)
    try:
        conn.execute(
            """
            INSERT INTO channels (channel_key, display_username, enabled, created_at)
            VALUES (?, ?, 1, ?)
            """,
            (ck, disp, now_iso()),
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO channel_poll_state (channel_key, last_message_id)
            VALUES (?, 0)
            """,
            (ck,),
        )
        if commit:
            conn.commit()
        return True, ""
    except sqlite3.IntegrityError:
        return False, "Channel already subscribed"


def remove_channel(conn: sqlite3.Connection, channel_key: str) -> None:
    conn.execute("DELETE FROM channels WHERE channel_key = ?", (channel_key,))
    conn.execute("DELETE FROM messages WHERE channel_key = ?", (channel_key,))
    conn.execute("DELETE FROM seen WHERE channel_key = ?", (channel_key,))
    conn.execute("DELETE FROM favorites WHERE channel_key = ?", (channel_key,))
    conn.commit()


def set_channel_enabled(conn: sqlite3.Connection, channel_key: str, enabled: bool) -> None:
    conn.execute(
        "UPDATE channels SET enabled = ? WHERE channel_key = ?",
        (1 if enabled else 0, channel_key),
    )
    conn.commit()


def list_channels(conn: sqlite3.Connection) -> list[ChannelRow]:
    cur = conn.execute(
        "SELECT id, channel_key, display_username, enabled FROM channels ORDER BY id ASC"
    )
    return [
        ChannelRow(
            id=int(r["id"]),
            channel_key=r["channel_key"],
            display_username=r["display_username"],
            enabled=bool(r["enabled"]),
        )
        for r in cur
    ]


def list_enabled_channel_usernames(conn: sqlite3.Connection) -> list[str]:
    cur = conn.execute(
        "SELECT display_username FROM channels WHERE enabled = 1 ORDER BY id ASC"
    )
    return [str(r[0]) for r in cur]


def load_poll_state_for_subscriptions(conn: sqlite3.Connection) -> dict[str, int]:
    state: dict[str, int] = {}
    cur = conn.execute(
        """
        SELECT c.channel_key, COALESCE(p.last_message_id, 0) AS lid
        FROM channels c
        LEFT JOIN channel_poll_state p ON p.channel_key = c.channel_key
        WHERE c.enabled = 1
        """
    )
    for r in cur:
        state[str(r["channel_key"])] = int(r["lid"])
    return state


def save_poll_state(conn: sqlite3.Connection, state: dict[str, int]) -> None:
    for ck, mid in state.items():
        conn.execute(
            """
            INSERT INTO channel_poll_state (channel_key, last_message_id) VALUES (?, ?)
            ON CONFLICT(channel_key) DO UPDATE SET last_message_id = excluded.last_message_id
            """,
            (ck, mid),
        )
    conn.commit()


def get_setting(conn: sqlite3.Connection, key: str, default: str) -> str:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return str(row[0]) if row else default


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()


def get_poll_interval_sec(conn: sqlite3.Connection) -> int:
    v = get_setting(conn, "poll_interval_sec", str(config.POLL_INTERVAL_SEC))
    try:
        n = int(v)
    except ValueError:
        n = config.POLL_INTERVAL_SEC
    return max(10, min(600, n))


@contextmanager
def get_connection(path: Path | None = None) -> Iterator[sqlite3.Connection]:
    p = path or DB_PATH
    conn = _connect(p)
    try:
        init_schema(conn)
        yield conn
    finally:
        conn.close()


def update_messages_link_fetches_batch(conn: sqlite3.Connection, records: list[dict]) -> None:
    """Persist link_fetches JSON for rows already inserted (after async enrichment)."""
    if not records:
        return
    rows = [
        (r.get("link_fetches") or "[]", r["channel_key"], int(r["message_id"]))
        for r in records
    ]
    conn.executemany(
        "UPDATE messages SET link_fetches = ? WHERE channel_key = ? AND message_id = ?",
        rows,
    )
    conn.commit()


def insert_messages(
    conn: sqlite3.Connection, records: list[dict]
) -> list[tuple[str, int]]:
    if not records:
        return []
    inserted: list[tuple[str, int]] = []
    for r in records:
        ck = r["channel_key"]
        mid = int(r["message_id"])
        try:
            conn.execute(
                """
                INSERT INTO messages (channel_key, message_id, channel_label, date_utc, text, link_fetches)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    ck,
                    mid,
                    r.get("channel") or ck,
                    r.get("date_utc") or "",
                    r.get("text") or "",
                    r.get("link_fetches") or "[]",
                ),
            )
            inserted.append((ck, mid))
        except sqlite3.IntegrityError:
            continue
    conn.commit()
    return inserted


def list_messages(
    conn: sqlite3.Connection,
    filter_mode: NewsFilter,
    limit: int | None = None,
    start_utc: str | None = None,
    end_utc: str | None = None,
    query: str | None = None,
    channel_key: str | None = None,
) -> list[NewsRow]:
    base = """
        SELECT m.channel_key, m.channel_label, m.message_id, m.date_utc, m.text,
               COALESCE(m.link_fetches, '[]') AS link_fetches,
               CASE WHEN s.channel_key IS NOT NULL THEN 1 ELSE 0 END AS is_seen,
               CASE WHEN f.channel_key IS NOT NULL THEN 1 ELSE 0 END AS is_favorite,
               COALESCE(f.note, '') AS favorite_note
        FROM messages m
        LEFT JOIN seen s
          ON s.channel_key = m.channel_key AND s.message_id = m.message_id
        LEFT JOIN favorites f
          ON f.channel_key = m.channel_key AND f.message_id = m.message_id
    """
    where_clauses: list[str] = []
    params: list[object] = []
    if filter_mode == NewsFilter.UNSEEN:
        where_clauses.append("s.channel_key IS NULL")
    elif filter_mode == NewsFilter.SEEN:
        where_clauses.append("s.channel_key IS NOT NULL")
    elif filter_mode == NewsFilter.FAVORITES:
        where_clauses.append("f.channel_key IS NOT NULL")

    if channel_key:
        where_clauses.append("m.channel_key = ?")
        params.append(channel_key)

    if start_utc:
        where_clauses.append("m.date_utc >= ?")
        params.append(start_utc)
    if end_utc:
        where_clauses.append("m.date_utc <= ?")
        params.append(end_utc)

    q = (query or "").strip()
    if q:
        # SQLite LIKE is case-insensitive for ASCII by default; using LOWER keeps it predictable.
        where_clauses.append(
            "("
            "LOWER(m.text) LIKE ? OR "
            "LOWER(COALESCE(m.channel_label, '')) LIKE ? OR "
            "LOWER(COALESCE(m.link_fetches, '')) LIKE ?"
            ")"
        )
        like = f"%{q.lower()}%"
        params.extend([like, like, like])

    where = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
    order = (
        "ORDER BY f.created_at DESC, m.date_utc DESC, m.message_id DESC"
        if filter_mode == NewsFilter.FAVORITES
        else "ORDER BY m.date_utc DESC, m.message_id DESC"
    )
    if limit is not None and limit > 0:
        sql = f"{base} {where} {order} LIMIT ?"
        params.append(limit)
    else:
        sql = f"{base} {where} {order}"
    cur = conn.execute(sql, tuple(params))
    rows = []
    for row in cur:
        rows.append(
            NewsRow(
                channel_key=row["channel_key"],
                channel_label=row["channel_label"] or row["channel_key"],
                message_id=row["message_id"],
                date_utc=row["date_utc"] or "",
                text=row["text"] or "",
                is_seen=bool(row["is_seen"]),
                link_fetches=str(row["link_fetches"] if row["link_fetches"] is not None else "[]"),
                is_favorite=bool(row["is_favorite"]),
                favorite_note=str(row["favorite_note"] or ""),
            )
        )
    return rows


def unseen_count(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        """
        SELECT COUNT(*) AS c FROM messages m
        LEFT JOIN seen s ON s.channel_key = m.channel_key AND s.message_id = m.message_id
        WHERE s.channel_key IS NULL
        """
    ).fetchone()
    return int(row["c"]) if row else 0


def unseen_counts_by_channel(conn: sqlite3.Connection) -> dict[str, int]:
    cur = conn.execute(
        """
        SELECT m.channel_key, COUNT(*) AS c
        FROM messages m
        LEFT JOIN seen s ON s.channel_key = m.channel_key AND s.message_id = m.message_id
        WHERE s.channel_key IS NULL
        GROUP BY m.channel_key
        """
    )
    return {str(r["channel_key"]): int(r["c"]) for r in cur}


def message_count(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COUNT(*) AS c FROM messages").fetchone()
    return int(row["c"]) if row else 0


def mark_seen(conn: sqlite3.Connection, channel_key: str, message_id: int) -> None:
    t = now_iso()
    conn.execute(
        "INSERT OR IGNORE INTO seen (channel_key, message_id, seen_at) VALUES (?, ?, ?)",
        (channel_key, message_id, t),
    )
    conn.commit()


def mark_seen_many(
    conn: sqlite3.Connection, pairs: list[tuple[str, int]]
) -> None:
    if not pairs:
        return
    t = now_iso()
    conn.executemany(
        "INSERT OR IGNORE INTO seen (channel_key, message_id, seen_at) VALUES (?, ?, ?)",
        [(ck, mid, t) for ck, mid in pairs],
    )
    conn.commit()


def mark_unseen(conn: sqlite3.Connection, channel_key: str, message_id: int) -> None:
    conn.execute(
        "DELETE FROM seen WHERE channel_key = ? AND message_id = ?",
        (channel_key, message_id),
    )
    conn.commit()


def mark_unseen_many(conn: sqlite3.Connection, pairs: list[tuple[str, int]]) -> None:
    if not pairs:
        return
    conn.executemany(
        "DELETE FROM seen WHERE channel_key = ? AND message_id = ?",
        pairs,
    )
    conn.commit()


def mark_all_seen(conn: sqlite3.Connection) -> None:
    t = now_iso()
    conn.execute(
        """
        INSERT OR IGNORE INTO seen (channel_key, message_id, seen_at)
        SELECT m.channel_key, m.message_id, ?
        FROM messages m
        LEFT JOIN seen s ON s.channel_key = m.channel_key AND s.message_id = m.message_id
        WHERE s.channel_key IS NULL
        """,
        (t,),
    )
    conn.commit()


def delete_message(conn: sqlite3.Connection, channel_key: str, message_id: int) -> None:
    conn.execute(
        "DELETE FROM messages WHERE channel_key = ? AND message_id = ?",
        (channel_key, message_id),
    )
    conn.execute(
        "DELETE FROM seen WHERE channel_key = ? AND message_id = ?",
        (channel_key, message_id),
    )
    conn.execute(
        "DELETE FROM favorites WHERE channel_key = ? AND message_id = ?",
        (channel_key, message_id),
    )
    conn.commit()


def delete_messages_many(conn: sqlite3.Connection, pairs: list[tuple[str, int]]) -> None:
    if not pairs:
        return
    for ck, mid in pairs:
        conn.execute(
            "DELETE FROM messages WHERE channel_key = ? AND message_id = ?",
            (ck, mid),
        )
        conn.execute(
            "DELETE FROM seen WHERE channel_key = ? AND message_id = ?",
            (ck, mid),
        )
        conn.execute(
            "DELETE FROM favorites WHERE channel_key = ? AND message_id = ?",
            (ck, mid),
        )
    conn.commit()


def delete_all_messages(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM messages")
    conn.execute("DELETE FROM seen")
    conn.execute("DELETE FROM favorites")
    conn.commit()


def add_favorite(
    conn: sqlite3.Connection,
    channel_key: str,
    message_id: int,
    note: str = "",
) -> None:
    conn.execute(
        """
        INSERT INTO favorites (channel_key, message_id, note, created_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(channel_key, message_id) DO UPDATE SET note = excluded.note
        """,
        (channel_key, message_id, note or "", now_iso()),
    )
    conn.commit()


def add_favorites_many(
    conn: sqlite3.Connection,
    pairs: list[tuple[str, int]],
    note: str = "",
) -> None:
    if not pairs:
        return
    t = now_iso()
    conn.executemany(
        """
        INSERT INTO favorites (channel_key, message_id, note, created_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(channel_key, message_id) DO UPDATE SET note = excluded.note
        """,
        [(ck, mid, note or "", t) for ck, mid in pairs],
    )
    conn.commit()


def remove_favorite(conn: sqlite3.Connection, channel_key: str, message_id: int) -> None:
    conn.execute(
        "DELETE FROM favorites WHERE channel_key = ? AND message_id = ?",
        (channel_key, message_id),
    )
    conn.commit()


def remove_favorites_many(conn: sqlite3.Connection, pairs: list[tuple[str, int]]) -> None:
    if not pairs:
        return
    conn.executemany(
        "DELETE FROM favorites WHERE channel_key = ? AND message_id = ?",
        pairs,
    )
    conn.commit()


def update_favorite_note(
    conn: sqlite3.Connection, channel_key: str, message_id: int, note: str
) -> bool:
    cur = conn.execute(
        "UPDATE favorites SET note = ? WHERE channel_key = ? AND message_id = ?",
        (note, channel_key, message_id),
    )
    conn.commit()
    return cur.rowcount > 0


def migrate_jsonl(conn: sqlite3.Connection, jsonl_path: Path) -> int:
    if not jsonl_path.is_file():
        return 0
    imported = 0
    with jsonl_path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            if "channel_key" not in r or "message_id" not in r:
                continue
            try:
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO messages
                    (channel_key, message_id, channel_label, date_utc, text, link_fetches)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        r["channel_key"],
                        int(r["message_id"]),
                        r.get("channel") or r["channel_key"],
                        r.get("date_utc") or "",
                        r.get("text") or "",
                        r.get("link_fetches") or "[]",
                    ),
                )
                if cur.rowcount:
                    imported += 1
            except (sqlite3.Error, TypeError, ValueError):
                continue
    conn.commit()
    return imported
