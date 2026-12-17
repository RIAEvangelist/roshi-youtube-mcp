"""Media preflight validation, `<2 MB` thumbnail optimizer, chapter parser & oEmbed verifier.

Solves the most common real-world YouTube publishing pitfalls:
  - Validates video files (format, existence, size) and metadata limits (100-char title,
    5000-char description, 500-char tags budget, valid privacy/publish_at).
  - Validates custom thumbnails strictly against YouTube's 2 MB limit (2,097,152 bytes) and
    optionally auto-converts/compresses oversized PNG/JPG thumbnails to a crisp 1280x720 JPEG
    under 2 MB when Pillow is available.
  - Parses chapter timestamps (`0:00 Intro`, `02:15 Next`) out of descriptions.
  - Runs live `oEmbed 200 OK` verification (`https://www.youtube.com/oembed`) to guarantee
    a published Public video is genuinely live and NOT stuck in Draft!
"""

from __future__ import annotations

import datetime as dt
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

MAX_TITLE_CHARS = 100
MAX_DESCRIPTION_CHARS = 5000
MAX_TAGS_TOTAL_CHARS = 500
MAX_THUMBNAIL_BYTES = 2 * 1024 * 1024  # 2 MB YouTube Studio / API limit
VALID_VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".mpeg", ".mpg", ".flv", ".wmv"}
VALID_THUMB_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
VALID_PRIVACY_STATUSES = {"private", "unlisted", "public", "scheduled"}

_VIDEO_ID_PATTERNS = (
    re.compile(r"(?:youtu\.be/|youtube\.com/(?:watch\?.*?v=|embed/|shorts/|live/))([A-Za-z0-9_-]{11})"),
    re.compile(r"studio\.youtube\.com/video/([A-Za-z0-9_-]{11})"),
    re.compile(r"^([A-Za-z0-9_-]{11})$"),
)

_CHAPTER_RE = re.compile(r"^\s*((?:\d{1,2}:)?\d{1,2}:\d{2})\s+(.+?)\s*$", re.MULTILINE)


def extract_video_id(video_id_or_url: str) -> str:
    """Extract an 11-character YouTube video ID from a URL or bare ID."""
    raw = str(video_id_or_url or "").strip()
    for pat in _VIDEO_ID_PATTERNS:
        m = pat.search(raw)
        if m:
            return m.group(1)
    return raw


def parse_chapters(description: str) -> list[dict[str, Any]]:
    """Extract YouTube chapter timestamps (`0:00 Intro`) from a video description."""
    chapters: list[dict[str, Any]] = []
    for m in _CHAPTER_RE.finditer(str(description or "")):
        ts = m.group(1)
        label = m.group(2).strip(" -—|")
        parts = [int(p) for p in ts.split(":")]
        if len(parts) == 2:
            secs = parts[0] * 60 + parts[1]
        elif len(parts) == 3:
            secs = parts[0] * 3600 + parts[1] * 60 + parts[2]
        else:
            continue
        chapters.append({"timestamp": ts, "seconds": secs, "title": label})
    return chapters


def validate_video_package(
    *,
    video_path: str,
    title: str,
    description: str = "",
    thumbnail_path: str = "",
    tags: list[str] | None = None,
    privacy_status: str = "private",
    publish_at: str = "",
) -> dict[str, Any]:
    """Validate local video/thumbnail files and YouTube metadata constraints before upload."""
    errors: list[str] = []
    warnings: list[str] = []

    vpath = Path(video_path).expanduser() if video_path else None
    video_size = 0
    if not vpath or not vpath.is_file():
        errors.append(f"Video file not found: {video_path!r}")
    else:
        video_size = vpath.stat().st_size
        if video_size == 0:
            errors.append(f"Video file is empty (0 bytes): {vpath}")
        if vpath.suffix.lower() not in VALID_VIDEO_EXTS:
            warnings.append(f"Unusual video extension {vpath.suffix!r}; YouTube prefers .mp4/.mov/.webm.")

    clean_title = str(title or "").strip()
    if not clean_title:
        errors.append("Video title is required.")
    elif len(clean_title) > MAX_TITLE_CHARS:
        errors.append(f"Title is {len(clean_title)} chars (YouTube max is {MAX_TITLE_CHARS}).")

    clean_desc = str(description or "")
    if len(clean_desc) > MAX_DESCRIPTION_CHARS:
        errors.append(f"Description is {len(clean_desc)} chars (YouTube max is {MAX_DESCRIPTION_CHARS}).")

    tag_list = [str(t).strip() for t in (tags or []) if str(t).strip()]
    tags_total = sum(len(t) for t in tag_list) + max(0, len(tag_list) - 1)
    if tags_total > MAX_TAGS_TOTAL_CHARS:
        warnings.append(f"Combined tags length is {tags_total} chars (YouTube limit is {MAX_TAGS_TOTAL_CHARS}).")

    priv = str(privacy_status or "private").strip().lower()
    if priv not in VALID_PRIVACY_STATUSES:
        errors.append(f"Invalid privacy_status {privacy_status!r}; use private, unlisted, public, or scheduled.")
    if priv == "scheduled" and not str(publish_at or "").strip():
        errors.append("`publish_at` ISO-8601 timestamp is required when privacy_status='scheduled'.")

    thumb_size = 0
    thumb_needs_compress = False
    if thumbnail_path:
        tpath = Path(thumbnail_path).expanduser()
        if not tpath.is_file():
            errors.append(f"Thumbnail file not found: {thumbnail_path!r}")
        else:
            thumb_size = tpath.stat().st_size
            if tpath.suffix.lower() not in VALID_THUMB_EXTS:
                warnings.append(f"Unusual thumbnail format {tpath.suffix!r}; YouTube recommends 1280x720 JPEG/PNG.")
            if thumb_size > MAX_THUMBNAIL_BYTES:
                thumb_needs_compress = True
                warnings.append(
                    f"Thumbnail is {thumb_size / (1024 * 1024):.2f} MB (> 2.00 MB YouTube limit). "
                    "Use `prepare_thumbnail()` or enable `auto_compress_thumbnail=True`."
                )

    chapters = parse_chapters(clean_desc)
    if chapters and chapters[0]["seconds"] != 0:
        warnings.append("Video chapters were detected, but YouTube requires the first chapter to start at 0:00.")

    return {
        "valid": not errors,
        "errors": errors,
        "warnings": warnings,
        "video_size_bytes": video_size,
        "video_size_mb": round(video_size / (1024 * 1024), 2) if video_size else 0.0,
        "thumbnail_size_bytes": thumb_size,
        "thumbnail_needs_compress": thumb_needs_compress,
        "title_chars": len(clean_title),
        "description_chars": len(clean_desc),
        "tag_count": len(tag_list),
        "chapter_count": len(chapters),
        "chapters": chapters,
    }


