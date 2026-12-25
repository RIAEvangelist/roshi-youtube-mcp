"""Roshi's YouTube MCP — FastMCP Server (stdio & Streamable HTTP).

100% local-first multi-user & multi-channel YouTube MCP combining:
  - Official YouTube Data API v3 + YouTube Analytics API v2 (DPAPI-encrypted OAuth2)
  - TWiN's Bridge MV3 live YouTube Studio automation (`studio.youtube.com`)
  - Resumable video & Shorts uploads, `<2 MB` thumbnail preparation, playlists, captions,
    `oEmbed 200 OK` post-publish verification, comment sync/replies/moderation, analytics,
    daily quota governance, recurring multi-channel cadence scheduling, offline Google Takeout
    import, SHA-256 SQLite FTS5 vault, and Studio Dashboard (`https://roshi.youtube.local/`).
"""

from __future__ import annotations

import json
import sys
from typing import Any

try:
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:  # pragma: no cover - mcp 1.x fallback
    from mcp.server.fastmcp import FastMCP

from . import CANONICAL_URL, DEFAULT_DASHBOARD_PORT, SERVICE_ID, SERVICE_NAME, SUPPORTED_SURFACES, __version__
from .cadence import plan_and_enqueue_cadence
from .config import get_service_root
from .desktop_app import open_dashboard_window
from .hosting import disable_intranet, enable_intranet, get_hosting_status, rotate_token
from .importers import import_youtube_takeout
from .live_browser import YouTubeBrowserController, get_browser_diagnostics
from .media import prepare_thumbnail, validate_video_package, verify_video_oembed
from .policy import load_policy, save_policy
from .process_identity import apply_current_process_identity
from .roshi_ecosystem import (
    ensure_service_started_via_server_manager,
    get_ecosystem_status,
    register_with_server_manager,
)
from .subtitles import prepare_multilingual_video_package
from .vault import YouTubeVault
from .youtube_api import (
    YouTubeApiClient,
    build_oauth_authorize_url,
    exchange_oauth_code,
    store_api_credentials,
    store_oauth_client,
)

mcp = FastMCP(
    name=SERVICE_ID,
    instructions=(
        "Roshi's YouTube MCP — 100% local-first multi-user & multi-channel YouTube Studio MCP. "
        "Supports multiple Google users and multiple YouTube channels / Brand Accounts via BOTH "
        "Official YouTube Data/Analytics API (DPAPI-encrypted OAuth2) AND TWiN's Bridge MV3 live "
        "browser automation (`studio.youtube.com`). Handles resumable video & Shorts uploads, "
        "<=2 MB custom thumbnails, playlists, captions, oEmbed 200 OK post-publish verification, "
        "comment sync/replies/moderation, analytics, daily quota tracking, series cadences, and "
        "offline Google Takeout import into a local SHA-256 SQLite FTS5 vault. "
        "ALWAYS preview outbound uploads, playlist edits, comment replies/moderation, or cadence "
        "enqueues with dry_run=True first and confirm exact account, channel, title, privacy, "
        "media paths, and copy with the user before passing dry_run=False, confirm=True. "
        "Never leak OAuth tokens, client secrets, API keys, or Google session cookies."
    ),
)

_VAULT = YouTubeVault()
_BROWSER = YouTubeBrowserController(vault=_VAULT)
_API = YouTubeApiClient(vault=_VAULT)


def _json(data: Any) -> str:
    return json.dumps(data, indent=2, default=str)


def _resolve_transport(transport: str, account_id: str) -> str:
    t = str(transport or "auto").strip().lower()
    if t in ("api", "bridge"):
        return t
    if account_id and _API.has_credentials(account_id):
        return "api"
    return "bridge"


# ── Diagnostics, Multi-User Accounts & Multi-Channel Management ─────────────

@mcp.tool()
def youtube_doctor() -> str:
    """Inspect Roshi's YouTube MCP health, TWiN's Bridge status, vault stats, daily API quota, policy, and ecosystem."""
    return _json(
        {
            "service_id": SERVICE_ID,
            "service_name": SERVICE_NAME,
            "version": __version__,
            "canonical_url": f"{CANONICAL_URL}/",
            "supported_surfaces": list(SUPPORTED_SURFACES),
            "storage_root": str(get_service_root()),
            "vault": _VAULT.get_stats(),
            "hosting": get_hosting_status(),
            "browser": get_browser_diagnostics(),
            "ecosystem": get_ecosystem_status(),
            "policy": load_policy().to_dict(),
        }
    )


