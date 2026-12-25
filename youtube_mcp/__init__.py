"""Roshi's YouTube MCP — 100% Local-First Multi-User & Multi-Channel YouTube Studio MCP.

Dual-transport local-first YouTube integration combining:
  1. Official YouTube Data API v3 + YouTube Analytics API v2 (DPAPI-encrypted per-user &
     per-Brand-Account OAuth2 credentials, resumable chunked uploads, thumbnails, playlists,
     captions, comments/moderation, analytics reports, and daily quota ledger).
  2. TWiN's Bridge MV3 live browser automation (`studio.youtube.com` / `youtube.com`) for
     zero-GCP setup, multi-profile Google switching, Brand Account channel switching,
     YouTube Studio uploads, comment moderation, and automatic `oEmbed 200 OK` post-publish
     verification.
  3. Offline Google Takeout YouTube importer into a local SHA-256 SQLite FTS5 vault.
"""

from __future__ import annotations

__version__ = "0.1.0"
SERVICE_ID = "roshi-youtube-mcp"
SERVICE_NAME = "Roshi's YouTube MCP"
CANONICAL_HOSTNAME = "roshi.youtube.local"
CANONICAL_URL = f"https://{CANONICAL_HOSTNAME}"
DEFAULT_DASHBOARD_PORT = 8812
DEFAULT_MCP_HTTP_PORT = 8912

SUPPORTED_SURFACES: tuple[str, ...] = (
    "channels",
    "videos",
    "uploads",
    "comments",
    "playlists",
    "analytics",
    "captions",
    "subscriptions",
    "studio",
)

SURFACE_META: dict[str, dict[str, str]] = {
    "channels": {
        "label": "Channels & Brand Accounts",
        "web_url": "https://www.youtube.com/channel_switcher",
        "domain": "youtube.com",
        "accent": "#d4a853",
    },
    "videos": {
        "label": "Videos & Shorts",
        "web_url": "https://studio.youtube.com/",
        "domain": "studio.youtube.com",
        "accent": "#38bdf8",
    },
    "uploads": {
        "label": "Video Uploader",
        "web_url": "https://studio.youtube.com/",
        "domain": "studio.youtube.com",
        "accent": "#f87171",
    },
    "comments": {
        "label": "Comments & Moderation",
        "web_url": "https://studio.youtube.com/",
        "domain": "studio.youtube.com",
        "accent": "#38bdf8",
    },
    "playlists": {
        "label": "Playlists & Series",
        "web_url": "https://studio.youtube.com/",
        "domain": "studio.youtube.com",
        "accent": "#d4a853",
    },
    "analytics": {
        "label": "Channel & Video Analytics",
        "web_url": "https://studio.youtube.com/",
        "domain": "studio.youtube.com",
        "accent": "#34d399",
    },
    "captions": {
        "label": "Captions & Transcripts",
        "web_url": "https://studio.youtube.com/",
        "domain": "studio.youtube.com",
        "accent": "#38bdf8",
    },
    "subscriptions": {
        "label": "Subscriptions & Feed",
        "web_url": "https://www.youtube.com/feed/subscriptions",
        "domain": "youtube.com",
        "accent": "#f59e0b",
    },
    "studio": {
        "label": "YouTube Studio Dashboard",
        "web_url": "https://studio.youtube.com/",
        "domain": "studio.youtube.com",
        "accent": "#d4a853",
    },
}

# Official YouTube Data API v3 quota unit costs (per-call estimates against 10,000/day default)
YOUTUBE_API_QUOTA_COSTS: dict[str, int] = {
    "channels.list": 1,
    "videos.list": 1,
    "videos.insert": 1600,
    "videos.update": 50,
    "videos.delete": 50,
    "thumbnails.set": 50,
    "playlists.list": 1,
    "playlists.insert": 50,
    "playlists.update": 50,
    "playlists.delete": 50,
    "playlistItems.list": 1,
    "playlistItems.insert": 50,
    "playlistItems.delete": 50,
    "commentThreads.list": 1,
    "commentThreads.insert": 50,
    "comments.list": 1,
    "comments.insert": 50,
    "comments.update": 50,
    "comments.setModerationStatus": 50,
    "comments.delete": 50,
    "captions.list": 50,
    "captions.insert": 400,
    "captions.update": 450,
    "captions.download": 200,
    "subscriptions.list": 1,
    "search.list": 100,
    "analytics.reports.query": 1,
}