def prepare_thumbnail(
    source_path: str,
    *,
    output_path: str = "",
    max_bytes: int = MAX_THUMBNAIL_BYTES,
    target_width: int = 1280,
    target_height: int = 720,
) -> dict[str, Any]:
    """Ensure a thumbnail image is <= 2 MB JPEG/PNG (auto-resizing & JPEG-compressing with Pillow if needed)."""
    src = Path(source_path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Thumbnail source not found: {src}")
    orig_size = src.stat().st_size
    if orig_size <= max_bytes and src.suffix.lower() in (".jpg", ".jpeg", ".png") and not output_path:
        return {
            "status": "already_valid",
            "path": str(src),
            "original_bytes": orig_size,
            "final_bytes": orig_size,
            "compressed": False,
        }

    try:
        from PIL import Image
    except ImportError as exc:
        raise RuntimeError(
            "Pillow is required to auto-compress oversized thumbnails (> 2 MB). "
            "Install `pillow` or provide a <= 2 MB JPEG/PNG."
        ) from exc

    dst = Path(output_path).expanduser().resolve() if output_path else src.with_name(f"{src.stem}_yt_thumb.jpg")
    dst.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src) as img:
        rgb = img.convert("RGB")
        if rgb.width > target_width or rgb.height > target_height:
            rgb.thumbnail((target_width, target_height), Image.Resampling.LANCZOS)
        quality = 92
        while quality >= 50:
            rgb.save(dst, format="JPEG", quality=quality, optimize=True)
            if dst.stat().st_size <= max_bytes:
                break
            quality -= 6
    final_size = dst.stat().st_size
    return {
        "status": "prepared",
        "path": str(dst),
        "original_bytes": orig_size,
        "final_bytes": final_size,
        "within_limit": final_size <= max_bytes,
        "compressed": True,
    }


def verify_video_oembed(video_id_or_url: str, *, timeout: float = 6.0) -> dict[str, Any]:
    """Verify via YouTube's public oEmbed endpoint whether a video is truly live & Public (HTTP 200)."""
    vid = extract_video_id(video_id_or_url)
    watch_url = f"https://www.youtube.com/watch?v={vid}"
    oembed_url = f"https://www.youtube.com/oembed?{urllib.parse.urlencode({'url': watch_url, 'format': 'json'})}"
    checked_at = dt.datetime.now(dt.timezone.utc).isoformat()
    req = urllib.request.Request(oembed_url, headers={"User-Agent": "roshi-youtube-mcp/0.1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = int(resp.status)
            data = json.loads(resp.read().decode("utf-8"))
            return {
                "verified": status == 200,
                "http_status": status,
                "video_id": vid,
                "watch_url": watch_url,
                "short_url": f"https://youtu.be/{vid}",
                "title": data.get("title", ""),
                "author_name": data.get("author_name", ""),
                "author_url": data.get("author_url", ""),
                "thumbnail_url": data.get("thumbnail_url", ""),
                "checked_at": checked_at,
            }
    except urllib.error.HTTPError as exc:
        return {
            "verified": False,
            "http_status": int(exc.code),
            "video_id": vid,
            "watch_url": watch_url,
            "short_url": f"https://youtu.be/{vid}",
            "note": (
                "Video is Private, Draft, Unlisted with embed disabled, or not yet publicly available."
                if exc.code in (401, 403, 404)
                else f"HTTP {exc.code}"
            ),
            "checked_at": checked_at,
        }
    except Exception as exc:
        return {
            "verified": False,
            "http_status": 0,
            "video_id": vid,
            "watch_url": watch_url,
            "error": str(exc),
            "checked_at": checked_at,
        }