@mcp.tool()
def list_accounts() -> str:
    """List all connected Google user accounts (TWiN's Bridge browser profiles, OAuth2 API accounts, Takeout archives)."""
    return _json({"accounts": _VAULT.list_accounts()})


@mcp.tool()
def list_channels(account_id: str | None = None) -> str:
    """List all discovered YouTube channels & Brand Accounts (optionally filtered to one Google `account_id`)."""
    return _json({"channels": _VAULT.list_channels(account_id=account_id)})


@mcp.tool()
def manage_channel_registry(
    action: str = "list",
    channel_id: str = "",
    account_id: str = "",
    title: str = "",
    handle: str = "",
    channel_type: str = "personal",
    global_default: bool = True,
) -> str:
    """Manage multi-user / multi-channel mappings (`list` | `register` | `set_default_channel` | `set_default_account`)."""
    act = str(action or "list").strip().lower()
    if act == "register":
        ch = _VAULT.upsert_channel(
            channel_id=channel_id,
            account_id=account_id,
            title=title or channel_id,
            handle=handle,
            channel_type=channel_type,
        )
        return _json({"status": "registered", "channel": ch})
    if act == "set_default_channel":
        return _json({"status": "updated", "channel": _VAULT.set_default_channel(channel_id, global_default=global_default)})
    if act == "set_default_account":
        return _json({"status": "updated", "account": _VAULT.set_default_account(account_id)})
    return _json({"accounts": _VAULT.list_accounts(), "channels": _VAULT.list_channels(account_id=account_id or None)})


# ── Authentication: TWiN's Bridge + Official YouTube Data/Analytics OAuth2 ──

@mcp.tool()
def connect_youtube_browser(
    browser_id: str | None = None,
    profile_directory: str | None = None,
    account_hint: str | None = None,
    discover_channels: bool = True,
) -> str:
    """Connect a signed-in Google/YouTube Chrome/Edge profile via TWiN's Bridge MV3 and discover all channels & Brand Accounts."""
    return _json(
        _BROWSER.connect_session(
            browser_id=browser_id,
            profile_directory=profile_directory,
            account_hint=account_hint,
            discover_channels=discover_channels,
        )
    )


@mcp.tool()
def configure_youtube_oauth(
    action: str = "authorize_url",
    account_id: str = "",
    client_id: str = "",
    client_secret: str = "",
    client_secrets_json_path: str = "",
    login_hint: str = "",
    code: str = "",
    redirect_uri: str = "http://127.0.0.1:8899/oauth2callback",
    email: str = "",
    display_name: str = "",
) -> str:
    """Configure Official YouTube Data/Analytics OAuth2 (`store_client` | `authorize_url` | `exchange_code`)."""
    act = str(action or "authorize_url").strip().lower()
    if act == "store_client":
        return _json(
            store_oauth_client(
                client_id=client_id,
                client_secret=client_secret,
                client_secrets_json_path=client_secrets_json_path,
                redirect_uri=redirect_uri,
                config_dir=_VAULT.config_dir,
            )
        )
    if act == "exchange_code":
        return _json(
            exchange_oauth_code(
                account_id=account_id,
                code=code,
                redirect_uri=redirect_uri,
                email=email,
                display_name=display_name,
                vault=_VAULT,
            )
        )
    return _json(
        build_oauth_authorize_url(
            account_id=account_id or "default",
            login_hint=login_hint,
            redirect_uri=redirect_uri,
            config_dir=_VAULT.config_dir,
        )
    )


@mcp.tool()
def store_youtube_api_credentials(
    account_id: str,
    access_token: str = "",
    refresh_token: str = "",
    api_key: str = "",
    client_id: str = "",
    client_secret: str = "",
    email: str = "",
    display_name: str = "",
) -> str:
    """Encrypt (DPAPI/PBKDF2) and store YouTube Data/Analytics OAuth2 tokens or API key for an account."""
    return _json(
        store_api_credentials(
            account_id=account_id,
            access_token=access_token,
            refresh_token=refresh_token,
            api_key=api_key,
            client_id=client_id,
            client_secret=client_secret,
            email=email,
            display_name=display_name,
            vault=_VAULT,
        )
    )


# ── Data Sync, Vault Queries, Analytics & Quota ─────────────────────────────

