---
name: roshi-youtube-mcp
description: 100% local multi-user & multi-channel YouTube MCP combining Official YouTube Data/Analytics API v3/v2 (DPAPI-encrypted OAuth2) and TWiN's Bridge MV3 (`studio.youtube.com`) — resumable video & Shorts uploads, <=2 MB custom thumbnails, playlists, captions, oEmbed 200 OK post-publish guard, comments & moderation, analytics, daily quota tracking, recurring series cadences, offline Google Takeout importer, SHA-256 SQLite FTS5 vault, and dry-run-safe Studio dashboard (`https://roshi.youtube.local/`). Use when uploading YouTube videos, managing multiple Google accounts or Brand Account channels, reading/replying/moderating comments, checking YouTube analytics/data, or opening YouTube Studio.
---

# Roshi's YouTube MCP (`roshi-youtube-mcp`)

100% local-first **multi-user & multi-channel** YouTube Studio MCP combining **Official YouTube Data API v3 + YouTube Analytics API v2** (DPAPI-encrypted OAuth2) with **TWiN's Bridge MV3** (`studio.youtube.com`) and an offline **Google Takeout Importer** — backed by a non-destructive **SHA-256 SQLite FTS5 vault** and local Studio dashboard at `https://roshi.youtube.local/`.

## 1. Quick Orientation & Multi-User / Multi-Channel Setup

- Run `youtube_doctor()` to inspect TWiN's Bridge status, vault stats, Pacific-day API quota budget, privacy policy, and Roshi ecosystem siblings.
- **Connect via TWiN's Bridge (zero GCP setup, multi-profile):**
  - `connect_youtube_browser(profile_directory="Profile 1", account_hint="user@example.com", discover_channels=True)` attaches cleanly to your signed-in Chrome/Edge profile and discovers both personal and **Brand Account** channels (`youtube.com/channel_switcher`).
- **Connect via Official YouTube Data/Analytics OAuth2 (best for resumable uploads, analytics & comments):**
  1. `configure_youtube_oauth(action="store_client", client_secrets_json_path="...")` (encrypted locally with DPAPI / PBKDF2).
  2. `configure_youtube_oauth(action="authorize_url", account_id="my_brand", login_hint="...")` — open the URL, pick the Google user & Brand Account channel, then call `configure_youtube_oauth(action="exchange_code", account_id="my_brand", code="...")`.
  3. Or call `store_youtube_api_credentials(account_id=..., access_token=..., refresh_token=...)`.
- **Inspect & switch users/channels:**
  - `list_accounts()` lists all connected Google users.
  - `list_channels(account_id=...)` lists all personal & Brand Account channels.
  - `manage_channel_registry(action="set_default_channel", channel_id="UC...")` sets your default channel.

## 2. Uploads, Thumbnails, Playlists & `oEmbed 200 OK` Verification

- **ALWAYS preview first (`dry_run=True`):**
  - `upload_youtube_video(video_path="...", title="...", description="0:00 Intro\n...", channel_id="UC...", thumbnail_path="...", playlist_id_or_title="...", privacy_status="public", dry_run=True)`
  - Validates video file, 100-char title, 5000-char description, chapter timestamps starting at `0:00`, tags budget, and `<= 2 MB` thumbnail limit (auto-resizes/compresses oversized thumbnails to 1280×720 JPEG via `prepare_youtube_thumbnail`).
  - Only pass `dry_run=False, confirm=True` after the user confirms the exact account, channel, title, privacy, and media files.
- **Post-publish Draft Guard:**
  - Call `verify_youtube_oembed(video_id_or_url)` (`HTTP 200`) to prove a Public video is genuinely live and not stuck in Studio Draft!
- **Playlists:** `manage_playlist(action="list"|"create"|"add_video", ...)` (dry-run gated for mutations).

## 3. Comments, Moderation, Data & Analytics

- **Sync & search:** `sync_youtube_data(surface="channels"|"videos"|"comments"|"playlists", channel_id=..., transport="auto"|"api"|"bridge")`, `list_comments(channel_id=..., video_id=..., unanswered_only=True)`, `search_youtube_vault(query="...")`.
- **Dry-run-gated comment replies & moderation:**
  - `reply_or_post_comment(text="...", parent_comment_id="...", channel_id="...", dry_run=True)`
  - `moderate_comment(comment_id="...", action="hold"|"publish"|"reject"|"ban_author"|"delete", dry_run=True)`
- **Analytics & Daily Quota:**
  - `get_analytics_and_quota(action="summary"|"query_api", channel_id=..., start_date=..., end_date=...)` tracks YouTube Analytics API v2 reports AND Pacific-day YouTube Data API v3 quota units (`videos.insert` = 1,600 units; Bridge Studio = 0 units).

## 4. Recurring Multi-Channel Cadences, Takeout Import & Hosting

- **Series Cadence Engine:** `manage_cadence(action="create_series"|"stage_episode"|"plan"|"enqueue", ...)` schedules recurring release slots across multiple channels with collision avoidance.
- **Offline Takeout Import & Export:** `import_takeout_archive(source_path="takeout.zip")` and `export_youtube_archive(channel_id=...)` (SHA-256 verified bundle).
- **Studio Dashboard & CLI:** `open_dashboard()` opens `https://roshi.youtube.local/` (local-only by default; opt-in Intranet LAN QR via `manage_hosting(action="enable_intranet")`). CLI: `roshi-youtube-cli doctor | accounts | channels | sync | upload | oembed | search | cadence | quota | policy lock | hosting open-dashboard`.
