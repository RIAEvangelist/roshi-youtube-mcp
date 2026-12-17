"""Offline Google Takeout YouTube Archive Importer (ZIP or extracted folder).

Ingests local Google Takeout YouTube exports into `YouTubeVault`:
  - `subscriptions/subscriptions.csv` -> `subscriptions` table
  - `playlists/*.csv` -> `playlists` + `playlist_items` tables
  - `my-comments/*.csv` -> `comments` table (SHA-256 FTS5 indexed)
  - `history/watch-history.json` -> metadata/history count & optional video index
  - `videos/*.json` -> `videos` table
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import zipfile
from pathlib import Path
from typing import Any

from .media import extract_video_id
from .vault import YouTubeVault


def _read_csv_rows(text: str) -> list[dict[str, str]]:
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    return [{str(k or "").strip(): str(v or "").strip() for k, v in row.items()} for row in reader]


def import_youtube_takeout(
    source_path: str,
    *,
    vault: YouTubeVault,
    account_id: str = "",
    channel_id: str = "",
) -> dict[str, Any]:
    """Import an offline Google Takeout YouTube ZIP or folder into the local SHA-256 FTS5 vault."""
    src = Path(source_path).expanduser().resolve()
    if not src.exists():
        raise FileNotFoundError(f"Takeout archive not found: {src}")

    eff_account = account_id.strip() or f"yt_takeout_{src.stem}"
    vault.upsert_account(
        account_id=eff_account,
        auth_mode="takeout_archive",
        display_name=f"Takeout ({src.name})",
        status="imported",
    )

    counts = {"subscriptions": 0, "playlists": 0, "playlist_items": 0, "comments": 0, "videos": 0}

    def _process_entry(rel_name: str, raw_bytes: bytes) -> None:
        norm = rel_name.replace("\\", "/").lower()
        text = raw_bytes.decode("utf-8", errors="replace")

        if norm.endswith("subscriptions.csv"):
            for row in _read_csv_rows(text):
                tcid = row.get("Channel Id") or row.get("Channel ID") or ""
                title = row.get("Channel Title") or row.get("Title") or tcid
                url = row.get("Channel Url") or row.get("Channel URL") or ""
                if not title:
                    continue
                sid = f"sub_{eff_account}_{tcid or hashlib.sha256(title.encode()).hexdigest()[:10]}"
                vault.upsert_subscription(
                    subscription_id=sid,
                    account_id=eff_account,
                    channel_id=channel_id,
                    target_channel_id=tcid,
                    target_title=title,
                    target_url=url,
                )
                counts["subscriptions"] += 1

        elif "/playlists/" in f"/{norm}" and norm.endswith(".csv"):
            pl_name = Path(rel_name).stem.replace("-videos", "").strip()
            pl_id = "pl_takeout_" + hashlib.sha256(f"{eff_account}|{pl_name}".encode()).hexdigest()[:12]
            rows = _read_csv_rows(text)
            vault.upsert_playlist(
                playlist_id=pl_id,
                channel_id=channel_id,
                account_id=eff_account,
                title=pl_name,
                item_count=len(rows),
                meta={"source": "google_takeout"},
            )
            counts["playlists"] += 1
            for idx, row in enumerate(rows):
                vid = extract_video_id(row.get("Video ID") or row.get("Video Id") or "")
                if not vid:
                    continue
                vault.upsert_playlist_item(
                    playlist_id=pl_id,
                    video_id=vid,
                    position=idx,
                    added_at=row.get("Playlist Video Creation Timestamp") or row.get("Time Added") or "",
                )
                counts["playlist_items"] += 1

        elif "comment" in norm and norm.endswith(".csv"):
            for idx, row in enumerate(_read_csv_rows(text)):
                vid = extract_video_id(row.get("Video ID") or row.get("Video Id") or "")
                body = row.get("Comment Text") or row.get("Comment") or row.get("Text") or ""
                if not body:
                    continue
                cid = row.get("Comment ID") or f"cmt_takeout_{hashlib.sha256(f'{eff_account}|{vid}|{idx}|{body}'.encode()).hexdigest()[:14]}"
                vault.upsert_comment(
                    comment_id=cid,
                    video_id=vid or "unknown",
                    channel_id=channel_id or row.get("Channel ID") or "",
                    account_id=eff_account,
                    author_name=eff_account,
                    body=body,
                    published_at=row.get("Comment Create Timestamp") or row.get("Timestamp") or "",
                    meta={"source": "google_takeout"},
                )
                counts["comments"] += 1

        elif norm.endswith(".json") and ("video" in norm or "watch-history" in norm):
            try:
                parsed = json.loads(text)
            except Exception:
                return
            items = parsed if isinstance(parsed, list) else [parsed]
            for it in items[:2000]:
                if not isinstance(it, dict):
                    continue
                vid = extract_video_id(str(it.get("videoId") or it.get("id") or it.get("titleUrl") or ""))
                title = str(it.get("title") or "").removeprefix("Watched ").strip()
                if not vid or len(vid) != 11 or not title:
                    continue
                vault.upsert_video(
                    video_id=vid,
                    channel_id=channel_id,
                    account_id=eff_account,
                    title=title,
                    description=str(it.get("description") or ""),
                    published_at=str(it.get("time") or it.get("publishedAt") or ""),
                    meta={"source": "google_takeout"},
                )
                counts["videos"] += 1

    if src.is_file() and src.suffix.lower() == ".zip":
        with zipfile.ZipFile(src, "r") as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                _process_entry(info.filename, zf.read(info.filename))
    elif src.is_dir():
        for fp in src.rglob("*"):
            if fp.is_file() and fp.suffix.lower() in (".csv", ".json"):
                _process_entry(str(fp.relative_to(src)), fp.read_bytes())
    else:
        _process_entry(src.name, src.read_bytes())

    vault.log_audit("import_takeout", surface="studio", account_id=eff_account, channel_id=channel_id, summary=f"Imported Takeout: {counts}")
    return {"status": "imported", "source": str(src), "account_id": eff_account, "counts": counts}