@mcp.tool()
def sync_youtube_data(
    surface: str = "videos",
    account_id: str = "",
    channel_id: str = "",
    video_id: str = "",
    transport: str = "auto",
    limit: int = 25,
    browser_id: str | None = None,
    profile_directory: str | None = None,
) -> str:
    """Sync YouTube channels, videos, comments, or playlists via Official API v3 or TWiN's Bridge into the local SHA-256 FTS5 vault."""
    ch = _VAULT.resolve_channel(channel_id=channel_id or None, account_id=account_id or None)
    eff_acc = account_id or (ch["account_id"] if ch else "")
    eff_cid = ch["channel_id"] if ch else channel_id
    mode = _resolve_transport(transport, eff_acc)
    if mode == "api":
        if surface == "channels":
            return _json(_API.sync_my_channels(eff_acc))
        if surface == "comments":
            return _json(_API.sync_comments(account_id=eff_acc, channel_id=eff_cid, video_id=video_id, limit=limit))
        if surface == "playlists":
            return _json(_API.sync_playlists(account_id=eff_acc, channel_id=eff_cid, limit=limit))
        return _json(_API.sync_channel_videos(account_id=eff_acc, channel_id=eff_cid, limit=limit))
    return _json(
        _BROWSER.sync_surface(
            surface=surface,
            channel_id=eff_cid,
            account_id=eff_acc,
            limit=limit,
            browser_id=browser_id,
            profile_directory=profile_directory,
        )
    )


@mcp.tool()
def search_youtube_vault(
    query: str,
    channel_id: str | None = None,
    item_type: str | None = None,
    limit: int = 30,
) -> str:
    """Full-text FTS5 search across locally vaulted YouTube videos, comments, playlists, captions, channels, and drafts."""
    return _json({"query": query, "results": _VAULT.search(query, channel_id=channel_id, item_type=item_type, limit=limit)})


@mcp.tool()
def list_videos(
    channel_id: str | None = None,
    account_id: str | None = None,
    privacy_status: str | None = None,
    limit: int = 50,
) -> str:
    """List vaulted YouTube videos & Shorts (filterable by channel, user account, or privacy status)."""
    return _json({"videos": _VAULT.list_videos(channel_id=channel_id, account_id=account_id, privacy_status=privacy_status, limit=limit)})


@mcp.tool()
def list_comments(
    channel_id: str | None = None,
    video_id: str | None = None,
    author: str | None = None,
    moderation_status: str | None = None,
    unanswered_only: bool = False,
    limit: int = 50,
) -> str:
    """List vaulted YouTube comments across channels or for a specific video (supports `unanswered_only=True`)."""
    return _json(
        {
            "comments": _VAULT.list_comments(
                channel_id=channel_id,
                video_id=video_id,
                author=author,
                moderation_status=moderation_status,
                unanswered_only=unanswered_only,
                limit=limit,
            )
        }
    )


@mcp.tool()
def list_playlists(channel_id: str | None = None, account_id: str | None = None, limit: int = 50) -> str:
    """List vaulted YouTube playlists."""
    return _json({"playlists": _VAULT.list_playlists(channel_id=channel_id, account_id=account_id, limit=limit)})


@mcp.tool()
def get_analytics_and_quota(
    action: str = "summary",
    account_id: str = "",
    channel_id: str = "",
    video_id: str = "",
    start_date: str = "",
    end_date: str = "",
    dimensions: str = "",
) -> str:
    """Inspect cached analytics + daily API quota (`summary` | `query_api` via YouTube Analytics API v2)."""
    if str(action).strip().lower() == "query_api":
        ch = _VAULT.resolve_channel(channel_id=channel_id or None, account_id=account_id or None)
        eff_acc = account_id or (ch["account_id"] if ch else "")
        return _json(
            _API.query_analytics(
                account_id=eff_acc,
                channel_id=ch["channel_id"] if ch else channel_id,
                start_date=start_date,
                end_date=end_date,
                dimensions=dimensions,
                video_id=video_id,
            )
        )
    return _json(
        {
            "quota_today": _VAULT.get_quota_summary(account_id=account_id or None),
            "snapshots": _VAULT.list_analytics_snapshots(channel_id=channel_id or None, video_id=video_id or None, limit=30),
        }
    )


# ── Dry-Run-Gated Video Uploads, Thumbnails, Playlists & oEmbed Guard ───────

