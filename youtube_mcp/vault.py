"""Local SHA-256 SQLite FTS5 Vault for Roshi's YouTube MCP.

Multi-user & multi-channel first-class relational schema:
  - `accounts`: Google users (TWiN's Bridge browser profiles, OAuth2 API users, Takeout archives)
  - `channels`: YouTube channels & Brand Accounts linked to one or more Google accounts
  - `videos`: Uploaded/synced videos & Shorts (metadata, stats, privacy, chapters, oEmbed status)
  - `comments`: Non-destructive comment threads & replies (`original_text`, `edit_history_json`,
    `moderation_status`, `is_hearted`, `is_pinned`, `deleted_remotely_at`, `sha256`)
  - `playlists` & `playlist_items`: Playlists & ordered video membership
  - `captions`: Caption tracks & searchable transcript text
  - `subscriptions`: Channel subscriptions & feed items
  - `analytics_snapshots`: Channel & video analytics time-series / metric captures
  - `api_quota_usage`: Daily YouTube Data API v3 quota unit ledger per account
  - `drafts`, `scheduled_uploads`, `cadence_series`, `cadence_items`, `watch_rules`, `audit_log`
  - `vault_fts`: Full-text FTS5 index across channels, videos, comments, playlists, captions & drafts

Non-destructive chain-of-custody:
  - Updates preserve `original_text` and append changes to `edit_history_json`.
  - Respects `YouTubePolicy` ignore lists and redaction rules on every read/search/export.
  - Exports SHA-256 verified bundles (`SUMMARY.md`, `vault.json`, `videos.csv`, `comments.csv`, `MANIFEST_SHA256.json`).
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .config import (
    DEFAULT_DAILY_QUOTA_LIMIT,
    ensure_private_dir,
    get_default_config_dir,
    get_default_exports_dir,
    get_default_vault_dir,
)
from .policy import load_policy
from .watch_delta import (
    compute_item_signature,
    compute_surface_signature,
    default_delta_snapshot_path,
    diff_delta_snapshots,
    load_delta_snapshots,
    make_auto_star_meta,
    maybe_register_emissary_cadence,
    maybe_star_conversation,
    save_delta_snapshots,
    should_unstar_for_rule,
)


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _pacific_today() -> str:
    """YouTube Data API v3 daily quota resets at midnight Pacific Time."""
    try:
        return dt.datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()
    except Exception:
        return dt.datetime.now(dt.timezone.utc).date().isoformat()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class YouTubeVault:
    """Thread-safe SQLite FTS5 vault for multi-user, multi-channel YouTube data & cadences."""

    def __init__(self, vault_dir: Path | None = None, *, config_dir: Path | None = None) -> None:
        self.vault_dir = ensure_private_dir(Path(vault_dir or get_default_vault_dir()))
        self.config_dir = Path(config_dir) if config_dir else get_default_config_dir()
        self.db_path = self.vault_dir / "youtube_vault.db"
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=20.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS accounts (
                    account_id TEXT PRIMARY KEY,
                    auth_mode TEXT NOT NULL,
                    email TEXT DEFAULT '',
                    display_name TEXT DEFAULT '',
                    browser TEXT DEFAULT '',
                    profile_directory TEXT DEFAULT '',
                    is_default INTEGER DEFAULT 0,
                    status TEXT DEFAULT 'connected',
                    meta_json TEXT DEFAULT '{}',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS channels (
                    channel_id TEXT PRIMARY KEY,
                    account_id TEXT DEFAULT '',
                    title TEXT NOT NULL,
                    handle TEXT DEFAULT '',
                    channel_type TEXT DEFAULT 'personal',
                    custom_url TEXT DEFAULT '',
                    studio_url TEXT DEFAULT '',
                    description TEXT DEFAULT '',
                    country TEXT DEFAULT '',
                    uploads_playlist_id TEXT DEFAULT '',
                    subscriber_count INTEGER DEFAULT 0,
                    video_count INTEGER DEFAULT 0,
                    view_count INTEGER DEFAULT 0,
                    is_default_for_account INTEGER DEFAULT 0,
                    is_global_default INTEGER DEFAULT 0,
                    meta_json TEXT DEFAULT '{}',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS videos (
                    video_id TEXT PRIMARY KEY,
                    channel_id TEXT DEFAULT '',
                    account_id TEXT DEFAULT '',
                    title TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    original_description TEXT DEFAULT '',
                    edit_history_json TEXT DEFAULT '[]',
                    privacy_status TEXT DEFAULT 'public',
                    publish_at TEXT DEFAULT '',
                    published_at TEXT DEFAULT '',
                    duration_iso TEXT DEFAULT '',
                    duration_seconds INTEGER DEFAULT 0,
                    is_short INTEGER DEFAULT 0,
                    made_for_kids INTEGER DEFAULT 0,
                    category_id TEXT DEFAULT '28',
                    tags_json TEXT DEFAULT '[]',
                    chapters_json TEXT DEFAULT '[]',
                    thumbnail_url TEXT DEFAULT '',
                    video_url TEXT DEFAULT '',
                    studio_url TEXT DEFAULT '',
                    view_count INTEGER DEFAULT 0,
                    like_count INTEGER DEFAULT 0,
                    comment_count INTEGER DEFAULT 0,
                    oembed_verified INTEGER DEFAULT 0,
                    oembed_checked_at TEXT DEFAULT '',
                    sha256 TEXT NOT NULL,
                    meta_json TEXT DEFAULT '{}',
                    deleted_remotely_at TEXT DEFAULT '',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS comments (
                    comment_id TEXT PRIMARY KEY,
                    video_id TEXT NOT NULL,
                    channel_id TEXT DEFAULT '',
                    account_id TEXT DEFAULT '',
                    parent_comment_id TEXT DEFAULT '',
                    author_name TEXT DEFAULT '',
                    author_handle TEXT DEFAULT '',
                    author_channel_id TEXT DEFAULT '',
                    body TEXT NOT NULL,
                    original_text TEXT NOT NULL,
                    edit_history_json TEXT DEFAULT '[]',
                    published_at TEXT DEFAULT '',
                    like_count INTEGER DEFAULT 0,
                    reply_count INTEGER DEFAULT 0,
                    moderation_status TEXT DEFAULT 'published',
                    is_channel_owner INTEGER DEFAULT 0,
                    is_hearted INTEGER DEFAULT 0,
                    is_pinned INTEGER DEFAULT 0,
                    replied_by_owner INTEGER DEFAULT 0,
                    sha256 TEXT NOT NULL,
                    meta_json TEXT DEFAULT '{}',
                    deleted_remotely_at TEXT DEFAULT '',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS playlists (
                    playlist_id TEXT PRIMARY KEY,
                    channel_id TEXT DEFAULT '',
                    account_id TEXT DEFAULT '',
                    title TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    privacy_status TEXT DEFAULT 'public',
                    item_count INTEGER DEFAULT 0,
                    playlist_url TEXT DEFAULT '',
                    meta_json TEXT DEFAULT '{}',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS playlist_items (
                    playlist_item_id TEXT PRIMARY KEY,
                    playlist_id TEXT NOT NULL,
                    video_id TEXT NOT NULL,
                    position INTEGER DEFAULT 0,
                    title TEXT DEFAULT '',
                    added_at TEXT DEFAULT '',
                    meta_json TEXT DEFAULT '{}',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS captions (
                    caption_id TEXT PRIMARY KEY,
                    video_id TEXT NOT NULL,
                    channel_id TEXT DEFAULT '',
                    language TEXT DEFAULT 'en',
                    name TEXT DEFAULT '',
                    track_kind TEXT DEFAULT 'standard',
                    is_draft INTEGER DEFAULT 0,
                    format TEXT DEFAULT 'srt',
                    content TEXT DEFAULT '',
                    transcript_text TEXT DEFAULT '',
                    sha256 TEXT NOT NULL,
                    meta_json TEXT DEFAULT '{}',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS localizations (
                    resource_type TEXT NOT NULL,
                    resource_id TEXT NOT NULL,
                    language TEXT NOT NULL,
                    channel_id TEXT DEFAULT '',
                    account_id TEXT DEFAULT '',
                    title TEXT DEFAULT '',
                    description TEXT DEFAULT '',
                    chapters_json TEXT DEFAULT '[]',
                    sha256 TEXT NOT NULL,
                    meta_json TEXT DEFAULT '{}',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (resource_type, resource_id, language)
                );

                CREATE TABLE IF NOT EXISTS subscriptions (
                    subscription_id TEXT PRIMARY KEY,
                    account_id TEXT DEFAULT '',
                    channel_id TEXT DEFAULT '',
                    target_channel_id TEXT DEFAULT '',
                    target_title TEXT NOT NULL,
                    target_url TEXT DEFAULT '',
                    subscribed_at TEXT DEFAULT '',
                    meta_json TEXT DEFAULT '{}',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS analytics_snapshots (
                    snapshot_id TEXT PRIMARY KEY,
                    channel_id TEXT DEFAULT '',
                    account_id TEXT DEFAULT '',
                    video_id TEXT DEFAULT '',
                    period TEXT DEFAULT '',
                    start_date TEXT DEFAULT '',
                    end_date TEXT DEFAULT '',
                    views INTEGER DEFAULT 0,
                    estimated_minutes_watched REAL DEFAULT 0,
                    average_view_duration REAL DEFAULT 0,
                    average_view_percentage REAL DEFAULT 0,
                    subscribers_gained INTEGER DEFAULT 0,
                    subscribers_lost INTEGER DEFAULT 0,
                    likes INTEGER DEFAULT 0,
                    comments INTEGER DEFAULT 0,
                    shares INTEGER DEFAULT 0,
                    impressions INTEGER DEFAULT 0,
                    ctr_percent REAL DEFAULT 0,
                    metrics_json TEXT DEFAULT '{}',
                    captured_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS api_quota_usage (
                    quota_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id TEXT NOT NULL,
                    quota_date TEXT NOT NULL,
                    endpoint TEXT NOT NULL,
                    units INTEGER NOT NULL,
                    channel_id TEXT DEFAULT '',
                    recorded_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS drafts (
                    draft_id TEXT PRIMARY KEY,
                    account_id TEXT DEFAULT '',
                    channel_id TEXT DEFAULT '',
                    kind TEXT DEFAULT 'video_upload',
                    title TEXT DEFAULT '',
                    body TEXT NOT NULL,
                    target_id TEXT DEFAULT '',
                    video_path TEXT DEFAULT '',
                    thumbnail_path TEXT DEFAULT '',
                    playlist_id TEXT DEFAULT '',
                    privacy_status TEXT DEFAULT 'private',
                    scheduled_for TEXT DEFAULT '',
                    meta_json TEXT DEFAULT '{}',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS scheduled_uploads (
                    schedule_id TEXT PRIMARY KEY,
                    account_id TEXT DEFAULT '',
                    channel_id TEXT DEFAULT '',
                    title TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    video_path TEXT NOT NULL,
                    thumbnail_path TEXT DEFAULT '',
                    playlist_id TEXT DEFAULT '',
                    tags_json TEXT DEFAULT '[]',
                    category_id TEXT DEFAULT '28',
                    privacy_status TEXT DEFAULT 'public',
                    made_for_kids INTEGER DEFAULT 0,
                    schedule_at TEXT NOT NULL,
                    transport TEXT DEFAULT 'auto',
                    cadence_id TEXT DEFAULT '',
                    episode_key TEXT DEFAULT '',
                    status TEXT DEFAULT 'scheduled',
                    video_id TEXT DEFAULT '',
                    result_json TEXT DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS cadence_series (
                    cadence_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    slug TEXT UNIQUE NOT NULL,
                    description TEXT DEFAULT '',
                    account_id TEXT DEFAULT '',
                    channel_id TEXT DEFAULT '',
                    playlist_id TEXT DEFAULT '',
                    timezone TEXT DEFAULT 'America/Chicago',
                    weekdays_json TEXT DEFAULT '["tue","thu"]',
                    post_time_local TEXT DEFAULT '09:30',
                    privacy_status TEXT DEFAULT 'public',
                    transport TEXT DEFAULT 'auto',
                    enabled INTEGER DEFAULT 1,
                    meta_json TEXT DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS cadence_items (
                    item_id TEXT PRIMARY KEY,
                    cadence_id TEXT NOT NULL,
                    episode_index INTEGER NOT NULL,
                    episode_key TEXT NOT NULL,
                    title TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    video_path TEXT DEFAULT '',
                    thumbnail_path TEXT DEFAULT '',
                    tags_json TEXT DEFAULT '[]',
                    playlist_id TEXT DEFAULT '',
                    reference_url TEXT DEFAULT '',
                    scheduled_for TEXT DEFAULT '',
                    schedule_id TEXT DEFAULT '',
                    status TEXT DEFAULT 'staged',
                    published_video_id TEXT DEFAULT '',
                    published_url TEXT DEFAULT '',
                    meta_json TEXT DEFAULT '{}',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS watch_rules (
                    rule_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    surface TEXT DEFAULT 'comments',
                    channel_id TEXT DEFAULT '',
                    account_id TEXT DEFAULT '',
                    keywords_json TEXT DEFAULT '[]',
                    notify_agent_board INTEGER DEFAULT 1,
                    notify_speech INTEGER DEFAULT 0,
                    enabled INTEGER DEFAULT 1,
                    last_triggered_at TEXT DEFAULT '',
                    meta_json TEXT DEFAULT '{}',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS audit_log (
                    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_type TEXT NOT NULL,
                    surface TEXT DEFAULT '',
                    account_id TEXT DEFAULT '',
                    channel_id TEXT DEFAULT '',
                    target_id TEXT DEFAULT '',
                    summary TEXT DEFAULT '',
                    payload_json TEXT DEFAULT '{}',
                    created_at TEXT NOT NULL
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS vault_fts USING fts5(
                    item_id UNINDEXED,
                    item_type,
                    channel_id,
                    author,
                    title,
                    body
                );
                """
            )
            self._ensure_column(conn, "videos", "localizations_json", "TEXT DEFAULT '{}'")
            self._ensure_column(conn, "videos", "default_language", "TEXT DEFAULT ''")
            self._ensure_column(conn, "videos", "default_audio_language", "TEXT DEFAULT ''")
            self._ensure_column(conn, "playlists", "localizations_json", "TEXT DEFAULT '{}'")
            self._ensure_column(conn, "playlists", "default_language", "TEXT DEFAULT ''")
            self._ensure_column(conn, "captions", "is_draft", "INTEGER DEFAULT 0")
            self._ensure_column(conn, "captions", "format", "TEXT DEFAULT 'srt'")
            self._ensure_column(conn, "captions", "content", "TEXT DEFAULT ''")

    def _ensure_column(self, conn: sqlite3.Connection, table: str, col: str, ddl: str) -> None:
        existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if col not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")

    def _upsert_fts(
        self,
        conn: sqlite3.Connection,
        *,
        item_id: str,
        item_type: str,
        channel_id: str,
        author: str,
        title: str,
        body: str,
    ) -> None:
        conn.execute("DELETE FROM vault_fts WHERE item_id = ? AND item_type = ?", (item_id, item_type))
        conn.execute(
            "INSERT INTO vault_fts (item_id, item_type, channel_id, author, title, body) VALUES (?, ?, ?, ?, ?, ?)",
            (item_id, item_type, channel_id, author, title, body),
        )

    def log_audit(
        self,
        event_type: str,
        *,
        surface: str = "",
        account_id: str = "",
        channel_id: str = "",
        target_id: str = "",
        summary: str = "",
        payload: dict[str, Any] | None = None,
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO audit_log (event_type, surface, account_id, channel_id, target_id, summary, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_type,
                    surface,
                    account_id,
                    channel_id,
                    target_id,
                    summary,
                    json.dumps(payload or {}, default=str),
                    _utc_now(),
                ),
            )

    # ── Multi-User Accounts ─────────────────────────────────────────────────

    def upsert_account(
        self,
        account_id: str,
        *,
        auth_mode: str = "twin_bridge",
        email: str = "",
        display_name: str = "",
        browser: str = "",
        profile_directory: str = "",
        is_default: bool | None = None,
        status: str = "connected",
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = _utc_now()
        with self._lock, self._connect() as conn:
            existing = conn.execute("SELECT * FROM accounts WHERE account_id = ?", (account_id,)).fetchone()
            merged_meta: dict[str, Any] = {}
            if existing:
                try:
                    merged_meta = json.loads(existing["meta_json"] or "{}")
                except Exception:
                    merged_meta = {}
            if meta:
                merged_meta.update(meta)
            if is_default is True:
                conn.execute("UPDATE accounts SET is_default = 0")
            default_flag = (
                1
                if is_default is True
                else (0 if is_default is False else (int(existing["is_default"]) if existing else 0))
            )
            # First account becomes default automatically if none is default
            if not existing and default_flag == 0:
                cnt = conn.execute("SELECT COUNT(*) FROM accounts WHERE is_default = 1").fetchone()[0]
                if cnt == 0:
                    default_flag = 1
            conn.execute(
                """
                INSERT INTO accounts (
                    account_id, auth_mode, email, display_name, browser, profile_directory,
                    is_default, status, meta_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(account_id) DO UPDATE SET
                    auth_mode = excluded.auth_mode,
                    email = COALESCE(NULLIF(excluded.email, ''), accounts.email),
                    display_name = COALESCE(NULLIF(excluded.display_name, ''), accounts.display_name),
                    browser = COALESCE(NULLIF(excluded.browser, ''), accounts.browser),
                    profile_directory = COALESCE(NULLIF(excluded.profile_directory, ''), accounts.profile_directory),
                    is_default = excluded.is_default,
                    status = excluded.status,
                    meta_json = excluded.meta_json,
                    updated_at = excluded.updated_at
                """,
                (
                    account_id,
                    auth_mode,
                    email,
                    display_name,
                    browser,
                    profile_directory,
                    default_flag,
                    status,
                    json.dumps(merged_meta, default=str),
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM accounts WHERE account_id = ?", (account_id,)).fetchone()
        return self._row_to_account(row)

    def _row_to_account(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "account_id": row["account_id"],
            "auth_mode": row["auth_mode"],
            "email": row["email"],
            "display_name": row["display_name"],
            "browser": row["browser"],
            "profile_directory": row["profile_directory"],
            "is_default": bool(row["is_default"]),
            "status": row["status"],
            "meta": json.loads(row["meta_json"] or "{}"),
            "updated_at": row["updated_at"],
        }

    def list_accounts(self) -> list[dict[str, Any]]:
        pol = load_policy(self.config_dir)
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM accounts ORDER BY is_default DESC, updated_at DESC").fetchall()
            channels_by_acc: dict[str, int] = {}
            for cr in conn.execute("SELECT account_id, COUNT(*) AS c FROM channels GROUP BY account_id").fetchall():
                channels_by_acc[str(cr["account_id"] or "")] = int(cr["c"])
        out: list[dict[str, Any]] = []
        for r in rows:
            if pol.is_ignored(account_id=r["account_id"]):
                continue
            item = self._row_to_account(r)
            item["channel_count"] = channels_by_acc.get(item["account_id"], 0)
            out.append(item)
        return out

    def get_account(self, account_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE account_id = ?", (account_id,)).fetchone()
        return self._row_to_account(row) if row else None

    def set_default_account(self, account_id: str) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE account_id = ?", (account_id,)).fetchone()
            if not row:
                raise ValueError(f"Account {account_id!r} not found.")
            conn.execute("UPDATE accounts SET is_default = 0")
            conn.execute("UPDATE accounts SET is_default = 1, updated_at = ? WHERE account_id = ?", (_utc_now(), account_id))
            updated = conn.execute("SELECT * FROM accounts WHERE account_id = ?", (account_id,)).fetchone()
        return self._row_to_account(updated)

    # ── Multi-Channel & Brand Accounts ──────────────────────────────────────

    def upsert_channel(
        self,
        channel_id: str,
        *,
        account_id: str = "",
        title: str = "",
        handle: str = "",
        channel_type: str = "personal",
        custom_url: str = "",
        studio_url: str = "",
        description: str = "",
        country: str = "",
        uploads_playlist_id: str = "",
        subscriber_count: int = 0,
        video_count: int = 0,
        view_count: int = 0,
        is_default_for_account: bool | None = None,
        is_global_default: bool | None = None,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = _utc_now()
        cid = str(channel_id).strip()
        if not cid:
            raise ValueError("channel_id is required")
        clean_handle = handle.strip()
        if clean_handle and not clean_handle.startswith("@"):
            clean_handle = f"@{clean_handle}"
        resolved_studio = studio_url.strip() or f"https://studio.youtube.com/channel/{cid}"
        with self._lock, self._connect() as conn:
            existing = conn.execute("SELECT * FROM channels WHERE channel_id = ?", (cid,)).fetchone()
            merged_meta: dict[str, Any] = {}
            if existing:
                try:
                    merged_meta = json.loads(existing["meta_json"] or "{}")
                except Exception:
                    merged_meta = {}
            if meta:
                merged_meta.update(meta)

            acc = account_id or (existing["account_id"] if existing else "")
            if is_default_for_account is True and acc:
                conn.execute("UPDATE channels SET is_default_for_account = 0 WHERE account_id = ?", (acc,))
            if is_global_default is True:
                conn.execute("UPDATE channels SET is_global_default = 0")

            def_acc = (
                1
                if is_default_for_account is True
                else (0 if is_default_for_account is False else (int(existing["is_default_for_account"]) if existing else 0))
            )
            def_glb = (
                1
                if is_global_default is True
                else (0 if is_global_default is False else (int(existing["is_global_default"]) if existing else 0))
            )
            if not existing:
                if acc and def_acc == 0:
                    c_acc = conn.execute(
                        "SELECT COUNT(*) FROM channels WHERE account_id = ? AND is_default_for_account = 1",
                        (acc,),
                    ).fetchone()[0]
                    if c_acc == 0:
                        def_acc = 1
                if def_glb == 0:
                    c_glb = conn.execute("SELECT COUNT(*) FROM channels WHERE is_global_default = 1").fetchone()[0]
                    if c_glb == 0:
                        def_glb = 1

            final_title = title.strip() or (existing["title"] if existing else cid)
            conn.execute(
                """
                INSERT INTO channels (
                    channel_id, account_id, title, handle, channel_type, custom_url, studio_url,
                    description, country, uploads_playlist_id, subscriber_count, video_count, view_count,
                    is_default_for_account, is_global_default, meta_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(channel_id) DO UPDATE SET
                    account_id = COALESCE(NULLIF(excluded.account_id, ''), channels.account_id),
                    title = excluded.title,
                    handle = COALESCE(NULLIF(excluded.handle, ''), channels.handle),
                    channel_type = COALESCE(NULLIF(excluded.channel_type, ''), channels.channel_type),
                    custom_url = COALESCE(NULLIF(excluded.custom_url, ''), channels.custom_url),
                    studio_url = COALESCE(NULLIF(excluded.studio_url, ''), channels.studio_url),
                    description = COALESCE(NULLIF(excluded.description, ''), channels.description),
                    country = COALESCE(NULLIF(excluded.country, ''), channels.country),
                    uploads_playlist_id = COALESCE(NULLIF(excluded.uploads_playlist_id, ''), channels.uploads_playlist_id),
                    subscriber_count = CASE WHEN excluded.subscriber_count > 0 THEN excluded.subscriber_count ELSE channels.subscriber_count END,
                    video_count = CASE WHEN excluded.video_count > 0 THEN excluded.video_count ELSE channels.video_count END,
                    view_count = CASE WHEN excluded.view_count > 0 THEN excluded.view_count ELSE channels.view_count END,
                    is_default_for_account = excluded.is_default_for_account,
                    is_global_default = excluded.is_global_default,
                    meta_json = excluded.meta_json,
                    updated_at = excluded.updated_at
                """,
                (
                    cid,
                    acc,
                    final_title,
                    clean_handle,
                    channel_type or "personal",
                    custom_url,
                    resolved_studio,
                    description,
                    country,
                    uploads_playlist_id,
                    int(subscriber_count or 0),
                    int(video_count or 0),
                    int(view_count or 0),
                    def_acc,
                    def_glb,
                    json.dumps(merged_meta, default=str),
                    now,
                ),
            )
            self._upsert_fts(
                conn,
                item_id=cid,
                item_type="channel",
                channel_id=cid,
                author=clean_handle or final_title,
                title=final_title,
                body=description,
            )
            row = conn.execute("SELECT * FROM channels WHERE channel_id = ?", (cid,)).fetchone()
        return self._row_to_channel(row)

    def _row_to_channel(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "channel_id": row["channel_id"],
            "account_id": row["account_id"],
            "title": row["title"],
            "handle": row["handle"],
            "channel_type": row["channel_type"],
            "custom_url": row["custom_url"],
            "studio_url": row["studio_url"],
            "description": row["description"],
            "country": row["country"],
            "uploads_playlist_id": row["uploads_playlist_id"],
            "subscriber_count": int(row["subscriber_count"] or 0),
            "video_count": int(row["video_count"] or 0),
            "view_count": int(row["view_count"] or 0),
            "is_default_for_account": bool(row["is_default_for_account"]),
            "is_global_default": bool(row["is_global_default"]),
            "meta": json.loads(row["meta_json"] or "{}"),
            "updated_at": row["updated_at"],
        }

    def list_channels(self, *, account_id: str | None = None) -> list[dict[str, Any]]:
        pol = load_policy(self.config_dir)
        with self._lock, self._connect() as conn:
            if account_id:
                rows = conn.execute(
                    "SELECT * FROM channels WHERE account_id = ? ORDER BY is_default_for_account DESC, is_global_default DESC, title ASC",
                    (account_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM channels ORDER BY is_global_default DESC, is_default_for_account DESC, title ASC"
                ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            if pol.is_ignored(account_id=r["account_id"], channel_id=r["channel_id"]):
                continue
            out.append(self._row_to_channel(r))
        return out

    def get_channel(self, channel_ref: str) -> dict[str, Any] | None:
        ref = str(channel_ref or "").strip()
        if not ref:
            return None
        low = ref.lower()
        handle_ref = ref if ref.startswith("@") else f"@{ref}"
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM channels
                WHERE channel_id = ?
                   OR lower(handle) = lower(?)
                   OR lower(handle) = lower(?)
                   OR lower(title) = ?
                LIMIT 1
                """,
                (ref, ref, handle_ref, low),
            ).fetchone()
        return self._row_to_channel(row) if row else None

    def set_default_channel(self, channel_id: str, *, global_default: bool = True) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM channels WHERE channel_id = ?", (channel_id,)).fetchone()
            if not row:
                raise ValueError(f"Channel {channel_id!r} not found.")
            acc = row["account_id"]
            if acc:
                conn.execute("UPDATE channels SET is_default_for_account = 0 WHERE account_id = ?", (acc,))
                conn.execute("UPDATE channels SET is_default_for_account = 1 WHERE channel_id = ?", (channel_id,))
            if global_default:
                conn.execute("UPDATE channels SET is_global_default = 0")
                conn.execute("UPDATE channels SET is_global_default = 1 WHERE channel_id = ?", (channel_id,))
            conn.execute("UPDATE channels SET updated_at = ? WHERE channel_id = ?", (_utc_now(), channel_id))
            updated = conn.execute("SELECT * FROM channels WHERE channel_id = ?", (channel_id,)).fetchone()
        return self._row_to_channel(updated)

    def resolve_channel(
        self,
        *,
        channel_id: str | None = None,
        account_id: str | None = None,
        for_write: bool = False,
    ) -> dict[str, Any] | None:
        """Resolve an exact YouTube channel given optional channel_id/handle and/or account_id."""
        pol = load_policy(self.config_dir)
        if channel_id:
            ch = self.get_channel(channel_id)
            if ch:
                pol.assert_allowed(account_id=ch.get("account_id", ""), channel_id=ch["channel_id"])
                return ch
            return None
        if for_write and pol.require_explicit_channel_for_writes:
            raise ValueError(
                "Policy requires an explicit `channel_id` (or `@handle`) for write operations when multiple channels exist."
            )
        channels = self.list_channels(account_id=account_id)
        if not channels:
            return None
        if account_id:
            for ch in channels:
                if ch.get("is_default_for_account"):
                    return ch
            return channels[0]
        for ch in channels:
            if ch.get("is_global_default"):
                return ch
        return channels[0]

    # ── Videos ──────────────────────────────────────────────────────────────

    def upsert_video(
        self,
        *,
        video_id: str,
        title: str,
        channel_id: str = "",
        account_id: str = "",
        description: str = "",
        privacy_status: str = "public",
        publish_at: str = "",
        published_at: str = "",
        duration_iso: str = "",
        duration_seconds: int = 0,
        is_short: bool = False,
        made_for_kids: bool = False,
        category_id: str = "28",
        tags: list[str] | None = None,
        chapters: list[dict[str, Any]] | None = None,
        thumbnail_url: str = "",
        video_url: str = "",
        studio_url: str = "",
        view_count: int = 0,
        like_count: int = 0,
        comment_count: int = 0,
        oembed_verified: bool | None = None,
        oembed_checked_at: str = "",
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        vid = str(video_id).strip()
        if not vid:
            raise ValueError("video_id is required")
        now = _utc_now()
        v_url = video_url.strip() or f"https://www.youtube.com/watch?v={vid}"
        s_url = studio_url.strip() or f"https://studio.youtube.com/video/{vid}/edit"
        sha = _sha256_text(f"{vid}|{title}|{description}")

        with self._lock, self._connect() as conn:
            existing = conn.execute("SELECT * FROM videos WHERE video_id = ?", (vid,)).fetchone()
            orig_desc = existing["original_description"] if existing else description
            edit_hist: list[dict[str, Any]] = []
            if existing:
                try:
                    edit_hist = json.loads(existing["edit_history_json"] or "[]")
                except Exception:
                    edit_hist = []
                if description and existing["description"] and description != existing["description"]:
                    edit_hist.append({"at": now, "previous_description": existing["description"]})
            merged_meta: dict[str, Any] = {}
            if existing:
                try:
                    merged_meta = json.loads(existing["meta_json"] or "{}")
                except Exception:
                    merged_meta = {}
            if meta:
                merged_meta.update(meta)

            oe_flag = (
                1
                if oembed_verified is True
                else (0 if oembed_verified is False else (int(existing["oembed_verified"]) if existing else 0))
            )
            oe_at = oembed_checked_at or (existing["oembed_checked_at"] if existing else "")

            conn.execute(
                """
                INSERT INTO videos (
                    video_id, channel_id, account_id, title, description, original_description,
                    edit_history_json, privacy_status, publish_at, published_at, duration_iso,
                    duration_seconds, is_short, made_for_kids, category_id, tags_json, chapters_json,
                    thumbnail_url, video_url, studio_url, view_count, like_count, comment_count,
                    oembed_verified, oembed_checked_at, sha256, meta_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(video_id) DO UPDATE SET
                    channel_id = COALESCE(NULLIF(excluded.channel_id, ''), videos.channel_id),
                    account_id = COALESCE(NULLIF(excluded.account_id, ''), videos.account_id),
                    title = excluded.title,
                    description = COALESCE(NULLIF(excluded.description, ''), videos.description),
                    edit_history_json = excluded.edit_history_json,
                    privacy_status = COALESCE(NULLIF(excluded.privacy_status, ''), videos.privacy_status),
                    publish_at = COALESCE(NULLIF(excluded.publish_at, ''), videos.publish_at),
                    published_at = COALESCE(NULLIF(excluded.published_at, ''), videos.published_at),
                    duration_iso = COALESCE(NULLIF(excluded.duration_iso, ''), videos.duration_iso),
                    duration_seconds = CASE WHEN excluded.duration_seconds > 0 THEN excluded.duration_seconds ELSE videos.duration_seconds END,
                    is_short = excluded.is_short,
                    made_for_kids = excluded.made_for_kids,
                    category_id = COALESCE(NULLIF(excluded.category_id, ''), videos.category_id),
                    tags_json = CASE WHEN excluded.tags_json != '[]' THEN excluded.tags_json ELSE videos.tags_json END,
                    chapters_json = CASE WHEN excluded.chapters_json != '[]' THEN excluded.chapters_json ELSE videos.chapters_json END,
                    thumbnail_url = COALESCE(NULLIF(excluded.thumbnail_url, ''), videos.thumbnail_url),
                    video_url = excluded.video_url,
                    studio_url = excluded.studio_url,
                    view_count = CASE WHEN excluded.view_count > 0 THEN excluded.view_count ELSE videos.view_count END,
                    like_count = CASE WHEN excluded.like_count > 0 THEN excluded.like_count ELSE videos.like_count END,
                    comment_count = CASE WHEN excluded.comment_count > 0 THEN excluded.comment_count ELSE videos.comment_count END,
                    oembed_verified = excluded.oembed_verified,
                    oembed_checked_at = excluded.oembed_checked_at,
                    sha256 = excluded.sha256,
                    meta_json = excluded.meta_json,
                    updated_at = excluded.updated_at
                """,
                (
                    vid,
                    channel_id,
                    account_id,
                    title,
                    description,
                    orig_desc,
                    json.dumps(edit_hist, default=str),
                    privacy_status,
                    publish_at,
                    published_at,
                    duration_iso,
                    int(duration_seconds or 0),
                    1 if is_short else 0,
                    1 if made_for_kids else 0,
                    category_id,
                    json.dumps(tags or [], default=str),
                    json.dumps(chapters or [], default=str),
                    thumbnail_url,
                    v_url,
                    s_url,
                    int(view_count or 0),
                    int(like_count or 0),
                    int(comment_count or 0),
                    oe_flag,
                    oe_at,
                    sha,
                    json.dumps(merged_meta, default=str),
                    now,
                ),
            )
            self._upsert_fts(
                conn,
                item_id=vid,
                item_type="video",
                channel_id=channel_id,
                author=channel_id,
                title=title,
                body=description + " " + " ".join(tags or []),
            )
            row = conn.execute("SELECT * FROM videos WHERE video_id = ?", (vid,)).fetchone()
        return self._row_to_video(row)

    def _row_to_video(self, row: sqlite3.Row, *, redact: bool = False) -> dict[str, Any]:
        pol = load_policy(self.config_dir) if redact else None
        desc = pol.redact_text(row["description"]) if pol else row["description"]
        title = pol.redact_text(row["title"]) if pol else row["title"]
        return {
            "video_id": row["video_id"],
            "channel_id": row["channel_id"],
            "account_id": row["account_id"],
            "title": title,
            "description": desc,
            "privacy_status": row["privacy_status"],
            "publish_at": row["publish_at"],
            "published_at": row["published_at"],
            "duration_iso": row["duration_iso"],
            "duration_seconds": int(row["duration_seconds"] or 0),
            "is_short": bool(row["is_short"]),
            "made_for_kids": bool(row["made_for_kids"]),
            "category_id": row["category_id"],
            "tags": json.loads(row["tags_json"] or "[]"),
            "chapters": json.loads(row["chapters_json"] or "[]"),
            "thumbnail_url": row["thumbnail_url"],
            "video_url": row["video_url"],
            "studio_url": row["studio_url"],
            "view_count": int(row["view_count"] or 0),
            "like_count": int(row["like_count"] or 0),
            "comment_count": int(row["comment_count"] or 0),
            "oembed_verified": bool(row["oembed_verified"]),
            "oembed_checked_at": row["oembed_checked_at"],
            "sha256": row["sha256"],
            "meta": json.loads(row["meta_json"] or "{}"),
            "updated_at": row["updated_at"],
        }

    def list_videos(
        self,
        *,
        channel_id: str | None = None,
        account_id: str | None = None,
        privacy_status: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        pol = load_policy(self.config_dir)
        clauses: list[str] = []
        params: list[Any] = []
        if channel_id:
            clauses.append("channel_id = ?")
            params.append(channel_id)
        if account_id:
            clauses.append("account_id = ?")
            params.append(account_id)
        if privacy_status:
            clauses.append("privacy_status = ?")
            params.append(privacy_status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(500, int(limit))))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM videos {where} ORDER BY COALESCE(NULLIF(published_at, ''), updated_at) DESC LIMIT ?",
                params,
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            if pol.is_ignored(
                account_id=r["account_id"],
                channel_id=r["channel_id"],
                video_id=r["video_id"],
                text=f"{r['title']} {r['description']}",
            ):
                continue
            out.append(self._row_to_video(r, redact=True))
        return out

    def get_video(self, video_id: str) -> dict[str, Any] | None:
        pol = load_policy(self.config_dir)
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM videos WHERE video_id = ?", (video_id,)).fetchone()
        if not row:
            return None
        pol.assert_allowed(
            account_id=row["account_id"],
            channel_id=row["channel_id"],
            video_id=row["video_id"],
            text=f"{row['title']} {row['description']}",
        )
        return self._row_to_video(row, redact=True)

    # ── Comments (Non-Destructive Chain-of-Custody) ─────────────────────────

    def upsert_comment(
        self,
        *,
        comment_id: str,
        video_id: str,
        body: str,
        channel_id: str = "",
        account_id: str = "",
        parent_comment_id: str = "",
        author_name: str = "",
        author_handle: str = "",
        author_channel_id: str = "",
        published_at: str = "",
        like_count: int = 0,
        reply_count: int = 0,
        moderation_status: str = "published",
        is_channel_owner: bool = False,
        is_hearted: bool = False,
        is_pinned: bool = False,
        replied_by_owner: bool = False,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        cid = str(comment_id).strip()
        if not cid:
            raise ValueError("comment_id is required")
        now = _utc_now()
        sha = _sha256_text(f"{cid}|{video_id}|{author_name}|{body}")
        with self._lock, self._connect() as conn:
            existing = conn.execute("SELECT * FROM comments WHERE comment_id = ?", (cid,)).fetchone()
            orig_text = existing["original_text"] if existing else body
            edit_hist: list[dict[str, Any]] = []
            if existing:
                try:
                    edit_hist = json.loads(existing["edit_history_json"] or "[]")
                except Exception:
                    edit_hist = []
                if body and existing["body"] and body != existing["body"]:
                    edit_hist.append({"at": now, "previous_text": existing["body"]})
            merged_meta: dict[str, Any] = {}
            if existing:
                try:
                    merged_meta = json.loads(existing["meta_json"] or "{}")
                except Exception:
                    merged_meta = {}
            if meta:
                merged_meta.update(meta)

            conn.execute(
                """
                INSERT INTO comments (
                    comment_id, video_id, channel_id, account_id, parent_comment_id,
                    author_name, author_handle, author_channel_id, body, original_text,
                    edit_history_json, published_at, like_count, reply_count, moderation_status,
                    is_channel_owner, is_hearted, is_pinned, replied_by_owner, sha256, meta_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(comment_id) DO UPDATE SET
                    channel_id = COALESCE(NULLIF(excluded.channel_id, ''), comments.channel_id),
                    account_id = COALESCE(NULLIF(excluded.account_id, ''), comments.account_id),
                    author_name = COALESCE(NULLIF(excluded.author_name, ''), comments.author_name),
                    author_handle = COALESCE(NULLIF(excluded.author_handle, ''), comments.author_handle),
                    body = excluded.body,
                    edit_history_json = excluded.edit_history_json,
                    published_at = COALESCE(NULLIF(excluded.published_at, ''), comments.published_at),
                    like_count = excluded.like_count,
                    reply_count = excluded.reply_count,
                    moderation_status = excluded.moderation_status,
                    is_hearted = CASE WHEN excluded.is_hearted = 1 THEN 1 ELSE comments.is_hearted END,
                    is_pinned = CASE WHEN excluded.is_pinned = 1 THEN 1 ELSE comments.is_pinned END,
                    replied_by_owner = CASE WHEN excluded.replied_by_owner = 1 THEN 1 ELSE comments.replied_by_owner END,
                    sha256 = excluded.sha256,
                    meta_json = excluded.meta_json,
                    updated_at = excluded.updated_at
                """,
                (
                    cid,
                    video_id,
                    channel_id,
                    account_id,
                    parent_comment_id,
                    author_name,
                    author_handle,
                    author_channel_id,
                    body,
                    orig_text,
                    json.dumps(edit_hist, default=str),
                    published_at,
                    int(like_count or 0),
                    int(reply_count or 0),
                    moderation_status,
                    1 if is_channel_owner else 0,
                    1 if is_hearted else 0,
                    1 if is_pinned else 0,
                    1 if replied_by_owner else 0,
                    sha,
                    json.dumps(merged_meta, default=str),
                    now,
                ),
            )
            self._upsert_fts(
                conn,
                item_id=cid,
                item_type="comment",
                channel_id=channel_id,
                author=author_handle or author_name,
                title=f"Comment on {video_id}",
                body=body,
            )
            row = conn.execute("SELECT * FROM comments WHERE comment_id = ?", (cid,)).fetchone()
        return self._row_to_comment(row)

    def _row_to_comment(self, row: sqlite3.Row, *, redact: bool = False) -> dict[str, Any]:
        pol = load_policy(self.config_dir) if redact else None
        body = pol.redact_text(row["body"]) if pol else row["body"]
        orig = pol.redact_text(row["original_text"]) if pol else row["original_text"]
        return {
            "comment_id": row["comment_id"],
            "video_id": row["video_id"],
            "channel_id": row["channel_id"],
            "account_id": row["account_id"],
            "parent_comment_id": row["parent_comment_id"],
            "author_name": row["author_name"],
            "author_handle": row["author_handle"],
            "author_channel_id": row["author_channel_id"],
            "body": body,
            "original_text": orig,
            "edit_history": json.loads(row["edit_history_json"] or "[]"),
            "published_at": row["published_at"],
            "like_count": int(row["like_count"] or 0),
            "reply_count": int(row["reply_count"] or 0),
            "moderation_status": row["moderation_status"],
            "is_channel_owner": bool(row["is_channel_owner"]),
            "is_hearted": bool(row["is_hearted"]),
            "is_pinned": bool(row["is_pinned"]),
            "replied_by_owner": bool(row["replied_by_owner"]),
            "sha256": row["sha256"],
            "deleted_remotely_at": row["deleted_remotely_at"],
            "meta": json.loads(row["meta_json"] or "{}"),
            "updated_at": row["updated_at"],
        }

    def list_comments(
        self,
        *,
        channel_id: str | None = None,
        video_id: str | None = None,
        author: str | None = None,
        moderation_status: str | None = None,
        unanswered_only: bool = False,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        pol = load_policy(self.config_dir)
        clauses: list[str] = []
        params: list[Any] = []
        if channel_id:
            clauses.append("channel_id = ?")
            params.append(channel_id)
        if video_id:
            clauses.append("video_id = ?")
            params.append(video_id)
        if author:
            clauses.append("(lower(author_name) LIKE ? OR lower(author_handle) LIKE ?)")
            like_q = f"%{author.strip().lower()}%"
            params.extend([like_q, like_q])
        if moderation_status:
            clauses.append("moderation_status = ?")
            params.append(moderation_status)
        if unanswered_only:
            clauses.append("parent_comment_id = '' AND is_channel_owner = 0 AND replied_by_owner = 0")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(500, int(limit))))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM comments {where} ORDER BY COALESCE(NULLIF(published_at, ''), updated_at) DESC LIMIT ?",
                params,
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            if pol.is_ignored(
                account_id=r["account_id"],
                channel_id=r["channel_id"],
                video_id=r["video_id"],
                author=r["author_handle"] or r["author_name"],
                text=r["body"],
            ):
                continue
            out.append(self._row_to_comment(r, redact=True))
        return out

    # ── Playlists & Captions & Subscriptions ────────────────────────────────

    def upsert_playlist(
        self,
        *,
        playlist_id: str,
        title: str,
        channel_id: str = "",
        account_id: str = "",
        description: str = "",
        privacy_status: str = "public",
        item_count: int = 0,
        playlist_url: str = "",
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        pid = str(playlist_id).strip()
        now = _utc_now()
        p_url = playlist_url.strip() or f"https://www.youtube.com/playlist?list={pid}"
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO playlists (
                    playlist_id, channel_id, account_id, title, description,
                    privacy_status, item_count, playlist_url, meta_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(playlist_id) DO UPDATE SET
                    channel_id = COALESCE(NULLIF(excluded.channel_id, ''), playlists.channel_id),
                    account_id = COALESCE(NULLIF(excluded.account_id, ''), playlists.account_id),
                    title = excluded.title,
                    description = COALESCE(NULLIF(excluded.description, ''), playlists.description),
                    privacy_status = excluded.privacy_status,
                    item_count = CASE WHEN excluded.item_count > 0 THEN excluded.item_count ELSE playlists.item_count END,
                    playlist_url = excluded.playlist_url,
                    meta_json = excluded.meta_json,
                    updated_at = excluded.updated_at
                """,
                (
                    pid,
                    channel_id,
                    account_id,
                    title,
                    description,
                    privacy_status,
                    int(item_count or 0),
                    p_url,
                    json.dumps(meta or {}, default=str),
                    now,
                ),
            )
            self._upsert_fts(
                conn,
                item_id=pid,
                item_type="playlist",
                channel_id=channel_id,
                author=channel_id,
                title=title,
                body=description,
            )
            row = conn.execute("SELECT * FROM playlists WHERE playlist_id = ?", (pid,)).fetchone()
        return {
            "playlist_id": row["playlist_id"],
            "channel_id": row["channel_id"],
            "account_id": row["account_id"],
            "title": row["title"],
            "description": row["description"],
            "privacy_status": row["privacy_status"],
            "item_count": int(row["item_count"] or 0),
            "playlist_url": row["playlist_url"],
            "meta": json.loads(row["meta_json"] or "{}"),
            "updated_at": row["updated_at"],
        }

    def list_playlists(self, *, channel_id: str | None = None, account_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        pol = load_policy(self.config_dir)
        clauses: list[str] = []
        params: list[Any] = []
        if channel_id:
            clauses.append("channel_id = ?")
            params.append(channel_id)
        if account_id:
            clauses.append("account_id = ?")
            params.append(account_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(500, int(limit))))
        with self._lock, self._connect() as conn:
            rows = conn.execute(f"SELECT * FROM playlists {where} ORDER BY title ASC LIMIT ?", params).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            if pol.is_ignored(account_id=r["account_id"], channel_id=r["channel_id"]):
                continue
            out.append(
                {
                    "playlist_id": r["playlist_id"],
                    "channel_id": r["channel_id"],
                    "account_id": r["account_id"],
                    "title": r["title"],
                    "description": r["description"],
                    "privacy_status": r["privacy_status"],
                    "item_count": int(r["item_count"] or 0),
                    "playlist_url": r["playlist_url"],
                    "meta": json.loads(r["meta_json"] or "{}"),
                    "updated_at": r["updated_at"],
                }
            )
        return out

    def upsert_playlist_item(
        self,
        *,
        playlist_id: str,
        video_id: str,
        playlist_item_id: str = "",
        position: int = 0,
        title: str = "",
        added_at: str = "",
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        item_id = playlist_item_id.strip() or f"{playlist_id}:{video_id}"
        now = _utc_now()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO playlist_items (playlist_item_id, playlist_id, video_id, position, title, added_at, meta_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(playlist_item_id) DO UPDATE SET
                    position = excluded.position,
                    title = COALESCE(NULLIF(excluded.title, ''), playlist_items.title),
                    added_at = COALESCE(NULLIF(excluded.added_at, ''), playlist_items.added_at),
                    meta_json = excluded.meta_json,
                    updated_at = excluded.updated_at
                """,
                (item_id, playlist_id, video_id, int(position or 0), title, added_at or now, json.dumps(meta or {}), now),
            )
        return {"playlist_item_id": item_id, "playlist_id": playlist_id, "video_id": video_id, "position": position, "title": title}

    def upsert_caption(
        self,
        *,
        caption_id: str,
        video_id: str,
        channel_id: str = "",
        language: str = "en",
        name: str = "",
        track_kind: str = "standard",
        is_draft: bool = False,
        fmt: str = "srt",
        content: str = "",
        transcript_text: str = "",
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        from .subtitles import cues_to_plain_text, parse_subtitles

        now = _utc_now()
        clean_content = str(content or "")
        clean_transcript = str(transcript_text or "").strip()
        if clean_content and not clean_transcript:
            cues = parse_subtitles(clean_content, fmt=fmt or "auto")
            clean_transcript = cues_to_plain_text(cues)
        sha = _sha256_text(f"{caption_id}|{video_id}|{language}|{clean_content or clean_transcript}")
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO captions (
                    caption_id, video_id, channel_id, language, name, track_kind,
                    is_draft, format, content, transcript_text, sha256, meta_json, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(caption_id) DO UPDATE SET
                    channel_id = COALESCE(NULLIF(excluded.channel_id, ''), captions.channel_id),
                    language = excluded.language,
                    name = excluded.name,
                    track_kind = excluded.track_kind,
                    is_draft = excluded.is_draft,
                    format = COALESCE(NULLIF(excluded.format, ''), captions.format),
                    content = COALESCE(NULLIF(excluded.content, ''), captions.content),
                    transcript_text = COALESCE(NULLIF(excluded.transcript_text, ''), captions.transcript_text),
                    sha256 = excluded.sha256,
                    meta_json = excluded.meta_json,
                    updated_at = excluded.updated_at
                """,
                (
                    caption_id,
                    video_id,
                    channel_id,
                    language,
                    name,
                    track_kind,
                    1 if is_draft else 0,
                    fmt or "srt",
                    clean_content,
                    clean_transcript,
                    sha,
                    json.dumps(meta or {}),
                    now,
                ),
            )
            if clean_transcript:
                self._upsert_fts(
                    conn,
                    item_id=caption_id,
                    item_type="caption",
                    channel_id=channel_id,
                    author=language,
                    title=f"Transcript ({language}) for {video_id}",
                    body=clean_transcript,
                )
            row = conn.execute("SELECT * FROM captions WHERE caption_id = ?", (caption_id,)).fetchone()
        return {
            "caption_id": row["caption_id"],
            "video_id": row["video_id"],
            "channel_id": row["channel_id"],
            "language": row["language"],
            "name": row["name"],
            "track_kind": row["track_kind"],
            "is_draft": bool(row["is_draft"]),
            "format": row["format"],
            "has_content": bool(row["content"]),
            "transcript_text": row["transcript_text"],
            "sha256": row["sha256"],
            "meta": json.loads(row["meta_json"] or "{}"),
            "updated_at": row["updated_at"],
        }

    def list_captions(
        self,
        *,
        video_id: str | None = None,
        language: str | None = None,
        channel_id: str | None = None,
        include_content: bool = False,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        pol = load_policy(self.config_dir)
        clauses: list[str] = []
        params: list[Any] = []
        if video_id:
            clauses.append("video_id = ?")
            params.append(video_id)
        if language:
            clauses.append("lower(language) = ?")
            params.append(language.strip().lower())
        if channel_id:
            clauses.append("channel_id = ?")
            params.append(channel_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(500, int(limit))))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM captions {where} ORDER BY language ASC, updated_at DESC LIMIT ?",
                params,
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            if pol.is_ignored(channel_id=r["channel_id"], video_id=r["video_id"], text=r["transcript_text"]):
                continue
            item: dict[str, Any] = {
                "caption_id": r["caption_id"],
                "video_id": r["video_id"],
                "channel_id": r["channel_id"],
                "language": r["language"],
                "name": r["name"],
                "track_kind": r["track_kind"],
                "is_draft": bool(r["is_draft"]),
                "format": r["format"],
                "has_content": bool(r["content"]),
                "transcript_text": pol.redact_text(r["transcript_text"]),
                "sha256": r["sha256"],
                "meta": json.loads(r["meta_json"] or "{}"),
                "updated_at": r["updated_at"],
            }
            if include_content:
                item["content"] = pol.redact_text(r["content"])
            out.append(item)
        return out

    def upsert_localizations(
        self,
        *,
        resource_type: str,
        resource_id: str,
        localizations: dict[str, dict[str, Any]],
        default_language: str = "",
        default_audio_language: str = "",
        channel_id: str = "",
        account_id: str = "",
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        from .media import parse_chapters

        rtype = str(resource_type or "video").strip().lower()
        if rtype not in ("video", "playlist"):
            raise ValueError(f"Unsupported resource_type {resource_type!r}; use 'video' or 'playlist'.")
        rid = str(resource_id or "").strip()
        if not rid:
            raise ValueError("resource_id is required")
        now = _utc_now()
        saved_locales: dict[str, dict[str, Any]] = {}
        with self._lock, self._connect() as conn:
            for lang, entry in (localizations or {}).items():
                if not isinstance(entry, dict):
                    continue
                lcode = str(lang or "").strip()
                if not lcode:
                    continue
                title = str(entry.get("title") or "").strip()
                desc = str(entry.get("description") or "").strip()
                chapters = entry.get("chapters") if isinstance(entry.get("chapters"), list) else parse_chapters(desc)
                sha = _sha256_text(f"{rtype}|{rid}|{lcode}|{title}|{desc}")
                conn.execute(
                    """
                    INSERT INTO localizations (
                        resource_type, resource_id, language, channel_id, account_id,
                        title, description, chapters_json, sha256, meta_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(resource_type, resource_id, language) DO UPDATE SET
                        channel_id = COALESCE(NULLIF(excluded.channel_id, ''), localizations.channel_id),
                        account_id = COALESCE(NULLIF(excluded.account_id, ''), localizations.account_id),
                        title = excluded.title,
                        description = excluded.description,
                        chapters_json = excluded.chapters_json,
                        sha256 = excluded.sha256,
                        meta_json = excluded.meta_json,
                        updated_at = excluded.updated_at
                    """,
                    (
                        rtype,
                        rid,
                        lcode,
                        channel_id,
                        account_id,
                        title,
                        desc,
                        json.dumps(chapters, default=str),
                        sha,
                        json.dumps(meta or {}, default=str),
                        now,
                    ),
                )
                self._upsert_fts(
                    conn,
                    item_id=f"{rtype}:{rid}:{lcode}",
                    item_type="localization",
                    channel_id=channel_id,
                    author=lcode,
                    title=title or f"{rtype} {rid} ({lcode})",
                    body=desc,
                )
                saved_locales[lcode] = {"title": title, "description": desc, "chapters": chapters, "sha256": sha}

            # Merge into parent video/playlist record if present
            all_rows = conn.execute(
                "SELECT language, title, description FROM localizations WHERE resource_type = ? AND resource_id = ?",
                (rtype, rid),
            ).fetchall()
            merged_map = {r["language"]: {"title": r["title"], "description": r["description"]} for r in all_rows}
            if rtype == "video":
                conn.execute(
                    """
                    UPDATE videos
                    SET localizations_json = ?,
                        default_language = COALESCE(NULLIF(?, ''), default_language),
                        default_audio_language = COALESCE(NULLIF(?, ''), default_audio_language),
                        updated_at = ?
                    WHERE video_id = ?
                    """,
                    (json.dumps(merged_map, ensure_ascii=False), default_language, default_audio_language, now, rid),
                )
            else:
                conn.execute(
                    """
                    UPDATE playlists
                    SET localizations_json = ?,
                        default_language = COALESCE(NULLIF(?, ''), default_language),
                        updated_at = ?
                    WHERE playlist_id = ?
                    """,
                    (json.dumps(merged_map, ensure_ascii=False), default_language, now, rid),
                )
        return {
            "resource_type": rtype,
            "resource_id": rid,
            "default_language": default_language,
            "default_audio_language": default_audio_language,
            "languages": list(saved_locales.keys()),
            "localizations": saved_locales,
            "updated_at": now,
        }

    def list_localizations(
        self,
        *,
        resource_type: str | None = None,
        resource_id: str | None = None,
        language: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        pol = load_policy(self.config_dir)
        clauses: list[str] = []
        params: list[Any] = []
        if resource_type:
            clauses.append("resource_type = ?")
            params.append(resource_type.strip().lower())
        if resource_id:
            clauses.append("resource_id = ?")
            params.append(resource_id.strip())
        if language:
            clauses.append("lower(language) = ?")
            params.append(language.strip().lower())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(500, int(limit))))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM localizations {where} ORDER BY resource_id ASC, language ASC LIMIT ?",
                params,
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            vid_arg = r["resource_id"] if r["resource_type"] == "video" else ""
            if pol.is_ignored(account_id=r["account_id"], channel_id=r["channel_id"], video_id=vid_arg, text=f"{r['title']} {r['description']}"):
                continue
            out.append(
                {
                    "resource_type": r["resource_type"],
                    "resource_id": r["resource_id"],
                    "language": r["language"],
                    "channel_id": r["channel_id"],
                    "account_id": r["account_id"],
                    "title": pol.redact_text(r["title"]),
                    "description": pol.redact_text(r["description"]),
                    "chapters": json.loads(r["chapters_json"] or "[]"),
                    "sha256": r["sha256"],
                    "meta": json.loads(r["meta_json"] or "{}"),
                    "updated_at": r["updated_at"],
                }
            )
        return out

    def upsert_subscription(
        self,
        *,
        subscription_id: str,
        target_title: str,
        account_id: str = "",
        channel_id: str = "",
        target_channel_id: str = "",
        target_url: str = "",
        subscribed_at: str = "",
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = _utc_now()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO subscriptions (
                    subscription_id, account_id, channel_id, target_channel_id,
                    target_title, target_url, subscribed_at, meta_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(subscription_id) DO UPDATE SET
                    target_title = excluded.target_title,
                    target_url = COALESCE(NULLIF(excluded.target_url, ''), subscriptions.target_url),
                    meta_json = excluded.meta_json,
                    updated_at = excluded.updated_at
                """,
                (
                    subscription_id,
                    account_id,
                    channel_id,
                    target_channel_id,
                    target_title,
                    target_url,
                    subscribed_at,
                    json.dumps(meta or {}),
                    now,
                ),
            )
        return {"subscription_id": subscription_id, "target_title": target_title, "target_channel_id": target_channel_id}

    # ── Analytics & Quota Ledger ────────────────────────────────────────────

    def save_analytics_snapshot(
        self,
        *,
        channel_id: str,
        account_id: str = "",
        video_id: str = "",
        period: str = "28d",
        start_date: str = "",
        end_date: str = "",
        views: int = 0,
        estimated_minutes_watched: float = 0.0,
        average_view_duration: float = 0.0,
        average_view_percentage: float = 0.0,
        subscribers_gained: int = 0,
        subscribers_lost: int = 0,
        likes: int = 0,
        comments: int = 0,
        shares: int = 0,
        impressions: int = 0,
        ctr_percent: float = 0.0,
        metrics: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        sid = f"an-{uuid.uuid4().hex[:12]}"
        now = _utc_now()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO analytics_snapshots (
                    snapshot_id, channel_id, account_id, video_id, period, start_date, end_date,
                    views, estimated_minutes_watched, average_view_duration, average_view_percentage,
                    subscribers_gained, subscribers_lost, likes, comments, shares, impressions,
                    ctr_percent, metrics_json, captured_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sid,
                    channel_id,
                    account_id,
                    video_id,
                    period,
                    start_date,
                    end_date,
                    int(views or 0),
                    float(estimated_minutes_watched or 0.0),
                    float(average_view_duration or 0.0),
                    float(average_view_percentage or 0.0),
                    int(subscribers_gained or 0),
                    int(subscribers_lost or 0),
                    int(likes or 0),
                    int(comments or 0),
                    int(shares or 0),
                    int(impressions or 0),
                    float(ctr_percent or 0.0),
                    json.dumps(metrics or {}, default=str),
                    now,
                ),
            )
        return {
            "snapshot_id": sid,
            "channel_id": channel_id,
            "video_id": video_id,
            "period": period,
            "views": views,
            "estimated_minutes_watched": estimated_minutes_watched,
            "subscribers_net": int(subscribers_gained or 0) - int(subscribers_lost or 0),
            "captured_at": now,
        }

    def list_analytics_snapshots(
        self,
        *,
        channel_id: str | None = None,
        video_id: str | None = None,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if channel_id:
            clauses.append("channel_id = ?")
            params.append(channel_id)
        if video_id:
            clauses.append("video_id = ?")
            params.append(video_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(200, int(limit))))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM analytics_snapshots {where} ORDER BY captured_at DESC LIMIT ?",
                params,
            ).fetchall()
        return [
            {
                "snapshot_id": r["snapshot_id"],
                "channel_id": r["channel_id"],
                "account_id": r["account_id"],
                "video_id": r["video_id"],
                "period": r["period"],
                "start_date": r["start_date"],
                "end_date": r["end_date"],
                "views": int(r["views"] or 0),
                "estimated_minutes_watched": float(r["estimated_minutes_watched"] or 0.0),
                "average_view_duration": float(r["average_view_duration"] or 0.0),
                "average_view_percentage": float(r["average_view_percentage"] or 0.0),
                "subscribers_gained": int(r["subscribers_gained"] or 0),
                "subscribers_lost": int(r["subscribers_lost"] or 0),
                "likes": int(r["likes"] or 0),
                "comments": int(r["comments"] or 0),
                "shares": int(r["shares"] or 0),
                "impressions": int(r["impressions"] or 0),
                "ctr_percent": float(r["ctr_percent"] or 0.0),
                "metrics": json.loads(r["metrics_json"] or "{}"),
                "captured_at": r["captured_at"],
            }
            for r in rows
        ]

    def record_quota_usage(
        self,
        *,
        account_id: str,
        endpoint: str,
        units: int,
        channel_id: str = "",
        quota_date: str = "",
    ) -> dict[str, Any]:
        qdate = quota_date or _pacific_today()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO api_quota_usage (account_id, quota_date, endpoint, units, channel_id, recorded_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (account_id, qdate, endpoint, int(units), channel_id, _utc_now()),
            )
        return self.get_quota_summary(account_id=account_id, quota_date=qdate)

    def get_quota_summary(self, *, account_id: str | None = None, quota_date: str = "") -> dict[str, Any]:
        qdate = quota_date or _pacific_today()
        pol = load_policy(self.config_dir)
        budget = min(DEFAULT_DAILY_QUOTA_LIMIT, pol.daily_quota_budget)
        with self._lock, self._connect() as conn:
            if account_id:
                rows = conn.execute(
                    "SELECT endpoint, SUM(units) AS u, COUNT(*) AS c FROM api_quota_usage WHERE account_id = ? AND quota_date = ? GROUP BY endpoint",
                    (account_id, qdate),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT endpoint, SUM(units) AS u, COUNT(*) AS c FROM api_quota_usage WHERE quota_date = ? GROUP BY endpoint",
                    (qdate,),
                ).fetchall()
        by_endpoint = {r["endpoint"]: {"units": int(r["u"]), "calls": int(r["c"])} for r in rows}
        used = sum(v["units"] for v in by_endpoint.values())
        return {
            "quota_date_pacific": qdate,
            "account_id": account_id or "all",
            "units_used": used,
            "daily_limit": DEFAULT_DAILY_QUOTA_LIMIT,
            "policy_budget": budget,
            "remaining_units": max(0, budget - used),
            "by_endpoint": by_endpoint,
        }

    # ── Drafts, Scheduled Uploads, Cadences, Watch Rules ────────────────────

    def save_draft(
        self,
        *,
        body: str,
        title: str = "",
        kind: str = "video_upload",
        account_id: str = "",
        channel_id: str = "",
        target_id: str = "",
        video_path: str = "",
        thumbnail_path: str = "",
        playlist_id: str = "",
        privacy_status: str = "private",
        scheduled_for: str = "",
        draft_id: str = "",
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        did = draft_id.strip() or f"dr-{uuid.uuid4().hex[:10]}"
        now = _utc_now()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO drafts (
                    draft_id, account_id, channel_id, kind, title, body, target_id,
                    video_path, thumbnail_path, playlist_id, privacy_status, scheduled_for, meta_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(draft_id) DO UPDATE SET
                    account_id = excluded.account_id,
                    channel_id = excluded.channel_id,
                    kind = excluded.kind,
                    title = excluded.title,
                    body = excluded.body,
                    target_id = excluded.target_id,
                    video_path = excluded.video_path,
                    thumbnail_path = excluded.thumbnail_path,
                    playlist_id = excluded.playlist_id,
                    privacy_status = excluded.privacy_status,
                    scheduled_for = excluded.scheduled_for,
                    meta_json = excluded.meta_json,
                    updated_at = excluded.updated_at
                """,
                (
                    did,
                    account_id,
                    channel_id,
                    kind,
                    title,
                    body,
                    target_id,
                    video_path,
                    thumbnail_path,
                    playlist_id,
                    privacy_status,
                    scheduled_for,
                    json.dumps(meta or {}, default=str),
                    now,
                ),
            )
            self._upsert_fts(
                conn,
                item_id=did,
                item_type="draft",
                channel_id=channel_id,
                author=account_id,
                title=title or kind,
                body=body,
            )
        return {
            "draft_id": did,
            "account_id": account_id,
            "channel_id": channel_id,
            "kind": kind,
            "title": title,
            "body": body,
            "video_path": video_path,
            "thumbnail_path": thumbnail_path,
            "playlist_id": playlist_id,
            "privacy_status": privacy_status,
            "scheduled_for": scheduled_for,
            "updated_at": now,
        }

    def list_drafts(self, *, channel_id: str | None = None, kind: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if channel_id:
            clauses.append("channel_id = ?")
            params.append(channel_id)
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(200, int(limit))))
        with self._lock, self._connect() as conn:
            rows = conn.execute(f"SELECT * FROM drafts {where} ORDER BY updated_at DESC LIMIT ?", params).fetchall()
        return [
            {
                "draft_id": r["draft_id"],
                "account_id": r["account_id"],
                "channel_id": r["channel_id"],
                "kind": r["kind"],
                "title": r["title"],
                "body": r["body"],
                "target_id": r["target_id"],
                "video_path": r["video_path"],
                "thumbnail_path": r["thumbnail_path"],
                "playlist_id": r["playlist_id"],
                "privacy_status": r["privacy_status"],
                "scheduled_for": r["scheduled_for"],
                "meta": json.loads(r["meta_json"] or "{}"),
                "updated_at": r["updated_at"],
            }
            for r in rows
        ]

    def delete_draft(self, draft_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM drafts WHERE draft_id = ?", (draft_id,))
            conn.execute("DELETE FROM vault_fts WHERE item_id = ? AND item_type = 'draft'", (draft_id,))
        return cur.rowcount > 0

    def save_scheduled_upload(
        self,
        *,
        title: str,
        video_path: str,
        schedule_at: str,
        account_id: str = "",
        channel_id: str = "",
        description: str = "",
        thumbnail_path: str = "",
        playlist_id: str = "",
        tags: list[str] | None = None,
        category_id: str = "28",
        privacy_status: str = "public",
        made_for_kids: bool = False,
        transport: str = "auto",
        cadence_id: str = "",
        episode_key: str = "",
        schedule_id: str = "",
        status: str = "scheduled",
    ) -> dict[str, Any]:
        sid = schedule_id.strip() or f"sch-{uuid.uuid4().hex[:10]}"
        now = _utc_now()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO scheduled_uploads (
                    schedule_id, account_id, channel_id, title, description, video_path,
                    thumbnail_path, playlist_id, tags_json, category_id, privacy_status,
                    made_for_kids, schedule_at, transport, cadence_id, episode_key, status,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(schedule_id) DO UPDATE SET
                    title = excluded.title,
                    description = excluded.description,
                    video_path = excluded.video_path,
                    thumbnail_path = excluded.thumbnail_path,
                    playlist_id = excluded.playlist_id,
                    tags_json = excluded.tags_json,
                    privacy_status = excluded.privacy_status,
                    schedule_at = excluded.schedule_at,
                    transport = excluded.transport,
                    status = excluded.status,
                    updated_at = excluded.updated_at
                """,
                (
                    sid,
                    account_id,
                    channel_id,
                    title,
                    description,
                    video_path,
                    thumbnail_path,
                    playlist_id,
                    json.dumps(tags or []),
                    category_id,
                    privacy_status,
                    1 if made_for_kids else 0,
                    schedule_at,
                    transport,
                    cadence_id,
                    episode_key,
                    status,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM scheduled_uploads WHERE schedule_id = ?", (sid,)).fetchone()
        return self._row_to_scheduled_upload(row)

    def _row_to_scheduled_upload(self, r: sqlite3.Row) -> dict[str, Any]:
        return {
            "schedule_id": r["schedule_id"],
            "account_id": r["account_id"],
            "channel_id": r["channel_id"],
            "title": r["title"],
            "description": r["description"],
            "video_path": r["video_path"],
            "thumbnail_path": r["thumbnail_path"],
            "playlist_id": r["playlist_id"],
            "tags": json.loads(r["tags_json"] or "[]"),
            "category_id": r["category_id"],
            "privacy_status": r["privacy_status"],
            "made_for_kids": bool(r["made_for_kids"]),
            "schedule_at": r["schedule_at"],
            "transport": r["transport"],
            "cadence_id": r["cadence_id"],
            "episode_key": r["episode_key"],
            "status": r["status"],
            "video_id": r["video_id"],
            "result": json.loads(r["result_json"] or "{}"),
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        }

    def list_scheduled_uploads(
        self,
        *,
        channel_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if channel_id:
            clauses.append("channel_id = ?")
            params.append(channel_id)
        if status:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(500, int(limit))))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM scheduled_uploads {where} ORDER BY schedule_at ASC LIMIT ?",
                params,
            ).fetchall()
        return [self._row_to_scheduled_upload(r) for r in rows]

    def update_scheduled_upload_status(
        self,
        schedule_id: str,
        status: str,
        *,
        video_id: str = "",
        result: dict[str, Any] | None = None,
    ) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE scheduled_uploads SET status = ?, video_id = COALESCE(NULLIF(?, ''), video_id), result_json = ?, updated_at = ? WHERE schedule_id = ?",
                (status, video_id, json.dumps(result or {}, default=str), _utc_now(), schedule_id),
            )
        return cur.rowcount > 0

    def upsert_cadence_series(
        self,
        *,
        name: str,
        slug: str,
        description: str = "",
        account_id: str = "",
        channel_id: str = "",
        playlist_id: str = "",
        timezone: str = "America/Chicago",
        weekdays: list[str] | None = None,
        post_time_local: str = "09:30",
        privacy_status: str = "public",
        transport: str = "auto",
        enabled: bool = True,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = _utc_now()
        clean_slug = slug.strip().lower().replace(" ", "-")
        with self._lock, self._connect() as conn:
            existing = conn.execute("SELECT cadence_id FROM cadence_series WHERE slug = ?", (clean_slug,)).fetchone()
            cid = existing["cadence_id"] if existing else f"cad-{uuid.uuid4().hex[:10]}"
            conn.execute(
                """
                INSERT INTO cadence_series (
                    cadence_id, name, slug, description, account_id, channel_id, playlist_id,
                    timezone, weekdays_json, post_time_local, privacy_status, transport, enabled,
                    meta_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(slug) DO UPDATE SET
                    name = excluded.name,
                    description = excluded.description,
                    account_id = COALESCE(NULLIF(excluded.account_id, ''), cadence_series.account_id),
                    channel_id = COALESCE(NULLIF(excluded.channel_id, ''), cadence_series.channel_id),
                    playlist_id = COALESCE(NULLIF(excluded.playlist_id, ''), cadence_series.playlist_id),
                    timezone = excluded.timezone,
                    weekdays_json = excluded.weekdays_json,
                    post_time_local = excluded.post_time_local,
                    privacy_status = excluded.privacy_status,
                    transport = excluded.transport,
                    enabled = excluded.enabled,
                    meta_json = excluded.meta_json,
                    updated_at = excluded.updated_at
                """,
                (
                    cid,
                    name,
                    clean_slug,
                    description,
                    account_id,
                    channel_id,
                    playlist_id,
                    timezone,
                    json.dumps(weekdays or ["tue", "thu"]),
                    post_time_local,
                    privacy_status,
                    transport,
                    1 if enabled else 0,
                    json.dumps(meta or {}, default=str),
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM cadence_series WHERE slug = ?", (clean_slug,)).fetchone()
        return self._row_to_cadence(row)

    def _row_to_cadence(self, r: sqlite3.Row) -> dict[str, Any]:
        return {
            "cadence_id": r["cadence_id"],
            "name": r["name"],
            "slug": r["slug"],
            "description": r["description"],
            "account_id": r["account_id"],
            "channel_id": r["channel_id"],
            "playlist_id": r["playlist_id"],
            "timezone": r["timezone"],
            "weekdays": json.loads(r["weekdays_json"] or "[]"),
            "post_time_local": r["post_time_local"],
            "privacy_status": r["privacy_status"],
            "transport": r["transport"],
            "enabled": bool(r["enabled"]),
            "meta": json.loads(r["meta_json"] or "{}"),
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        }

    def list_cadence_series(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM cadence_series ORDER BY updated_at DESC").fetchall()
        return [self._row_to_cadence(r) for r in rows]

    def get_cadence_series(self, slug_or_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM cadence_series WHERE slug = ? OR cadence_id = ? LIMIT 1",
                (slug_or_id.strip().lower(), slug_or_id.strip()),
            ).fetchone()
        return self._row_to_cadence(row) if row else None

    def upsert_cadence_item(
        self,
        *,
        cadence_id: str,
        episode_index: int,
        episode_key: str,
        title: str,
        description: str = "",
        video_path: str = "",
        thumbnail_path: str = "",
        tags: list[str] | None = None,
        playlist_id: str = "",
        reference_url: str = "",
        scheduled_for: str = "",
        schedule_id: str = "",
        status: str = "staged",
        published_video_id: str = "",
        published_url: str = "",
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = _utc_now()
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT item_id FROM cadence_items WHERE cadence_id = ? AND episode_key = ?",
                (cadence_id, episode_key),
            ).fetchone()
            iid = existing["item_id"] if existing else f"ci-{uuid.uuid4().hex[:10]}"
            conn.execute(
                """
                INSERT INTO cadence_items (
                    item_id, cadence_id, episode_index, episode_key, title, description,
                    video_path, thumbnail_path, tags_json, playlist_id, reference_url,
                    scheduled_for, schedule_id, status, published_video_id, published_url,
                    meta_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(item_id) DO UPDATE SET
                    episode_index = excluded.episode_index,
                    title = excluded.title,
                    description = excluded.description,
                    video_path = excluded.video_path,
                    thumbnail_path = excluded.thumbnail_path,
                    tags_json = excluded.tags_json,
                    playlist_id = excluded.playlist_id,
                    reference_url = excluded.reference_url,
                    scheduled_for = COALESCE(NULLIF(excluded.scheduled_for, ''), cadence_items.scheduled_for),
                    schedule_id = COALESCE(NULLIF(excluded.schedule_id, ''), cadence_items.schedule_id),
                    status = excluded.status,
                    published_video_id = COALESCE(NULLIF(excluded.published_video_id, ''), cadence_items.published_video_id),
                    published_url = COALESCE(NULLIF(excluded.published_url, ''), cadence_items.published_url),
                    meta_json = excluded.meta_json,
                    updated_at = excluded.updated_at
                """,
                (
                    iid,
                    cadence_id,
                    int(episode_index),
                    episode_key,
                    title,
                    description,
                    video_path,
                    thumbnail_path,
                    json.dumps(tags or []),
                    playlist_id,
                    reference_url,
                    scheduled_for,
                    schedule_id,
                    status,
                    published_video_id,
                    published_url,
                    json.dumps(meta or {}, default=str),
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM cadence_items WHERE item_id = ?", (iid,)).fetchone()
        return self._row_to_cadence_item(row)

    def _row_to_cadence_item(self, r: sqlite3.Row) -> dict[str, Any]:
        return {
            "item_id": r["item_id"],
            "cadence_id": r["cadence_id"],
            "episode_index": int(r["episode_index"]),
            "episode_key": r["episode_key"],
            "title": r["title"],
            "description": r["description"],
            "video_path": r["video_path"],
            "thumbnail_path": r["thumbnail_path"],
            "tags": json.loads(r["tags_json"] or "[]"),
            "playlist_id": r["playlist_id"],
            "reference_url": r["reference_url"],
            "scheduled_for": r["scheduled_for"],
            "schedule_id": r["schedule_id"],
            "status": r["status"],
            "published_video_id": r["published_video_id"],
            "published_url": r["published_url"],
            "meta": json.loads(r["meta_json"] or "{}"),
            "updated_at": r["updated_at"],
        }

    def list_cadence_items(self, cadence_id: str) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM cadence_items WHERE cadence_id = ? ORDER BY episode_index ASC",
                (cadence_id,),
            ).fetchall()
        return [self._row_to_cadence_item(r) for r in rows]

    def upsert_watch_rule(
        self,
        *,
        name: str,
        surface: str = "comments",
        channel_id: str = "",
        account_id: str = "",
        keywords: list[str] | None = None,
        notify_agent_board: bool = True,
        notify_speech: bool = False,
        enabled: bool = True,
        rule_id: str = "",
        meta: dict[str, Any] | None = None,
        cadence: bool | dict[str, Any] = False,
        auto_star: bool = False,
        conversation_id: str | None = None,
    ) -> dict[str, Any]:
        rid = rule_id.strip() or f"wr-{uuid.uuid4().hex[:10]}"
        now = _utc_now()
        existing_rules = self.list_watch_rules()
        existing = next((r for r in existing_rules if r["rule_id"] == rid), None)
        eff_meta: dict[str, Any] = dict((existing or {}).get("meta") or {})
        if meta:
            eff_meta.update(meta)
        if cadence:
            eff_meta["cadence"] = maybe_register_emissary_cadence(
                cadence,
                channel="youtube",
                label="YouTube",
                account=account_id or None,
                target=channel_id or None,
                target_flag="--channel-id",
                rule_name=name,
            )
        if auto_star:
            eff_meta["autoStar"] = make_auto_star_meta(conversation_id)
        elif existing is not None and isinstance(eff_meta.get("autoStar"), dict):
            ameta = dict(eff_meta["autoStar"])
            was_enabled = bool(existing.get("enabled", True))
            if was_enabled and not enabled:
                unstar_cid = should_unstar_for_rule(existing_rules, {**existing, "enabled": False})
                if unstar_cid:
                    maybe_star_conversation(unstar_cid, starred=False)
                    ameta["status"] = "unstarred"
                    ameta["autoStarred"] = False
                    eff_meta["autoStar"] = ameta
            elif not was_enabled and enabled and ameta.get("enabled") and ameta.get("conversationId") and ameta.get("status") != "starred":
                s_res = maybe_star_conversation(str(ameta["conversationId"]), starred=True)
                if s_res.get("status") == "starred":
                    ameta["status"] = "starred"
                    ameta["wasAlreadyStarred"] = bool(s_res.get("was_already_starred", False))
                    ameta["autoStarred"] = bool(s_res.get("changed", False))
                    eff_meta["autoStar"] = ameta
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO watch_rules (
                    rule_id, name, surface, channel_id, account_id, keywords_json,
                    notify_agent_board, notify_speech, enabled, meta_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(rule_id) DO UPDATE SET
                    name = excluded.name,
                    surface = excluded.surface,
                    channel_id = excluded.channel_id,
                    account_id = excluded.account_id,
                    keywords_json = excluded.keywords_json,
                    notify_agent_board = excluded.notify_agent_board,
                    notify_speech = excluded.notify_speech,
                    enabled = excluded.enabled,
                    meta_json = excluded.meta_json,
                    updated_at = excluded.updated_at
                """,
                (
                    rid,
                    name,
                    surface,
                    channel_id,
                    account_id,
                    json.dumps(keywords or []),
                    1 if notify_agent_board else 0,
                    1 if notify_speech else 0,
                    1 if enabled else 0,
                    json.dumps(eff_meta, default=str),
                    now,
                ),
            )
        out: dict[str, Any] = {
            "rule_id": rid,
            "name": name,
            "surface": surface,
            "channel_id": channel_id,
            "account_id": account_id,
            "keywords": keywords or [],
            "notify_agent_board": notify_agent_board,
            "notify_speech": notify_speech,
            "enabled": enabled,
            "meta": eff_meta,
        }
        if "cadence" in eff_meta:
            out["cadence"] = eff_meta["cadence"]
        if "autoStar" in eff_meta:
            out["autoStar"] = eff_meta["autoStar"]
        return out

    def list_watch_rules(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM watch_rules ORDER BY updated_at DESC").fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            meta = json.loads(r["meta_json"] or "{}")
            item: dict[str, Any] = {
                "rule_id": r["rule_id"],
                "name": r["name"],
                "surface": r["surface"],
                "channel_id": r["channel_id"],
                "account_id": r["account_id"],
                "keywords": json.loads(r["keywords_json"] or "[]"),
                "notify_agent_board": bool(r["notify_agent_board"]),
                "notify_speech": bool(r["notify_speech"]),
                "enabled": bool(r["enabled"]),
                "last_triggered_at": r["last_triggered_at"],
                "meta": meta,
                "updated_at": r["updated_at"],
            }
            if isinstance(meta, dict):
                if "cadence" in meta:
                    item["cadence"] = meta["cadence"]
                if "autoStar" in meta:
                    item["autoStar"] = meta["autoStar"]
            out.append(item)
        return out

    def toggle_watch_rule(self, rule_id: str, enabled: bool) -> bool:
        rules_before = self.list_watch_rules()
        target = next((r for r in rules_before if r["rule_id"] == rule_id), None)
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE watch_rules SET enabled = ?, updated_at = ? WHERE rule_id = ?",
                (1 if enabled else 0, _utc_now(), rule_id),
            )
            updated = cur.rowcount > 0
        if not updated or target is None:
            return updated
        meta = dict(target.get("meta") or {})
        ameta = dict(meta.get("autoStar") or {}) if isinstance(meta.get("autoStar"), dict) else {}
        if not enabled:
            unstar_cid = should_unstar_for_rule(rules_before, {**target, "enabled": False})
            if unstar_cid:
                maybe_star_conversation(unstar_cid, starred=False)
                ameta["status"] = "unstarred"
                ameta["autoStarred"] = False
                meta["autoStar"] = ameta
                with self._lock, self._connect() as conn:
                    conn.execute(
                        "UPDATE watch_rules SET meta_json = ?, updated_at = ? WHERE rule_id = ?",
                        (json.dumps(meta, default=str), _utc_now(), rule_id),
                    )
        elif (
            not bool(target.get("enabled", True))
            and ameta.get("enabled")
            and ameta.get("conversationId")
            and ameta.get("status") != "starred"
        ):
            s_res = maybe_star_conversation(str(ameta["conversationId"]), starred=True)
            if s_res.get("status") == "starred":
                ameta["status"] = "starred"
                ameta["wasAlreadyStarred"] = bool(s_res.get("was_already_starred", False))
                ameta["autoStarred"] = bool(s_res.get("changed", False))
                meta["autoStar"] = ameta
                with self._lock, self._connect() as conn:
                    conn.execute(
                        "UPDATE watch_rules SET meta_json = ?, updated_at = ? WHERE rule_id = ?",
                        (json.dumps(meta, default=str), _utc_now(), rule_id),
                    )
        return updated

    def delete_watch_rule(self, rule_id: str) -> bool:
        rules_before = self.list_watch_rules()
        removed = next((r for r in rules_before if r["rule_id"] == rule_id), None)
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM watch_rules WHERE rule_id = ?", (rule_id,))
            deleted = cur.rowcount > 0
        if deleted and removed is not None:
            remaining = [r for r in rules_before if r["rule_id"] != rule_id]
            unstar_cid = should_unstar_for_rule(remaining, removed)
            if unstar_cid:
                maybe_star_conversation(unstar_cid, starred=False)
        return deleted

    def delta_probe_vault(
        self,
        *,
        account_id: str | None = None,
        channel_id: str | None = None,
        surface: str | None = None,
        limit: int = 50,
        save_snapshot: bool = True,
        force: bool = False,
    ) -> dict[str, Any]:
        """Cheap read-only SHA-256 delta probe across vaulted YouTube comments, videos, and channels."""
        import time

        t0 = time.monotonic()
        pol = load_policy(self.config_dir)
        surf = surface.strip().lower() if surface and surface.strip().lower() != "all" else None
        acct = account_id.strip() if account_id and account_id.strip() else None
        chid = channel_id.strip() if channel_id and channel_id.strip() else None
        cap = max(1, min(int(limit), 200))
        scope = "_".join(x for x in (acct or "all", chid or "all", surf or "all") if x)
        snap_path = default_delta_snapshot_path(self.config_dir, scope)
        previous = {} if force else load_delta_snapshots(snap_path)

        current: dict[str, dict[str, Any]] = {}
        surface_groups: dict[str, list[dict[str, Any]]] = {"comments": [], "videos": [], "channels": []}
        errors: list[dict[str, Any]] = []

        if surf in (None, "comments"):
            try:
                for cm in self.list_comments(channel_id=chid, limit=cap):
                    if acct and str(cm.get("account_id") or "") != acct:
                        continue
                    key = f"comment:{cm['comment_id']}"
                    sig = compute_item_signature(
                        cm,
                        ("comment_id", "video_id", "channel_id", "author_name", "body", "moderation_status", "like_count"),
                    )
                    entry = {
                        "id": key,
                        "surface": "comments",
                        "hash": sig,
                        "label": str(cm.get("video_id") or cm.get("comment_id") or ""),
                        "sender": str(cm.get("author_name") or ""),
                        "preview": pol.redact_text(str(cm.get("body") or ""))[:220],
                        "timestamp": str(cm.get("published_at") or cm.get("updated_at") or ""),
                    }
                    current[key] = entry
                    surface_groups["comments"].append(entry)
            except Exception as exc:
                errors.append({"surface": "comments", "error": str(exc)})

        if surf in (None, "videos"):
            try:
                for v in self.list_videos(channel_id=chid, account_id=acct, limit=cap):
                    key = f"video:{v['video_id']}"
                    sig = compute_item_signature(
                        v,
                        ("video_id", "channel_id", "title", "privacy_status", "view_count", "like_count", "comment_count"),
                    )
                    entry = {
                        "id": key,
                        "surface": "videos",
                        "hash": sig,
                        "label": pol.redact_text(str(v.get("title") or v.get("video_id") or "")),
                        "sender": str(v.get("channel_id") or ""),
                        "preview": pol.redact_text(str(v.get("title") or v.get("description") or ""))[:220],
                        "timestamp": str(v.get("published_at") or v.get("updated_at") or ""),
                    }
                    current[key] = entry
                    surface_groups["videos"].append(entry)
            except Exception as exc:
                errors.append({"surface": "videos", "error": str(exc)})

        if surf in (None, "channels"):
            try:
                for ch in self.list_channels(account_id=acct):
                    if chid and ch.get("channel_id") != chid:
                        continue
                    key = f"channel:{ch['channel_id']}"
                    sig = compute_item_signature(
                        ch,
                        ("channel_id", "title", "handle", "subscriber_count", "video_count", "view_count"),
                    )
                    entry = {
                        "id": key,
                        "surface": "channels",
                        "hash": sig,
                        "label": str(ch.get("title") or ch.get("channel_id") or ""),
                        "sender": str(ch.get("handle") or ""),
                        "preview": pol.redact_text(str(ch.get("description") or ch.get("title") or ""))[:220],
                        "timestamp": str(ch.get("updated_at") or ""),
                    }
                    current[key] = entry
                    surface_groups["channels"].append(entry)
            except Exception as exc:
                errors.append({"surface": "channels", "error": str(exc)})

        diff = diff_delta_snapshots(previous, current)
        surface_sigs = {
            name: compute_surface_signature(items, id_key="id")
            for name, items in surface_groups.items()
        }
        unseen_ids = list(diff["changed_items"][:50])
        unseen_incoming = [
            {
                "id": k,
                "surface": current[k]["surface"],
                "label": current[k]["label"],
                "sender": current[k]["sender"],
                "preview": current[k]["preview"],
                "timestamp": current[k]["timestamp"],
            }
            for k in unseen_ids
            if k in current
        ]
        if save_snapshot:
            save_delta_snapshots(snap_path, current)
        return {
            "status": "partial" if errors and current else ("error" if errors and not current else "ok"),
            "checked_at": _utc_now(),
            "elapsed_seconds": round(time.monotonic() - t0, 3),
            "checked_items": diff["checked_items"],
            "skipped_items": diff["skipped_items"],
            "changed_items": diff["changed_items"],
            "removed_items": diff["removed_items"],
            "surface_signatures": surface_sigs,
            "unseen_incoming": unseen_incoming,
            "unseen_ids": unseen_ids,
            "any_changed": diff["any_changed"],
            "new_activity": diff["new_activity"],
            "errors": errors,
        }

    # ── Full-Text Search, Stats & SHA-256 Verified Export ───────────────────

    def search(
        self,
        query: str,
        *,
        channel_id: str | None = None,
        item_type: str | None = None,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        q = str(query or "").strip()
        if not q:
            return []
        pol = load_policy(self.config_dir)
        clauses = ["vault_fts MATCH ?"]
        # Safe FTS5 phrase quoting for queries with punctuation
        safe_q = q if any(op in q for op in (" OR ", " AND ", '"', "*")) else f'"{q.replace(chr(34), "")}"'
        params: list[Any] = [safe_q]
        if channel_id:
            clauses.append("channel_id = ?")
            params.append(channel_id)
        if item_type:
            clauses.append("item_type = ?")
            params.append(item_type)
        params.append(max(1, min(200, int(limit))))
        sql = (
            f"SELECT item_id, item_type, channel_id, author, title, "
            f"snippet(vault_fts, 5, '[', ']', '...', 24) AS snippet "
            f"FROM vault_fts WHERE {' AND '.join(clauses)} LIMIT ?"
        )
        with self._lock, self._connect() as conn:
            try:
                rows = conn.execute(sql, params).fetchall()
            except sqlite3.OperationalError:
                like_q = f"%{q}%"
                rows = conn.execute(
                    "SELECT item_id, item_type, channel_id, author, title, substr(body, 1, 220) AS snippet "
                    "FROM vault_fts WHERE body LIKE ? OR title LIKE ? LIMIT ?",
                    (like_q, like_q, max(1, min(200, int(limit)))),
                ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            if pol.is_ignored(channel_id=r["channel_id"], author=r["author"], text=f"{r['title']} {r['snippet']}"):
                continue
            out.append(
                {
                    "item_id": r["item_id"],
                    "item_type": r["item_type"],
                    "channel_id": r["channel_id"],
                    "author": r["author"],
                    "title": pol.redact_text(r["title"]),
                    "snippet": pol.redact_text(r["snippet"]),
                }
            )
        return out

    def get_stats(self) -> dict[str, Any]:
        tables = (
            "accounts",
            "channels",
            "videos",
            "comments",
            "playlists",
            "captions",
            "localizations",
            "subscriptions",
            "analytics_snapshots",
            "drafts",
            "scheduled_uploads",
            "cadence_series",
            "cadence_items",
            "watch_rules",
        )
        counts: dict[str, int] = {}
        with self._lock, self._connect() as conn:
            for t in tables:
                counts[t] = int(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0])
        return {
            "db_path": str(self.db_path),
            "counts": counts,
            "quota_today": self.get_quota_summary(),
        }

    def export_archive_bundle(
        self,
        *,
        channel_id: str | None = None,
        label: str = "youtube-archive",
        exports_dir: Path | None = None,
    ) -> dict[str, Any]:
        base = ensure_private_dir(Path(exports_dir or get_default_exports_dir()))
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        safe_label = "".join(c if c.isalnum() or c in ("-", "_") else "-" for c in label).strip("-") or "youtube-archive"
        bundle_dir = ensure_private_dir(base / f"{safe_label}-{stamp}")

        accounts = self.list_accounts()
        channels = self.list_channels()
        if channel_id:
            channels = [c for c in channels if c["channel_id"] == channel_id]
        videos = self.list_videos(channel_id=channel_id, limit=500)
        comments = self.list_comments(channel_id=channel_id, limit=500)
        playlists = self.list_playlists(channel_id=channel_id, limit=200)
        analytics = self.list_analytics_snapshots(channel_id=channel_id, limit=100)

        vault_json_path = bundle_dir / "vault.json"
        vault_json_path.write_text(
            json.dumps(
                {
                    "exported_at": _utc_now(),
                    "channel_filter": channel_id or "all",
                    "accounts": accounts,
                    "channels": channels,
                    "videos": videos,
                    "comments": comments,
                    "playlists": playlists,
                    "analytics": analytics,
                },
                indent=2,
                default=str,
            )
            + "\n",
            encoding="utf-8",
        )

        videos_csv_path = bundle_dir / "videos.csv"
        with videos_csv_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["video_id", "channel_id", "title", "privacy_status", "published_at", "views", "likes", "comments", "oembed_verified", "video_url", "sha256"])
            for v in videos:
                writer.writerow([
                    v["video_id"], v["channel_id"], v["title"], v["privacy_status"], v["published_at"],
                    v["view_count"], v["like_count"], v["comment_count"], v["oembed_verified"], v["video_url"], v["sha256"],
                ])

        comments_csv_path = bundle_dir / "comments.csv"
        with comments_csv_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["comment_id", "video_id", "channel_id", "author_name", "published_at", "moderation_status", "likes", "body", "sha256"])
            for c in comments:
                writer.writerow([
                    c["comment_id"], c["video_id"], c["channel_id"], c["author_name"], c["published_at"],
                    c["moderation_status"], c["like_count"], c["body"], c["sha256"],
                ])

        summary_md_path = bundle_dir / "SUMMARY.md"
        summary_md_path.write_text(
            "\n".join(
                [
                    f"# Roshi's YouTube Vault Export — {safe_label}",
                    "",
                    f"- **Exported (UTC):** `{_utc_now()}`",
                    f"- **Channel Filter:** `{channel_id or 'all'}`",
                    f"- **Accounts:** {len(accounts)}",
                    f"- **Channels:** {len(channels)}",
                    f"- **Videos:** {len(videos)}",
                    f"- **Comments:** {len(comments)}",
                    f"- **Playlists:** {len(playlists)}",
                    f"- **Analytics Snapshots:** {len(analytics)}",
                    "",
                ]
            ),
            encoding="utf-8",
        )

        files = [vault_json_path, videos_csv_path, comments_csv_path, summary_md_path]
        manifest = {
            "exported_at": _utc_now(),
            "bundle_dir": str(bundle_dir),
            "files": [
                {"name": p.name, "size_bytes": p.stat().st_size, "sha256": _sha256_file(p)}
                for p in files
            ],
        }
        manifest_path = bundle_dir / "MANIFEST_SHA256.json"
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        return {
            "status": "exported",
            "bundle_dir": str(bundle_dir),
            "manifest_path": str(manifest_path),
            "counts": {
                "accounts": len(accounts),
                "channels": len(channels),
                "videos": len(videos),
                "comments": len(comments),
                "playlists": len(playlists),
            },
            "manifest": manifest,
        }