@mcp.tool()
def upload_youtube_video(
    video_path: str,
    title: str,
    description: str = "",
    account_id: str = "",
    channel_id: str = "",
    thumbnail_path: str = "",
    auto_compress_thumbnail: bool = True,
    playlist_id_or_title: str = "",
    tags: list[str] | None = None,
    category_id: str = "28",
    privacy_status: str = "private",
    publish_at: str = "",
    made_for_kids: bool = False,
    verify_oembed: bool = True,
    transport: str = "auto",
    dry_run: bool = True,
    confirm: bool = False,
) -> str:
    """Upload a video or Short to a target YouTube channel (Official Resumable API v3 or TWiN's Bridge Studio). ALWAYS defaults to dry_run=True preview."""
    ch = _VAULT.resolve_channel(channel_id=channel_id or None, account_id=account_id or None, for_write=not dry_run)
    eff_acc = account_id or (ch["account_id"] if ch else "")
    eff_cid = ch["channel_id"] if ch else channel_id
    mode = _resolve_transport(transport, eff_acc)
    if mode == "api":
        return _json(
            _API.upload_video(
                account_id=eff_acc,
                video_path=video_path,
                title=title,
                description=description,
                channel_id=eff_cid,
                thumbnail_path=thumbnail_path,
                auto_compress_thumbnail=auto_compress_thumbnail,
                playlist_id=playlist_id_or_title,
                tags=tags,
                category_id=category_id,
                privacy_status=privacy_status,
                publish_at=publish_at,
                made_for_kids=made_for_kids,
                verify_oembed=verify_oembed,
                dry_run=dry_run,
                confirm=confirm,
            )
        )
    return _json(
        _BROWSER.upload_video_studio(
            video_path=video_path,
            title=title,
            description=description,
            channel_id=eff_cid,
            account_id=eff_acc,
            thumbnail_path=thumbnail_path,
            auto_compress_thumbnail=auto_compress_thumbnail,
            playlist_title=playlist_id_or_title,
            privacy_status=privacy_status,
            publish_at=publish_at,
            made_for_kids=made_for_kids,
            verify_oembed=verify_oembed,
            dry_run=dry_run,
            confirm=confirm,
        )
    )


@mcp.tool()
def prepare_youtube_thumbnail(source_path: str, output_path: str = "") -> str:
    """Ensure a custom thumbnail is <= 2 MB JPEG/PNG (auto-resizing to 1280x720 and compressing if oversized)."""
    return _json(prepare_thumbnail(source_path, output_path=output_path))


@mcp.tool()
def verify_youtube_oembed(video_id_or_url: str) -> str:
    """Verify via YouTube's public oEmbed endpoint (HTTP 200) that a video is truly live & Public (not stuck in Draft)."""
    res = verify_video_oembed(video_id_or_url)
    existing = _VAULT.get_video(res["video_id"]) if res.get("video_id") else None
    if existing:
        _VAULT.upsert_video(
            video_id=existing["video_id"],
            title=existing["title"],
            channel_id=existing["channel_id"],
            account_id=existing["account_id"],
            oembed_verified=bool(res.get("verified")),
            oembed_checked_at=res.get("checked_at", ""),
        )
    return _json(res)


@mcp.tool()
def manage_playlist(
    action: str = "list",
    account_id: str = "",
    channel_id: str = "",
    playlist_id: str = "",
    video_id: str = "",
    title: str = "",
    description: str = "",
    privacy_status: str = "public",
    dry_run: bool = True,
    confirm: bool = False,
) -> str:
    """List, create, or add videos to a YouTube playlist (`list` | `create` | `add_video`; mutations dry_run=True first)."""
    act = str(action or "list").strip().lower()
    ch = _VAULT.resolve_channel(channel_id=channel_id or None, account_id=account_id or None)
    eff_acc = account_id or (ch["account_id"] if ch else "")
    eff_cid = ch["channel_id"] if ch else channel_id
    if act == "create":
        return _json(
            _API.create_playlist(
                account_id=eff_acc,
                title=title,
                description=description,
                privacy_status=privacy_status,
                channel_id=eff_cid,
                dry_run=dry_run,
                confirm=confirm,
            )
        )
    if act == "add_video":
        return _json(
            _API.add_video_to_playlist(
                account_id=eff_acc,
                playlist_id=playlist_id,
                video_id=video_id,
                channel_id=eff_cid,
                dry_run=dry_run,
                confirm=confirm,
            )
        )
    return _json({"playlists": _VAULT.list_playlists(channel_id=eff_cid or None, account_id=eff_acc or None)})


# ── Multilingual Localizations & Captions (.srt / .vtt) ────────────────────

@mcp.tool()
def update_youtube_localizations(
    localizations: dict[str, dict[str, Any]],
    video_id: str = "",
    playlist_id: str = "",
    default_language: str = "",
    default_audio_language: str = "",
    account_id: str = "",
    channel_id: str = "",
    transport: str = "auto",
    dry_run: bool = True,
    confirm: bool = False,
) -> str:
    """Update localized YouTube titles, descriptions & chapters for a video or playlist (Official API v3 or TWiN's Bridge Studio; dry_run=True default)."""
    ch = _VAULT.resolve_channel(channel_id=channel_id or None, account_id=account_id or None, for_write=not dry_run)
    eff_acc = account_id or (ch["account_id"] if ch else "")
    eff_cid = ch["channel_id"] if ch else channel_id
    if playlist_id and not video_id:
        return _json(
            _API.update_playlist_localizations(
                account_id=eff_acc,
                playlist_id=playlist_id,
                localizations=localizations,
                default_language=default_language,
                channel_id=eff_cid,
                dry_run=dry_run,
                confirm=confirm,
            )
        )
    mode = _resolve_transport(transport, eff_acc)
    if mode == "bridge":
        return _json(
            _BROWSER.update_localizations_studio(
                video_id=video_id,
                localizations=localizations,
                channel_id=eff_cid,
                account_id=eff_acc,
                dry_run=dry_run,
                confirm=confirm,
            )
        )
    return _json(
        _API.update_video_localizations(
            account_id=eff_acc,
            video_id=video_id,
            localizations=localizations,
            default_language=default_language,
            default_audio_language=default_audio_language,
            channel_id=eff_cid,
            dry_run=dry_run,
            confirm=confirm,
        )
    )


@mcp.tool()
def upload_youtube_captions(
    video_id: str,
    language: str,
    caption_path: str = "",
    caption_content: str = "",
    name: str = "",
    is_draft: bool = False,
    caption_id: str = "",
    account_id: str = "",
    channel_id: str = "",
    transport: str = "auto",
    dry_run: bool = True,
    confirm: bool = False,
) -> str:
    """Upload or update `.srt`/`.vtt` captions on a YouTube video (Official API v3 `captions.insert`/`captions.update` or TWiN's Bridge Studio; dry_run=True default)."""
    ch = _VAULT.resolve_channel(channel_id=channel_id or None, account_id=account_id or None, for_write=not dry_run)
    eff_acc = account_id or (ch["account_id"] if ch else "")
    eff_cid = ch["channel_id"] if ch else channel_id
    mode = _resolve_transport(transport, eff_acc)
    if mode == "bridge" and not caption_id:
        return _json(
            _BROWSER.upload_captions_studio(
                video_id=video_id,
                language=language,
                caption_path=caption_path,
                caption_content=caption_content,
                name=name,
                channel_id=eff_cid,
                account_id=eff_acc,
                dry_run=dry_run,
                confirm=confirm,
            )
        )
    if caption_id:
        return _json(
            _API.update_caption(
                account_id=eff_acc,
                caption_id=caption_id,
                video_id=video_id,
                language=language,
                caption_path=caption_path,
                caption_content=caption_content,
                name=name,
                is_draft=is_draft,
                channel_id=eff_cid,
                dry_run=dry_run,
                confirm=confirm,
            )
        )
    return _json(
        _API.insert_caption(
            account_id=eff_acc,
            video_id=video_id,
            language=language,
            caption_path=caption_path,
            caption_content=caption_content,
            name=name,
            is_draft=is_draft,
            channel_id=eff_cid,
            dry_run=dry_run,
            confirm=confirm,
        )
    )


@mcp.tool()
def list_youtube_captions(
    video_id: str,
    account_id: str = "",
    channel_id: str = "",
    sync_from_api: bool = False,
    download_caption_id: str = "",
    tfmt: str = "srt",
    tlang: str = "",
    output_path: str = "",
) -> str:
    """List vaulted or live API caption tracks for a video, or download a specific caption track (`captions.download`)."""
    ch = _VAULT.resolve_channel(channel_id=channel_id or None, account_id=account_id or None)
    eff_acc = account_id or (ch["account_id"] if ch else "")
    eff_cid = ch["channel_id"] if ch else channel_id
    if download_caption_id:
        return _json(
            _API.download_caption(
                account_id=eff_acc,
                caption_id=download_caption_id,
                tfmt=tfmt,
                tlang=tlang,
                video_id=video_id,
                channel_id=eff_cid,
                output_path=output_path,
            )
        )
    if sync_from_api:
        return _json(_API.list_captions(account_id=eff_acc, video_id=video_id, channel_id=eff_cid))
    return _json(
        {
            "video_id": video_id,
            "captions": _VAULT.list_captions(video_id=video_id, channel_id=eff_cid or None),
            "localizations": _VAULT.list_localizations(resource_type="video", resource_id=video_id),
        }
    )


@mcp.tool()
def prepare_youtube_multilingual_pack(
    video_id: str = "",
    localizations: dict[str, dict[str, Any]] | None = None,
    captions: dict[str, Any] | None = None,
    script_sections: list[dict[str, Any]] | None = None,
    script_text: str = "",
    default_language: str = "en",
    default_audio_language: str = "en",
    required_brands: list[str] | None = None,
    output_dir: str = "",
    apply: bool = False,
    replace_existing_captions: bool = False,
    account_id: str = "",
    channel_id: str = "",
    transport: str = "auto",
    dry_run: bool = True,
    confirm: bool = False,
) -> str:
    """Build & validate a 10-locale YouTube localization + `.srt`/`.vtt` translation pack (optionally apply via API/Studio; dry_run=True default)."""
    if not apply:
        return _json(
            prepare_multilingual_video_package(
                video_id=video_id,
                localizations=localizations,
                captions=captions,
                script_sections=script_sections,
                script_text=script_text,
                default_language=default_language,
                required_brands=required_brands or (),
                output_dir=output_dir or None,
            )
        )
    ch = _VAULT.resolve_channel(channel_id=channel_id or None, account_id=account_id or None, for_write=not dry_run)
    eff_acc = account_id or (ch["account_id"] if ch else "")
    eff_cid = ch["channel_id"] if ch else channel_id
    mode = _resolve_transport(transport, eff_acc)
    if mode == "bridge":
        pack = prepare_multilingual_video_package(
            video_id=video_id,
            localizations=localizations,
            captions=captions,
            script_sections=script_sections,
            script_text=script_text,
            default_language=default_language,
            required_brands=required_brands or (),
            output_dir=output_dir or None,
        )
        if not pack["validation"]["valid"] or dry_run:
            return _json(
                {
                    "status": "dry_run_preview" if pack["validation"]["valid"] else "validation_failed",
                    "transport": "twin_bridge_studio",
                    "package": pack,
                }
            )
        loc_res = (
            _BROWSER.update_localizations_studio(
                video_id=video_id,
                localizations=pack["localizations"],
                channel_id=eff_cid,
                account_id=eff_acc,
                dry_run=dry_run,
                confirm=confirm,
            )
            if pack["localizations"]
            else None
        )
        cap_res = {
            lang: _BROWSER.upload_captions_studio(
                video_id=video_id,
                language=lang,
                caption_content=cinfo["srt"],
                name=cinfo["name"],
                channel_id=eff_cid,
                account_id=eff_acc,
                dry_run=dry_run,
                confirm=confirm,
            )
            for lang, cinfo in pack["captions"].items()
        }
        return _json({"status": "applied_studio", "video_id": video_id, "localizations": loc_res, "captions": cap_res})
    return _json(
        _API.apply_youtube_translations(
            account_id=eff_acc,
            video_id=video_id,
            localizations=localizations,
            captions=captions,
            default_language=default_language,
            default_audio_language=default_audio_language,
            channel_id=eff_cid,
            replace_existing_captions=replace_existing_captions,
            dry_run=dry_run,
            confirm=confirm,
        )
    )


# ── Dry-Run-Gated Comment Replies, Posts & Moderation ───────────────────────

@mcp.tool()
def reply_or_post_comment(
    text: str,
    account_id: str = "",
    channel_id: str = "",
    video_id: str = "",
    parent_comment_id: str = "",
    dry_run: bool = True,
    confirm: bool = False,
) -> str:
    """Post a top-level comment (pass `video_id`) or reply to a comment (pass `parent_comment_id`). Dry-run by default."""
    ch = _VAULT.resolve_channel(channel_id=channel_id or None, account_id=account_id or None, for_write=not dry_run)
    eff_acc = account_id or (ch["account_id"] if ch else "")
    eff_cid = ch["channel_id"] if ch else channel_id
    if parent_comment_id:
        return _json(
            _API.reply_to_comment(
                account_id=eff_acc,
                parent_comment_id=parent_comment_id,
                text=text,
                channel_id=eff_cid,
                dry_run=dry_run,
                confirm=confirm,
            )
        )
    return _json(
        _API.post_comment(
            account_id=eff_acc,
            video_id=video_id,
            text=text,
            channel_id=eff_cid,
            dry_run=dry_run,
            confirm=confirm,
        )
    )


@mcp.tool()
def moderate_comment(
    comment_id: str,
    action: str = "hold",
    account_id: str = "",
    channel_id: str = "",
    dry_run: bool = True,
    confirm: bool = False,
) -> str:
    """Moderate a comment (`hold` | `publish` | `reject` | `ban_author` | `delete`). Strictly dry_run=True by default."""
    ch = _VAULT.resolve_channel(channel_id=channel_id or None, account_id=account_id or None, for_write=not dry_run)
    eff_acc = account_id or (ch["account_id"] if ch else "")
    eff_cid = ch["channel_id"] if ch else channel_id
    return _json(
        _API.moderate_comment(
            account_id=eff_acc,
            comment_id=comment_id,
            action=action,
            channel_id=eff_cid,
            dry_run=dry_run,
            confirm=confirm,
        )
    )


# ── Cadence, Drafts, Watch Rules, Takeout Import, Export, Policy & Hosting ──

@mcp.tool()
def manage_cadence(
    action: str = "list",
    slug: str = "",
    name: str = "",
    description: str = "",
    account_id: str = "",
    channel_id: str = "",
    playlist_id: str = "",
    weekdays: list[str] | None = None,
    post_time_local: str = "09:30",
    timezone: str = "America/Chicago",
    episode_index: int = 1,
    episode_key: str = "",
    title: str = "",
    video_path: str = "",
    thumbnail_path: str = "",
    tags: list[str] | None = None,
    start_after_iso: str = "",
    dry_run: bool = True,
    confirm: bool = False,
) -> str:
    """Manage multi-channel recurring YouTube release cadences (`list` | `create_series` | `stage_episode` | `items` | `plan` | `enqueue`)."""
    act = str(action or "list").strip().lower()
    if act == "create_series":
        s = _VAULT.upsert_cadence_series(
            name=name or slug,
            slug=slug,
            description=description,
            account_id=account_id,
            channel_id=channel_id,
            playlist_id=playlist_id,
            timezone=timezone,
            weekdays=weekdays or ["tue", "thu"],
            post_time_local=post_time_local,
        )
        return _json({"status": "saved", "cadence": s})
    if act == "stage_episode":
        s = _VAULT.get_cadence_series(slug)
        if not s:
            raise ValueError(f"Cadence series {slug!r} not found.")
        it = _VAULT.upsert_cadence_item(
            cadence_id=s["cadence_id"],
            episode_index=episode_index,
            episode_key=episode_key or f"ep-{episode_index:02d}",
            title=title,
            description=description,
            video_path=video_path,
            thumbnail_path=thumbnail_path,
            tags=tags,
            playlist_id=playlist_id or s.get("playlist_id", ""),
        )
        return _json({"status": "staged", "item": it})
    if act == "items":
        s = _VAULT.get_cadence_series(slug)
        if not s:
            raise ValueError(f"Cadence series {slug!r} not found.")
        return _json({"cadence": s, "items": _VAULT.list_cadence_items(s["cadence_id"])})
    if act in ("plan", "enqueue"):
        return _json(
            plan_and_enqueue_cadence(
                _VAULT,
                slug=slug,
                start_after_iso=start_after_iso,
                dry_run=(True if act == "plan" else dry_run),
                confirm=confirm,
            )
        )
    return _json({"cadences": _VAULT.list_cadence_series(), "scheduled": _VAULT.list_scheduled_uploads(limit=100)})


@mcp.tool()
def manage_drafts(
    action: str = "list",
    draft_id: str = "",
    account_id: str = "",
    channel_id: str = "",
    kind: str = "video_upload",
    title: str = "",
    body: str = "",
    video_path: str = "",
    thumbnail_path: str = "",
    playlist_id: str = "",
    privacy_status: str = "private",
) -> str:
    """Save, list, or delete local YouTube video upload or comment drafts (`list` | `save` | `delete`)."""
    act = str(action or "list").strip().lower()
    if act == "save":
        return _json(
            {
                "status": "saved",
                "draft": _VAULT.save_draft(
                    draft_id=draft_id,
                    account_id=account_id,
                    channel_id=channel_id,
                    kind=kind,
                    title=title,
                    body=body,
                    video_path=video_path,
                    thumbnail_path=thumbnail_path,
                    playlist_id=playlist_id,
                    privacy_status=privacy_status,
                ),
            }
        )
    if act == "delete":
        return _json({"deleted": _VAULT.delete_draft(draft_id), "draft_id": draft_id})
    return _json({"drafts": _VAULT.list_drafts(channel_id=channel_id or None, kind=kind if kind != "all" else None)})


@mcp.tool()
def manage_watch_rules(
    action: str = "list",
    rule_id: str = "",
    name: str = "",
    surface: str = "comments",
    channel_id: str = "",
    account_id: str = "",
    keywords: list[str] | None = None,
    notify_agent_board: bool = True,
    notify_speech: bool = False,
    enabled: bool = True,
    cadence: bool | dict[str, Any] = False,
    auto_star: bool = False,
    conversation_id: str = "",
    limit: int = 50,
    force: bool = False,
) -> str:
    """Manage local watch rules for new YouTube comments or channel events (`list` | `upsert` | `toggle` | `delete` | `delta_probe`)."""
    act = str(action or "list").strip().lower()
    if act == "upsert":
        return _json(
            {
                "status": "saved",
                "rule": _VAULT.upsert_watch_rule(
                    rule_id=rule_id,
                    name=name or "YouTube Comment Watch",
                    surface=surface,
                    channel_id=channel_id,
                    account_id=account_id,
                    keywords=keywords,
                    notify_agent_board=notify_agent_board,
                    notify_speech=notify_speech,
                    enabled=enabled,
                    cadence=cadence,
                    auto_star=auto_star,
                    conversation_id=conversation_id or None,
                ),
            }
        )
    if act == "toggle" and rule_id:
        return _json({"updated": _VAULT.toggle_watch_rule(rule_id, enabled), "rule_id": rule_id})
    if act == "delete":
        return _json({"deleted": _VAULT.delete_watch_rule(rule_id), "rule_id": rule_id})
    if act == "delta_probe":
        return _json(
            _VAULT.delta_probe_vault(
                account_id=account_id or None,
                channel_id=channel_id or None,
                surface=surface if surface and surface != "all" else None,
                limit=limit,
                force=force,
            )
        )
    return _json({"rules": _VAULT.list_watch_rules()})


@mcp.tool()
def import_takeout_archive(source_path: str, account_id: str = "", channel_id: str = "") -> str:
    """Import an offline Google Takeout YouTube ZIP or folder (subscriptions, playlists, comments, watch history) into the vault."""
    return _json(import_youtube_takeout(source_path, vault=_VAULT, account_id=account_id, channel_id=channel_id))


@mcp.tool()
def export_youtube_archive(channel_id: str | None = None, label: str = "youtube-archive") -> str:
    """Export a SHA-256 verified YouTube archive bundle (`SUMMARY.md`, `vault.json`, `videos.csv`, `comments.csv`, `MANIFEST_SHA256.json`)."""
    return _json(_VAULT.export_archive_bundle(channel_id=channel_id, label=label))


@mcp.tool()
def manage_privacy_policy(
    action: str = "get",
    read_only_mode: bool | None = None,
    require_explicit_channel_for_writes: bool | None = None,
    daily_quota_budget: int | None = None,
    ignored_channel: str = "",
    ignored_account: str = "",
    ignored_keyword: str = "",
) -> str:
    """Inspect or update the local YouTube privacy/safety policy (blocked if CLI-locked via `roshi-youtube-cli policy lock`)."""
    pol = load_policy()
    if str(action or "get").strip().lower() == "update":
        if read_only_mode is not None:
            pol.read_only_mode = bool(read_only_mode)
        if require_explicit_channel_for_writes is not None:
            pol.require_explicit_channel_for_writes = bool(require_explicit_channel_for_writes)
        if daily_quota_budget is not None:
            pol.daily_quota_budget = int(daily_quota_budget)
        if ignored_channel.strip() and ignored_channel.strip() not in pol.ignored_channels:
            pol.ignored_channels.append(ignored_channel.strip())
        if ignored_account.strip() and ignored_account.strip() not in pol.ignored_accounts:
            pol.ignored_accounts.append(ignored_account.strip())
        if ignored_keyword.strip() and ignored_keyword.strip() not in pol.ignored_keywords:
            pol.ignored_keywords.append(ignored_keyword.strip())
        pol = save_policy(pol, from_cli=False)
    return _json(pol.to_dict())


@mcp.tool()
def manage_hosting(action: str = "status", port: int = DEFAULT_DASHBOARD_PORT) -> str:
    """Manage Local-Only / Intranet (LAN) hosting and Server Manager registration (`status` | `start` | `enable_intranet` | `disable_intranet` | `rotate_token`)."""
    act = str(action or "status").strip().lower()
    if act == "enable_intranet":
        return _json(enable_intranet(port=port))
    if act == "disable_intranet":
        return _json(disable_intranet(port=port))
    if act == "rotate_token":
        return _json(rotate_token(port=port))
    if act == "start":
        return _json(ensure_service_started_via_server_manager(port=port))
    register_with_server_manager(port=port)
    return _json(get_hosting_status(port=port))


@mcp.tool()
def open_dashboard(port: int = DEFAULT_DASHBOARD_PORT) -> str:
    """Start Roshi's YouTube Studio daemon if needed and open `https://roshi.youtube.local/` as a standalone desktop app window."""
    return _json(open_dashboard_window(port=port))


def main() -> int:
    apply_current_process_identity(SERVICE_ID, SERVICE_NAME)
    if "--http" in sys.argv:
        mcp.run(transport="streamable-http")
    else:
        mcp.run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
