"""Official YouTube Data API v3 & YouTube Analytics API v2 Client (Multi-User / Multi-Channel).

Features:
  - DPAPI / PBKDF2-HMAC encrypted per-account OAuth2 credentials stored strictly outside
    source repos under `<TWiN/Roshi-MCP>/youtube/state/tokens/`.
  - Shared OAuth desktop client config (`oauth_client.enc.json`) + per-account/per-Brand-Account
    token bundles (`<account_id>.enc.json`) with automatic `refresh_token` exchange.
  - Built-in YouTube Data API v3 daily quota ledger (`api_quota_usage` in `YouTubeVault`).
  - Resumable chunked video upload (`videos.insert` uploadType=resumable), custom `<2 MB`
    thumbnail upload (`thumbnails.set`), playlists, captions, comments/moderation, and
    YouTube Analytics API v2 reports (`views`, watch time, retention, subscribers, engagement).

SECURITY CONTRACT:
  - Never print, log, or return raw `access_token`, `refresh_token`, `client_secret`, or `api_key`.
  - All write mutations strictly enforce `YouTubePolicy.assert_mutation_allowed(dry_run, confirm)`.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import http.server
import json
import mimetypes
import secrets
import threading
import urllib.parse
from pathlib import Path
from typing import Any

import httpx

from . import YOUTUBE_API_QUOTA_COSTS
from .config import (
    GOOGLE_OAUTH_AUTH_URL,
    GOOGLE_OAUTH_TOKEN_URL,
    YOUTUBE_ANALYTICS_API_BASE,
    YOUTUBE_DATA_API_BASE,
    YOUTUBE_DEFAULT_SCOPES,
    YOUTUBE_UPLOAD_API_BASE,
    ensure_private_dir,
    get_default_config_dir,
    mask_secret,
)
from .crypto import read_encrypted_json, write_encrypted_json
from .media import (
    MAX_DESCRIPTION_CHARS,
    MAX_TITLE_CHARS,
    extract_video_id,
    parse_chapters,
    prepare_thumbnail,
    validate_video_package,
    verify_video_oembed,
)
from .policy import PolicyViolationError, load_policy
from .subtitles import (
    LANGUAGE_META,
    build_localized_description,
    cues_to_plain_text,
    normalize_language_code,
    parse_subtitles,
    prepare_multilingual_video_package,
)
from .vault import YouTubeVault


def _safe_slug(name: str) -> str:
    clean = "".join(c if c.isalnum() or c in ("-", "_", ".") else "_" for c in str(name or "").strip())
    return clean.strip("_") or "default"


def _tokens_dir(config_dir: Path | None = None) -> Path:
    return ensure_private_dir(Path(config_dir or get_default_config_dir()) / "tokens")


def _account_token_path(account_id: str, config_dir: Path | None = None) -> Path:
    return _tokens_dir(config_dir) / f"{_safe_slug(account_id)}.enc.json"


def _oauth_client_path(config_dir: Path | None = None) -> Path:
    return _tokens_dir(config_dir) / "_oauth_client.enc.json"


def store_oauth_client(
    *,
    client_id: str = "",
    client_secret: str = "",
    client_secrets_json_path: str = "",
    redirect_uri: str = "http://127.0.0.1:8899/oauth2callback",
    config_dir: Path | None = None,
) -> dict[str, Any]:
    """Encrypt and store a Google Cloud Desktop OAuth2 client config locally (zero secrets in repo)."""
    cid = str(client_id or "").strip()
    csec = str(client_secret or "").strip()
    if client_secrets_json_path:
        raw = json.loads(Path(client_secrets_json_path).expanduser().read_text(encoding="utf-8"))
        block = raw.get("installed") or raw.get("web") or raw
        cid = str(block.get("client_id") or cid).strip()
        csec = str(block.get("client_secret") or csec).strip()
    if not cid:
        raise ValueError("Provide either `client_id` + `client_secret` or `client_secrets_json_path`.")
    payload = {
        "client_id": cid,
        "client_secret": csec,
        "redirect_uri": redirect_uri,
        "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
    }
    write_encrypted_json(_oauth_client_path(config_dir), payload, config_dir=config_dir)
    return {
        "status": "stored",
        "client_id_preview": mask_secret(cid),
        "has_client_secret": bool(csec),
        "redirect_uri": redirect_uri,
    }


def load_oauth_client(config_dir: Path | None = None) -> dict[str, Any] | None:
    path = _oauth_client_path(config_dir)
    if not path.is_file():
        return None
    return read_encrypted_json(path, config_dir=config_dir)


def store_api_credentials(
    *,
    account_id: str,
    access_token: str = "",
    refresh_token: str = "",
    api_key: str = "",
    client_id: str = "",
    client_secret: str = "",
    email: str = "",
    display_name: str = "",
    expires_at: str = "",
    scopes: list[str] | None = None,
    vault: YouTubeVault | None = None,
    config_dir: Path | None = None,
) -> dict[str, Any]:
    """Encrypt and store YouTube Data/Analytics OAuth2 credentials (or read-only API key) for an account."""
    aid = str(account_id or "").strip()
    if not aid:
        raise ValueError("account_id is required")
    if not any([access_token.strip(), refresh_token.strip(), api_key.strip()]):
        raise ValueError("Provide at least one of access_token, refresh_token, or api_key.")
    cfg_dir = config_dir or (vault.config_dir if vault else get_default_config_dir())
    payload = {
        "account_id": aid,
        "access_token": access_token.strip(),
        "refresh_token": refresh_token.strip(),
        "api_key": api_key.strip(),
        "client_id": client_id.strip(),
        "client_secret": client_secret.strip(),
        "email": email.strip(),
        "display_name": display_name.strip(),
        "expires_at": expires_at.strip(),
        "scopes": list(scopes or YOUTUBE_DEFAULT_SCOPES),
        "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
    }
    write_encrypted_json(_account_token_path(aid, cfg_dir), payload, config_dir=cfg_dir)
    if vault is not None:
        vault.upsert_account(
            account_id=aid,
            auth_mode="youtube_api_oauth2" if (access_token or refresh_token) else "youtube_api_key",
            email=email,
            display_name=display_name or aid,
            status="connected",
            meta={
                "has_refresh_token": bool(refresh_token.strip()),
                "has_api_key": bool(api_key.strip()),
                "token_preview": mask_secret(access_token or api_key),
            },
        )
    return {
        "status": "stored",
        "account_id": aid,
        "email": email,
        "has_access_token": bool(access_token.strip()),
        "has_refresh_token": bool(refresh_token.strip()),
        "has_api_key": bool(api_key.strip()),
        "token_preview": mask_secret(access_token or refresh_token or api_key),
    }


def load_api_credentials(account_id: str, config_dir: Path | None = None) -> dict[str, Any] | None:
    path = _account_token_path(account_id, config_dir)
    if not path.is_file():
        return None
    return read_encrypted_json(path, config_dir=config_dir)


def build_oauth_authorize_url(
    *,
    account_id: str,
    login_hint: str = "",
    redirect_uri: str = "http://127.0.0.1:8899/oauth2callback",
    scopes: list[str] | None = None,
    config_dir: Path | None = None,
) -> dict[str, Any]:
    """Build a Google OAuth2 authorization URL (with Brand Account selector prompt) for a user/channel."""
    client = load_oauth_client(config_dir)
    if not client or not client.get("client_id"):
        raise RuntimeError(
            "OAuth client not configured yet. Call `store_youtube_oauth_client` with your Google Cloud "
            "Desktop OAuth client_id & client_secret (or client_secrets.json) first."
        )
    state = f"{_safe_slug(account_id)}:{secrets.token_urlsafe(16)}"
    params = {
        "client_id": client["client_id"],
        "redirect_uri": redirect_uri or client.get("redirect_uri") or "http://127.0.0.1:8899/oauth2callback",
        "response_type": "code",
        "scope": " ".join(scopes or YOUTUBE_DEFAULT_SCOPES),
        "access_type": "offline",
        "prompt": "consent select_account",
        "include_granted_scopes": "true",
        "state": state,
    }
    if login_hint:
        params["login_hint"] = login_hint
    url = f"{GOOGLE_OAUTH_AUTH_URL}?{urllib.parse.urlencode(params)}"
    return {
        "account_id": account_id,
        "authorize_url": url,
        "redirect_uri": params["redirect_uri"],
        "state": state,
        "note": (
            "Open authorize_url in your browser, pick the Google user AND the specific YouTube channel "
            "(or Brand Account) you want to authorize, then exchange the returned `code` via `exchange_oauth_code`."
        ),
    }


def exchange_oauth_code(
    *,
    account_id: str,
    code: str,
    redirect_uri: str = "http://127.0.0.1:8899/oauth2callback",
    email: str = "",
    display_name: str = "",
    vault: YouTubeVault | None = None,
    config_dir: Path | None = None,
) -> dict[str, Any]:
    """Exchange an OAuth2 authorization code for access + refresh tokens and store encrypted."""
    cfg_dir = config_dir or (vault.config_dir if vault else get_default_config_dir())
    client = load_oauth_client(cfg_dir)
    if not client or not client.get("client_id"):
        raise RuntimeError("OAuth client not configured.")
    resp = httpx.post(
        GOOGLE_OAUTH_TOKEN_URL,
        data={
            "code": code.strip(),
            "client_id": client["client_id"],
            "client_secret": client.get("client_secret", ""),
            "redirect_uri": redirect_uri or client.get("redirect_uri", ""),
            "grant_type": "authorization_code",
        },
        timeout=20.0,
    )
    resp.raise_for_status()
    tok = resp.json()
    expires_in = int(tok.get("expires_in") or 3500)
    expires_at = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=expires_in)).isoformat()
    return store_api_credentials(
        account_id=account_id,
        access_token=str(tok.get("access_token") or ""),
        refresh_token=str(tok.get("refresh_token") or ""),
        client_id=client["client_id"],
        client_secret=client.get("client_secret", ""),
        email=email,
        display_name=display_name,
        expires_at=expires_at,
        scopes=str(tok.get("scope") or "").split() or list(YOUTUBE_DEFAULT_SCOPES),
        vault=vault,
        config_dir=cfg_dir,
    )


class YouTubeApiClient:
    """Official YouTube Data API v3 + YouTube Analytics API v2 client backed by `YouTubeVault`."""

    def __init__(self, vault: YouTubeVault, *, config_dir: Path | None = None) -> None:
        self.vault = vault
        self.config_dir = config_dir or vault.config_dir

    def has_credentials(self, account_id: str) -> bool:
        return bool(account_id and _account_token_path(account_id, self.config_dir).is_file())

    def _get_auth_headers_and_params(self, account_id: str) -> tuple[dict[str, str], dict[str, str]]:
        creds = load_api_credentials(account_id, self.config_dir)
        if not creds:
            raise RuntimeError(
                f"No stored YouTube API credentials for account {account_id!r}. "
                "Use `store_youtube_api_credentials` or TWiN's Bridge (`connect_youtube_browser`)."
            )
        access_token = str(creds.get("access_token") or "").strip()
        refresh_token = str(creds.get("refresh_token") or "").strip()
        expires_at = str(creds.get("expires_at") or "").strip()

        needs_refresh = False
        if refresh_token and (not access_token or expires_at):
            if not access_token:
                needs_refresh = True
            else:
                try:
                    exp_dt = dt.datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
                    if exp_dt <= dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=90):
                        needs_refresh = True
                except Exception:
                    pass

        if needs_refresh and refresh_token:
            client = load_oauth_client(self.config_dir) or {}
            cid = str(creds.get("client_id") or client.get("client_id") or "").strip()
            csec = str(creds.get("client_secret") or client.get("client_secret") or "").strip()
            if cid:
                resp = httpx.post(
                    GOOGLE_OAUTH_TOKEN_URL,
                    data={
                        "client_id": cid,
                        "client_secret": csec,
                        "refresh_token": refresh_token,
                        "grant_type": "refresh_token",
                    },
                    timeout=20.0,
                )
                resp.raise_for_status()
                tok = resp.json()
                access_token = str(tok.get("access_token") or access_token).strip()
                expires_in = int(tok.get("expires_in") or 3500)
                creds["access_token"] = access_token
                creds["expires_at"] = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=expires_in)).isoformat()
                write_encrypted_json(_account_token_path(account_id, self.config_dir), creds, config_dir=self.config_dir)

        if access_token:
            return {"Authorization": f"Bearer {access_token}"}, {}
        api_key = str(creds.get("api_key") or "").strip()
        if api_key:
            return {}, {"key": api_key}
        raise RuntimeError(f"Stored credentials for {account_id!r} contain neither an OAuth token nor an API key.")

    def _check_and_record_quota(self, account_id: str, endpoint: str, *, channel_id: str = "") -> None:
        units = int(YOUTUBE_API_QUOTA_COSTS.get(endpoint, 1))
        summary = self.vault.get_quota_summary(account_id=account_id)
        if summary["remaining_units"] < units:
            raise PolicyViolationError(
                f"YouTube API daily quota budget exceeded for {account_id!r} "
                f"(used {summary['units_used']}/{summary['policy_budget']}, {endpoint} requires {units} units). "
                "Use TWiN's Bridge transport or adjust `daily_quota_budget`."
            )
        self.vault.record_quota_usage(account_id=account_id, endpoint=endpoint, units=units, channel_id=channel_id)

    def _request(
        self,
        method: str,
        url: str,
        *,
        account_id: str,
        quota_endpoint: str,
        channel_id: str = "",
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        self._check_and_record_quota(account_id, quota_endpoint, channel_id=channel_id)
        headers, auth_params = self._get_auth_headers_and_params(account_id)
        merged_params = {**auth_params, **(params or {})}
        resp = httpx.request(
            method,
            url,
            headers=headers,
            params=merged_params,
            json=json_body,
            timeout=timeout,
        )
        resp.raise_for_status()
        if not resp.content:
            return {"status": "ok"}
        return resp.json()

    # ── Discovery & Data Sync ───────────────────────────────────────────────

    def sync_my_channels(self, account_id: str) -> dict[str, Any]:
        """Fetch all YouTube channels accessible to this OAuth2 account and vault them."""
        data = self._request(
            "GET",
            f"{YOUTUBE_DATA_API_BASE}/channels",
            account_id=account_id,
            quota_endpoint="channels.list",
            params={"part": "snippet,contentDetails,statistics,brandingSettings", "mine": "true", "maxResults": 50},
        )
        items = data.get("items") or []
        saved: list[dict[str, Any]] = []
        for it in items:
            sn = it.get("snippet") or {}
            st = it.get("statistics") or {}
            cd = (it.get("contentDetails") or {}).get("relatedPlaylists") or {}
            ch = self.vault.upsert_channel(
                channel_id=str(it.get("id") or ""),
                account_id=account_id,
                title=str(sn.get("title") or ""),
                handle=str(sn.get("customUrl") or ""),
                custom_url=str(sn.get("customUrl") or ""),
                description=str(sn.get("description") or ""),
                country=str(sn.get("country") or ""),
                uploads_playlist_id=str(cd.get("uploads") or ""),
                subscriber_count=int(st.get("subscriberCount") or 0),
                video_count=int(st.get("videoCount") or 0),
                view_count=int(st.get("viewCount") or 0),
                meta={"source": "youtube_data_api_v3"},
            )
            saved.append(ch)
        self.vault.log_audit("sync_channels_api", surface="channels", account_id=account_id, summary=f"Synced {len(saved)} channels")
        return {"status": "ok", "account_id": account_id, "channel_count": len(saved), "channels": saved}

    def sync_channel_videos(
        self,
        *,
        account_id: str,
        channel_id: str = "",
        limit: int = 25,
    ) -> dict[str, Any]:
        """Sync recent videos for a channel via its uploads playlist + `videos.list` (2 quota units total!)."""
        ch = self.vault.resolve_channel(channel_id=channel_id or None, account_id=account_id)
        if not ch:
            res = self.sync_my_channels(account_id)
            if not res["channels"]:
                return {"status": "no_channels", "account_id": account_id, "videos": []}
            ch = res["channels"][0]

        uploads_pl = ch.get("uploads_playlist_id") or (
            "UU" + ch["channel_id"][2:] if ch["channel_id"].startswith("UC") else ""
        )
        if not uploads_pl:
            raise ValueError(f"Could not determine uploads playlist ID for channel {ch['channel_id']!r}")

        pl_data = self._request(
            "GET",
            f"{YOUTUBE_DATA_API_BASE}/playlistItems",
            account_id=account_id,
            quota_endpoint="playlistItems.list",
            channel_id=ch["channel_id"],
            params={"part": "contentDetails,snippet", "playlistId": uploads_pl, "maxResults": max(1, min(50, int(limit)))},
        )
        vids = [
            str((it.get("contentDetails") or {}).get("videoId") or "")
            for it in (pl_data.get("items") or [])
        ]
        vids = [v for v in vids if v]
        if not vids:
            return {"status": "ok", "channel_id": ch["channel_id"], "video_count": 0, "videos": []}

        v_data = self._request(
            "GET",
            f"{YOUTUBE_DATA_API_BASE}/videos",
            account_id=account_id,
            quota_endpoint="videos.list",
            channel_id=ch["channel_id"],
            params={"part": "snippet,contentDetails,status,statistics", "id": ",".join(vids)},
        )
        saved: list[dict[str, Any]] = []
        for it in v_data.get("items") or []:
            sn = it.get("snippet") or {}
            st = it.get("statistics") or {}
            status = it.get("status") or {}
            cd = it.get("contentDetails") or {}
            thumbs = sn.get("thumbnails") or {}
            thumb_url = str(
                (thumbs.get("maxres") or thumbs.get("high") or thumbs.get("default") or {}).get("url") or ""
            )
            desc = str(sn.get("description") or "")
            saved.append(
                self.vault.upsert_video(
                    video_id=str(it.get("id") or ""),
                    channel_id=str(sn.get("channelId") or ch["channel_id"]),
                    account_id=account_id,
                    title=str(sn.get("title") or ""),
                    description=desc,
                    privacy_status=str(status.get("privacyStatus") or "public"),
                    publish_at=str(status.get("publishAt") or ""),
                    published_at=str(sn.get("publishedAt") or ""),
                    duration_iso=str(cd.get("duration") or ""),
                    made_for_kids=bool(status.get("selfDeclaredMadeForKids", False)),
                    category_id=str(sn.get("categoryId") or "28"),
                    tags=list(sn.get("tags") or []),
                    chapters=parse_chapters(desc),
                    thumbnail_url=thumb_url,
                    view_count=int(st.get("viewCount") or 0),
                    like_count=int(st.get("likeCount") or 0),
                    comment_count=int(st.get("commentCount") or 0),
                    meta={"source": "youtube_data_api_v3"},
                )
            )
        return {"status": "ok", "channel_id": ch["channel_id"], "video_count": len(saved), "videos": saved}

    def sync_comments(
        self,
        *,
        account_id: str,
        video_id: str = "",
        channel_id: str = "",
        limit: int = 50,
    ) -> dict[str, Any]:
        """Sync comment threads for a specific video OR across all videos on a channel."""
        params: dict[str, Any] = {
            "part": "snippet,replies",
            "maxResults": max(1, min(100, int(limit))),
            "textFormat": "plainText",
        }
        if video_id:
            params["videoId"] = extract_video_id(video_id)
        elif channel_id:
            params["allThreadsRelatedToChannelId"] = channel_id
        else:
            ch = self.vault.resolve_channel(account_id=account_id)
            if not ch:
                raise ValueError("Provide `video_id` or `channel_id` (or sync channels first).")
            params["allThreadsRelatedToChannelId"] = ch["channel_id"]
            channel_id = ch["channel_id"]

        data = self._request(
            "GET",
            f"{YOUTUBE_DATA_API_BASE}/commentThreads",
            account_id=account_id,
            quota_endpoint="commentThreads.list",
            channel_id=channel_id,
            params=params,
        )
        saved: list[dict[str, Any]] = []
        for thread in data.get("items") or []:
            top = (thread.get("snippet") or {}).get("topLevelComment") or {}
            tsn = top.get("snippet") or {}
            vid = str((thread.get("snippet") or {}).get("videoId") or tsn.get("videoId") or video_id)
            cid = str(tsn.get("channelId") or channel_id)
            author_cid = str((tsn.get("authorChannelId") or {}).get("value") or "")
            replies_block = (thread.get("replies") or {}).get("comments") or []
            replied_by_owner = any(
                str(((r.get("snippet") or {}).get("authorChannelId") or {}).get("value") or "") == cid
                for r in replies_block
            )
            saved.append(
                self.vault.upsert_comment(
                    comment_id=str(top.get("id") or thread.get("id") or ""),
                    video_id=vid,
                    channel_id=cid,
                    account_id=account_id,
                    author_name=str(tsn.get("authorDisplayName") or ""),
                    author_channel_id=author_cid,
                    body=str(tsn.get("textOriginal") or tsn.get("textDisplay") or ""),
                    published_at=str(tsn.get("publishedAt") or ""),
                    like_count=int(tsn.get("likeCount") or 0),
                    reply_count=int((thread.get("snippet") or {}).get("totalReplyCount") or 0),
                    moderation_status=str(tsn.get("moderationStatus") or "published"),
                    is_channel_owner=bool(cid and author_cid == cid),
                    replied_by_owner=replied_by_owner,
                    meta={"source": "youtube_data_api_v3"},
                )
            )
            for rep in replies_block:
                rsn = rep.get("snippet") or {}
                r_author_cid = str((rsn.get("authorChannelId") or {}).get("value") or "")
                saved.append(
                    self.vault.upsert_comment(
                        comment_id=str(rep.get("id") or ""),
                        video_id=vid,
                        channel_id=cid,
                        account_id=account_id,
                        parent_comment_id=str(rsn.get("parentId") or top.get("id") or ""),
                        author_name=str(rsn.get("authorDisplayName") or ""),
                        author_channel_id=r_author_cid,
                        body=str(rsn.get("textOriginal") or rsn.get("textDisplay") or ""),
                        published_at=str(rsn.get("publishedAt") or ""),
                        like_count=int(rsn.get("likeCount") or 0),
                        moderation_status=str(rsn.get("moderationStatus") or "published"),
                        is_channel_owner=bool(cid and r_author_cid == cid),
                        meta={"source": "youtube_data_api_v3"},
                    )
                )
        return {"status": "ok", "comment_count": len(saved), "comments": saved}

    def sync_playlists(self, *, account_id: str, channel_id: str = "", limit: int = 50) -> dict[str, Any]:
        params: dict[str, Any] = {"part": "snippet,contentDetails,status", "maxResults": max(1, min(50, int(limit)))}
        if channel_id:
            params["channelId"] = channel_id
        else:
            params["mine"] = "true"
        data = self._request(
            "GET",
            f"{YOUTUBE_DATA_API_BASE}/playlists",
            account_id=account_id,
            quota_endpoint="playlists.list",
            channel_id=channel_id,
            params=params,
        )
        saved: list[dict[str, Any]] = []
        for it in data.get("items") or []:
            sn = it.get("snippet") or {}
            st = it.get("status") or {}
            cd = it.get("contentDetails") or {}
            saved.append(
                self.vault.upsert_playlist(
                    playlist_id=str(it.get("id") or ""),
                    channel_id=str(sn.get("channelId") or channel_id),
                    account_id=account_id,
                    title=str(sn.get("title") or ""),
                    description=str(sn.get("description") or ""),
                    privacy_status=str(st.get("privacyStatus") or "public"),
                    item_count=int(cd.get("itemCount") or 0),
                    meta={"source": "youtube_data_api_v3"},
                )
            )
        return {"status": "ok", "playlist_count": len(saved), "playlists": saved}

    def query_analytics(
        self,
        *,
        account_id: str,
        channel_id: str = "",
        start_date: str = "",
        end_date: str = "",
        metrics: str = "views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,subscribersGained,subscribersLost,likes,comments,shares",
        dimensions: str = "",
        video_id: str = "",
    ) -> dict[str, Any]:
        """Query YouTube Analytics API v2 (`reports.query`) and save a local snapshot."""
        today = dt.date.today()
        end_d = end_date or today.isoformat()
        start_d = start_date or (today - dt.timedelta(days=28)).isoformat()
        ch = self.vault.resolve_channel(channel_id=channel_id or None, account_id=account_id)
        ids_param = f"channel=={ch['channel_id']}" if ch else "channel==MINE"
        params: dict[str, Any] = {
            "ids": ids_param,
            "startDate": start_d,
            "endDate": end_d,
            "metrics": metrics,
        }
        if dimensions:
            params["dimensions"] = dimensions
        if video_id:
            params["filters"] = f"video=={extract_video_id(video_id)}"
        data = self._request(
            "GET",
            f"{YOUTUBE_ANALYTICS_API_BASE}/reports",
            account_id=account_id,
            quota_endpoint="analytics.reports.query",
            channel_id=ch["channel_id"] if ch else channel_id,
            params=params,
        )
        headers = [h.get("name") for h in (data.get("columnHeaders") or [])]
        rows = data.get("rows") or []
        totals: dict[str, float] = {}
        for row in rows:
            for h, val in zip(headers, row):
                if isinstance(val, (int, float)):
                    totals[h] = totals.get(h, 0.0) + float(val)
        snap = self.vault.save_analytics_snapshot(
            channel_id=ch["channel_id"] if ch else channel_id,
            account_id=account_id,
            video_id=extract_video_id(video_id) if video_id else "",
            period=f"{start_d}..{end_d}",
            start_date=start_d,
            end_date=end_d,
            views=int(totals.get("views", 0)),
            estimated_minutes_watched=float(totals.get("estimatedMinutesWatched", 0.0)),
            average_view_duration=float(totals.get("averageViewDuration", 0.0)),
            average_view_percentage=float(totals.get("averageViewPercentage", 0.0)),
            subscribers_gained=int(totals.get("subscribersGained", 0)),
            subscribers_lost=int(totals.get("subscribersLost", 0)),
            likes=int(totals.get("likes", 0)),
            comments=int(totals.get("comments", 0)),
            shares=int(totals.get("shares", 0)),
            metrics={"headers": headers, "rows": rows},
        )
        return {"status": "ok", "snapshot": snap, "headers": headers, "rows": rows}

    # ── Dry-Run-Gated Outbound Mutations (Uploads, Playlists, Comments) ─────

    def upload_video(
        self,
        *,
        account_id: str,
        video_path: str,
        title: str,
        description: str = "",
        channel_id: str = "",
        thumbnail_path: str = "",
        auto_compress_thumbnail: bool = True,
        playlist_id: str = "",
        tags: list[str] | None = None,
        category_id: str = "28",
        privacy_status: str = "private",
        publish_at: str = "",
        made_for_kids: bool = False,
        notify_subscribers: bool = True,
        verify_oembed: bool = True,
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """Resumable chunked video upload via YouTube Data API v3 (strictly dry_run=True by default)."""
        pol = load_policy(self.config_dir)
        pol.assert_mutation_allowed(
            "upload_video_api",
            surface="uploads",
            dry_run=dry_run,
            confirm=confirm,
            account_id=account_id,
            channel_id=channel_id,
        )
        check = validate_video_package(
            video_path=video_path,
            title=title,
            description=description,
            thumbnail_path=thumbnail_path,
            tags=tags,
            privacy_status=privacy_status,
            publish_at=publish_at,
        )
        if not check["valid"]:
            return {"status": "validation_failed", "dry_run": dry_run, "validation": check}

        est_quota = YOUTUBE_API_QUOTA_COSTS["videos.insert"]
        if thumbnail_path:
            est_quota += YOUTUBE_API_QUOTA_COSTS["thumbnails.set"]
        if playlist_id:
            est_quota += YOUTUBE_API_QUOTA_COSTS["playlistItems.insert"]

        preview = {
            "status": "dry_run_preview" if dry_run else "uploading",
            "transport": "youtube_data_api_v3",
            "account_id": account_id,
            "channel_id": channel_id,
            "title": title,
            "privacy_status": privacy_status,
            "publish_at": publish_at,
            "made_for_kids": bool(made_for_kids),
            "playlist_id": playlist_id,
            "thumbnail_path": thumbnail_path,
            "estimated_quota_units": est_quota,
            "validation": check,
        }
        if dry_run:
            return preview

        vpath = Path(video_path).expanduser().resolve()
        mime_type = mimetypes.guess_type(str(vpath))[0] or "video/mp4"
        file_size = vpath.stat().st_size

        api_privacy = "private" if privacy_status == "scheduled" else privacy_status
        body: dict[str, Any] = {
            "snippet": {
                "title": title.strip(),
                "description": description,
                "tags": list(tags or []),
                "categoryId": str(category_id or "28"),
            },
            "status": {
                "privacyStatus": api_privacy,
                "selfDeclaredMadeForKids": bool(made_for_kids),
            },
        }
        if publish_at:
            body["status"]["publishAt"] = publish_at

        self._check_and_record_quota(account_id, "videos.insert", channel_id=channel_id)
        headers, auth_params = self._get_auth_headers_and_params(account_id)
        init_headers = {
            **headers,
            "X-Upload-Content-Length": str(file_size),
            "X-Upload-Content-Type": mime_type,
            "Content-Type": "application/json; charset=UTF-8",
        }
        init_resp = httpx.post(
            f"{YOUTUBE_UPLOAD_API_BASE}/videos",
            headers=init_headers,
            params={
                **auth_params,
                "uploadType": "resumable",
                "part": "snippet,status",
                "notifySubscribers": "true" if notify_subscribers else "false",
            },
            json=body,
            timeout=30.0,
        )
        init_resp.raise_for_status()
        upload_url = init_resp.headers.get("Location") or init_resp.headers.get("location")
        if not upload_url:
            raise RuntimeError("YouTube resumable upload initiation did not return a Location header.")

        # Stream in 8 MiB chunks
        chunk_size = 8 * 1024 * 1024
        uploaded_data: dict[str, Any] = {}
        with vpath.open("rb") as f:
            offset = 0
            while offset < file_size:
                chunk = f.read(chunk_size)
                if not chunk:
                    break
                end = offset + len(chunk) - 1
                put_resp = httpx.put(
                    upload_url,
                    headers={
                        **headers,
                        "Content-Type": mime_type,
                        "Content-Length": str(len(chunk)),
                        "Content-Range": f"bytes {offset}-{end}/{file_size}",
                    },
                    content=chunk,
                    timeout=180.0,
                )
                if put_resp.status_code in (200, 201):
                    uploaded_data = put_resp.json()
                    break
                if put_resp.status_code != 308:
                    put_resp.raise_for_status()
                offset = end + 1

        video_id = str(uploaded_data.get("id") or "")
        thumb_res: dict[str, Any] | None = None
        if video_id and thumbnail_path:
            final_thumb = thumbnail_path
            if auto_compress_thumbnail and check.get("thumbnail_needs_compress"):
                prep = prepare_thumbnail(thumbnail_path)
                final_thumb = prep["path"]
            thumb_res = self.set_thumbnail(
                account_id=account_id,
                video_id=video_id,
                thumbnail_path=final_thumb,
                channel_id=channel_id,
                dry_run=False,
                confirm=True,
            )

        pl_res: dict[str, Any] | None = None
        if video_id and playlist_id:
            pl_res = self.add_video_to_playlist(
                account_id=account_id,
                playlist_id=playlist_id,
                video_id=video_id,
                channel_id=channel_id,
                dry_run=False,
                confirm=True,
            )

        oe_res: dict[str, Any] | None = None
        if video_id and verify_oembed and privacy_status == "public":
            oe_res = verify_video_oembed(video_id)

        sn = uploaded_data.get("snippet") or {}
        vaulted = self.vault.upsert_video(
            video_id=video_id,
            channel_id=str(sn.get("channelId") or channel_id),
            account_id=account_id,
            title=title,
            description=description,
            privacy_status=privacy_status,
            publish_at=publish_at,
            published_at=str(sn.get("publishedAt") or dt.datetime.now(dt.timezone.utc).isoformat()),
            made_for_kids=made_for_kids,
            category_id=str(category_id),
            tags=tags or [],
            chapters=parse_chapters(description),
            oembed_verified=bool(oe_res and oe_res.get("verified")) if oe_res else None,
            oembed_checked_at=oe_res.get("checked_at", "") if oe_res else "",
            meta={"source": "youtube_data_api_v3_upload"},
        )
        self.vault.log_audit(
            "upload_video_api",
            surface="uploads",
            account_id=account_id,
            channel_id=vaulted["channel_id"],
            target_id=video_id,
            summary=f"Uploaded video {video_id}: {title}",
        )
        return {
            "status": "uploaded",
            "transport": "youtube_data_api_v3",
            "video": vaulted,
            "thumbnail": thumb_res,
            "playlist": pl_res,
            "oembed": oe_res,
        }

    def set_thumbnail(
        self,
        *,
        account_id: str,
        video_id: str,
        thumbnail_path: str,
        channel_id: str = "",
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict[str, Any]:
        pol = load_policy(self.config_dir)
        vid = extract_video_id(video_id)
        pol.assert_mutation_allowed(
            "set_thumbnail",
            surface="videos",
            dry_run=dry_run,
            confirm=confirm,
            account_id=account_id,
            channel_id=channel_id,
            video_id=vid,
        )
        tpath = Path(thumbnail_path).expanduser().resolve()
        if not tpath.is_file():
            raise FileNotFoundError(f"Thumbnail not found: {tpath}")
        if dry_run:
            return {"status": "dry_run_preview", "video_id": vid, "thumbnail_path": str(tpath), "size_bytes": tpath.stat().st_size}
        self._check_and_record_quota(account_id, "thumbnails.set", channel_id=channel_id)
        headers, auth_params = self._get_auth_headers_and_params(account_id)
        mime = mimetypes.guess_type(str(tpath))[0] or "image/jpeg"
        resp = httpx.post(
            f"{YOUTUBE_UPLOAD_API_BASE}/thumbnails/set",
            headers={**headers, "Content-Type": mime},
            params={**auth_params, "videoId": vid, "uploadType": "media"},
            content=tpath.read_bytes(),
            timeout=60.0,
        )
        resp.raise_for_status()
        return {"status": "updated", "video_id": vid, "response": resp.json()}

    def add_video_to_playlist(
        self,
        *,
        account_id: str,
        playlist_id: str,
        video_id: str,
        channel_id: str = "",
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict[str, Any]:
        pol = load_policy(self.config_dir)
        vid = extract_video_id(video_id)
        pol.assert_mutation_allowed(
            "add_video_to_playlist",
            surface="playlists",
            dry_run=dry_run,
            confirm=confirm,
            account_id=account_id,
            channel_id=channel_id,
            video_id=vid,
        )
        if dry_run:
            return {"status": "dry_run_preview", "playlist_id": playlist_id, "video_id": vid}
        res = self._request(
            "POST",
            f"{YOUTUBE_DATA_API_BASE}/playlistItems",
            account_id=account_id,
            quota_endpoint="playlistItems.insert",
            channel_id=channel_id,
            params={"part": "snippet"},
            json_body={
                "snippet": {
                    "playlistId": playlist_id,
                    "resourceId": {"kind": "youtube#video", "videoId": vid},
                }
            },
        )
        self.vault.upsert_playlist_item(playlist_id=playlist_id, video_id=vid, playlist_item_id=str(res.get("id") or ""))
        return {"status": "added", "playlist_id": playlist_id, "video_id": vid, "playlist_item_id": res.get("id", "")}

    def create_playlist(
        self,
        *,
        account_id: str,
        title: str,
        description: str = "",
        privacy_status: str = "public",
        channel_id: str = "",
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict[str, Any]:
        pol = load_policy(self.config_dir)
        pol.assert_mutation_allowed(
            "create_playlist",
            surface="playlists",
            dry_run=dry_run,
            confirm=confirm,
            account_id=account_id,
            channel_id=channel_id,
        )
        if dry_run:
            return {"status": "dry_run_preview", "title": title, "description": description, "privacy_status": privacy_status}
        res = self._request(
            "POST",
            f"{YOUTUBE_DATA_API_BASE}/playlists",
            account_id=account_id,
            quota_endpoint="playlists.insert",
            channel_id=channel_id,
            params={"part": "snippet,status"},
            json_body={
                "snippet": {"title": title, "description": description},
                "status": {"privacyStatus": privacy_status},
            },
        )
        sn = res.get("snippet") or {}
        pl = self.vault.upsert_playlist(
            playlist_id=str(res.get("id") or ""),
            channel_id=str(sn.get("channelId") or channel_id),
            account_id=account_id,
            title=title,
            description=description,
            privacy_status=privacy_status,
        )
        return {"status": "created", "playlist": pl}

    def reply_to_comment(
        self,
        *,
        account_id: str,
        parent_comment_id: str,
        text: str,
        channel_id: str = "",
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict[str, Any]:
        pol = load_policy(self.config_dir)
        pol.assert_mutation_allowed(
            "reply_to_comment_api",
            surface="comments",
            dry_run=dry_run,
            confirm=confirm,
            account_id=account_id,
            channel_id=channel_id,
        )
        if dry_run:
            return {
                "status": "dry_run_preview",
                "transport": "youtube_data_api_v3",
                "account_id": account_id,
                "parent_comment_id": parent_comment_id,
                "text": text,
            }
        res = self._request(
            "POST",
            f"{YOUTUBE_DATA_API_BASE}/comments",
            account_id=account_id,
            quota_endpoint="comments.insert",
            channel_id=channel_id,
            params={"part": "snippet"},
            json_body={"snippet": {"parentId": parent_comment_id, "textOriginal": text}},
        )
        sn = res.get("snippet") or {}
        comment = self.vault.upsert_comment(
            comment_id=str(res.get("id") or ""),
            video_id=str(sn.get("videoId") or ""),
            channel_id=channel_id,
            account_id=account_id,
            parent_comment_id=parent_comment_id,
            author_name=str(sn.get("authorDisplayName") or ""),
            body=text,
            published_at=str(sn.get("publishedAt") or dt.datetime.now(dt.timezone.utc).isoformat()),
            is_channel_owner=True,
            meta={"source": "youtube_data_api_v3_reply"},
        )
        return {"status": "replied", "comment": comment}

    def post_comment(
        self,
        *,
        account_id: str,
        video_id: str,
        text: str,
        channel_id: str = "",
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict[str, Any]:
        pol = load_policy(self.config_dir)
        vid = extract_video_id(video_id)
        pol.assert_mutation_allowed(
            "post_comment_api",
            surface="comments",
            dry_run=dry_run,
            confirm=confirm,
            account_id=account_id,
            channel_id=channel_id,
            video_id=vid,
        )
        if dry_run:
            return {
                "status": "dry_run_preview",
                "transport": "youtube_data_api_v3",
                "account_id": account_id,
                "video_id": vid,
                "text": text,
            }
        res = self._request(
            "POST",
            f"{YOUTUBE_DATA_API_BASE}/commentThreads",
            account_id=account_id,
            quota_endpoint="commentThreads.insert",
            channel_id=channel_id,
            params={"part": "snippet"},
            json_body={"snippet": {"videoId": vid, "topLevelComment": {"snippet": {"textOriginal": text}}}},
        )
        top = (res.get("snippet") or {}).get("topLevelComment") or {}
        tsn = top.get("snippet") or {}
        comment = self.vault.upsert_comment(
            comment_id=str(top.get("id") or res.get("id") or ""),
            video_id=vid,
            channel_id=channel_id,
            account_id=account_id,
            author_name=str(tsn.get("authorDisplayName") or ""),
            body=text,
            published_at=str(tsn.get("publishedAt") or dt.datetime.now(dt.timezone.utc).isoformat()),
            meta={"source": "youtube_data_api_v3_post"},
        )
        return {"status": "posted", "comment": comment}

    def moderate_comment(
        self,
        *,
        account_id: str,
        comment_id: str,
        action: str,
        channel_id: str = "",
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """Moderate a comment (`hold`, `publish`, `reject`, `ban_author`, `delete`) with dry-run gate."""
        pol = load_policy(self.config_dir)
        pol.assert_mutation_allowed(
            f"moderate_comment:{action}",
            surface="comments",
            dry_run=dry_run,
            confirm=confirm,
            account_id=account_id,
            channel_id=channel_id,
        )
        act = str(action or "").strip().lower()
        status_map = {
            "hold": "heldForReview",
            "publish": "published",
            "reject": "rejected",
            "ban_author": "rejected",
        }
        if act not in (*status_map.keys(), "delete"):
            raise ValueError(f"Unsupported moderation action {action!r}. Use hold, publish, reject, ban_author, or delete.")
        if dry_run:
            return {"status": "dry_run_preview", "comment_id": comment_id, "action": act, "account_id": account_id}
        if act == "delete":
            self._request(
                "DELETE",
                f"{YOUTUBE_DATA_API_BASE}/comments",
                account_id=account_id,
                quota_endpoint="comments.delete",
                channel_id=channel_id,
                params={"id": comment_id},
            )
        else:
            params: dict[str, Any] = {"id": comment_id, "moderationStatus": status_map[act]}
            if act == "ban_author":
                params["banAuthor"] = "true"
            self._request(
                "POST",
                f"{YOUTUBE_DATA_API_BASE}/comments/setModerationStatus",
                account_id=account_id,
                quota_endpoint="comments.setModerationStatus",
                channel_id=channel_id,
                params=params,
            )
        self.vault.log_audit(
            "moderate_comment_api",
            surface="comments",
            account_id=account_id,
            channel_id=channel_id,
            target_id=comment_id,
            summary=f"Moderated comment {comment_id}: {act}",
        )
        return {"status": "moderated", "comment_id": comment_id, "action": act}

    # ── Video & Playlist Localizations + Captions (.srt / .vtt) ─────────────

    @staticmethod
    def _build_multipart_related(metadata: dict[str, Any], media_bytes: bytes, *, media_content_type: str = "application/octet-stream") -> tuple[bytes, str]:
        boundary = f"roshi_yt_{secrets.token_hex(12)}"
        meta_bytes = json.dumps(metadata, ensure_ascii=False).encode("utf-8")
        body = (
            f"--{boundary}\r\n"
            "Content-Type: application/json; charset=UTF-8\r\n\r\n"
        ).encode("utf-8") + meta_bytes + (
            f"\r\n--{boundary}\r\n"
            f"Content-Type: {media_content_type}\r\n\r\n"
        ).encode("utf-8") + media_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")
        return body, f"multipart/related; boundary={boundary}"

    def update_video_localizations(
        self,
        *,
        account_id: str,
        video_id: str,
        localizations: dict[str, dict[str, Any]],
        default_language: str = "",
        default_audio_language: str = "",
        channel_id: str = "",
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """Update localized titles, descriptions & chapters on a YouTube video (`videos.update`)."""
        pol = load_policy(self.config_dir)
        vid = extract_video_id(video_id)
        pol.assert_mutation_allowed(
            "update_video_localizations",
            surface="videos",
            dry_run=dry_run,
            confirm=confirm,
            account_id=account_id,
            channel_id=channel_id,
            video_id=vid,
        )
        if not vid:
            raise ValueError("video_id is required")

        norm_locs: dict[str, dict[str, str]] = {}
        errors: list[str] = []
        for raw_lang, entry in (localizations or {}).items():
            if not isinstance(entry, dict):
                continue
            lang = normalize_language_code(raw_lang)
            if not lang:
                continue
            title = str(entry.get("title") or "").strip()
            chapters = entry.get("chapters") if isinstance(entry.get("chapters"), list) else None
            desc = build_localized_description(
                str(entry.get("description") or ""),
                chapters=chapters,
                chapters_heading=str(entry.get("chapters_heading") or "Chapters:"),
            )
            if not title:
                errors.append(f"[{lang}] Localized title is required.")
            elif len(title) > MAX_TITLE_CHARS:
                errors.append(f"[{lang}] Title exceeds {MAX_TITLE_CHARS} chars ({len(title)}).")
            if len(desc) > MAX_DESCRIPTION_CHARS:
                errors.append(f"[{lang}] Description exceeds {MAX_DESCRIPTION_CHARS} chars ({len(desc)}).")
            norm_locs[lang] = {"title": title, "description": desc}

        if not norm_locs:
            errors.append("Provide at least one localization entry {lang: {title, description}}.")
        if errors:
            return {"status": "validation_failed", "dry_run": dry_run, "video_id": vid, "errors": errors}

        def_lang = normalize_language_code(default_language) if default_language else ""
        def_audio = normalize_language_code(default_audio_language) if default_audio_language else ""
        est_quota = YOUTUBE_API_QUOTA_COSTS["videos.list"] + YOUTUBE_API_QUOTA_COSTS["videos.update"]

        if dry_run:
            return {
                "status": "dry_run_preview",
                "transport": "youtube_data_api_v3",
                "account_id": account_id,
                "channel_id": channel_id,
                "video_id": vid,
                "default_language": def_lang,
                "default_audio_language": def_audio,
                "languages": list(norm_locs.keys()),
                "localizations": norm_locs,
                "estimated_quota_units": est_quota,
                "next_step": "Pass dry_run=False, confirm=True after reviewing localized titles, descriptions & chapters.",
            }

        cur_resp = self._request(
            "GET",
            f"{YOUTUBE_DATA_API_BASE}/videos",
            account_id=account_id,
            quota_endpoint="videos.list",
            channel_id=channel_id,
            params={"part": "snippet,localizations", "id": vid},
        )
        items = cur_resp.get("items") or []
        if not items:
            raise ValueError(f"Video {vid!r} not found on YouTube Data API v3.")
        cur_item = items[0]
        cur_snippet = dict(cur_item.get("snippet") or {})
        merged_locs = dict(cur_item.get("localizations") or {})
        merged_locs.update(norm_locs)

        if def_lang:
            cur_snippet["defaultLanguage"] = def_lang
            if def_lang in norm_locs:
                cur_snippet["title"] = norm_locs[def_lang]["title"]
                if norm_locs[def_lang]["description"]:
                    cur_snippet["description"] = norm_locs[def_lang]["description"]
        if def_audio:
            cur_snippet["defaultAudioLanguage"] = def_audio

        update_body = {
            "id": vid,
            "snippet": {
                "title": cur_snippet.get("title", ""),
                "description": cur_snippet.get("description", ""),
                "categoryId": str(cur_snippet.get("categoryId") or "28"),
                **({"tags": cur_snippet["tags"]} if cur_snippet.get("tags") else {}),
                **({"defaultLanguage": cur_snippet["defaultLanguage"]} if cur_snippet.get("defaultLanguage") else {}),
                **({"defaultAudioLanguage": cur_snippet["defaultAudioLanguage"]} if cur_snippet.get("defaultAudioLanguage") else {}),
            },
            "localizations": merged_locs,
        }
        updated = self._request(
            "PUT",
            f"{YOUTUBE_DATA_API_BASE}/videos",
            account_id=account_id,
            quota_endpoint="videos.update",
            channel_id=str(cur_snippet.get("channelId") or channel_id),
            params={"part": "snippet,localizations"},
            json_body=update_body,
        )
        eff_cid = str((updated.get("snippet") or {}).get("channelId") or cur_snippet.get("channelId") or channel_id)
        vaulted = self.vault.upsert_localizations(
            resource_type="video",
            resource_id=vid,
            localizations=merged_locs,
            default_language=def_lang or str(cur_snippet.get("defaultLanguage") or ""),
            default_audio_language=def_audio or str(cur_snippet.get("defaultAudioLanguage") or ""),
            channel_id=eff_cid,
            account_id=account_id,
            meta={"source": "youtube_data_api_v3"},
        )
        self.vault.log_audit(
            "update_video_localizations_api",
            surface="videos",
            account_id=account_id,
            channel_id=eff_cid,
            target_id=vid,
            summary=f"Updated {len(norm_locs)} localization(s) on video {vid}",
        )
        return {
            "status": "updated",
            "transport": "youtube_data_api_v3",
            "video_id": vid,
            "channel_id": eff_cid,
            "languages": list(merged_locs.keys()),
            "vaulted": vaulted,
            "api_response": updated,
        }

    def update_playlist_localizations(
        self,
        *,
        account_id: str,
        playlist_id: str,
        localizations: dict[str, dict[str, Any]],
        default_language: str = "",
        channel_id: str = "",
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """Update localized titles & descriptions on a YouTube playlist (`playlists.update`)."""
        pol = load_policy(self.config_dir)
        pid = str(playlist_id or "").strip()
        pol.assert_mutation_allowed(
            "update_playlist_localizations",
            surface="playlists",
            dry_run=dry_run,
            confirm=confirm,
            account_id=account_id,
            channel_id=channel_id,
        )
        if not pid:
            raise ValueError("playlist_id is required")

        norm_locs: dict[str, dict[str, str]] = {}
        for raw_lang, entry in (localizations or {}).items():
            if not isinstance(entry, dict):
                continue
            lang = normalize_language_code(raw_lang)
            if not lang:
                continue
            title = str(entry.get("title") or "").strip()
            desc = str(entry.get("description") or "").strip()
            if title:
                norm_locs[lang] = {"title": title[:150], "description": desc[:MAX_DESCRIPTION_CHARS]}
        if not norm_locs:
            return {"status": "validation_failed", "dry_run": dry_run, "errors": ["Provide at least one localization with title."]}

        def_lang = normalize_language_code(default_language) if default_language else ""
        if dry_run:
            return {
                "status": "dry_run_preview",
                "transport": "youtube_data_api_v3",
                "account_id": account_id,
                "playlist_id": pid,
                "default_language": def_lang,
                "languages": list(norm_locs.keys()),
                "localizations": norm_locs,
                "estimated_quota_units": YOUTUBE_API_QUOTA_COSTS["playlists.list"] + YOUTUBE_API_QUOTA_COSTS["playlists.update"],
            }

        cur_resp = self._request(
            "GET",
            f"{YOUTUBE_DATA_API_BASE}/playlists",
            account_id=account_id,
            quota_endpoint="playlists.list",
            channel_id=channel_id,
            params={"part": "snippet,localizations", "id": pid},
        )
        items = cur_resp.get("items") or []
        if not items:
            raise ValueError(f"Playlist {pid!r} not found on YouTube Data API v3.")
        cur_item = items[0]
        cur_snippet = dict(cur_item.get("snippet") or {})
        merged_locs = dict(cur_item.get("localizations") or {})
        merged_locs.update(norm_locs)
        if def_lang:
            cur_snippet["defaultLanguage"] = def_lang
            if def_lang in norm_locs:
                cur_snippet["title"] = norm_locs[def_lang]["title"]
                cur_snippet["description"] = norm_locs[def_lang]["description"]

        updated = self._request(
            "PUT",
            f"{YOUTUBE_DATA_API_BASE}/playlists",
            account_id=account_id,
            quota_endpoint="playlists.update",
            channel_id=str(cur_snippet.get("channelId") or channel_id),
            params={"part": "snippet,localizations"},
            json_body={
                "id": pid,
                "snippet": {
                    "title": cur_snippet.get("title", ""),
                    "description": cur_snippet.get("description", ""),
                    **({"defaultLanguage": cur_snippet["defaultLanguage"]} if cur_snippet.get("defaultLanguage") else {}),
                },
                "localizations": merged_locs,
            },
        )
        eff_cid = str((updated.get("snippet") or {}).get("channelId") or cur_snippet.get("channelId") or channel_id)
        vaulted = self.vault.upsert_localizations(
            resource_type="playlist",
            resource_id=pid,
            localizations=merged_locs,
            default_language=def_lang or str(cur_snippet.get("defaultLanguage") or ""),
            channel_id=eff_cid,
            account_id=account_id,
            meta={"source": "youtube_data_api_v3"},
        )
        return {"status": "updated", "transport": "youtube_data_api_v3", "playlist_id": pid, "vaulted": vaulted, "api_response": updated}

    def list_captions(
        self,
        *,
        account_id: str,
        video_id: str,
        channel_id: str = "",
    ) -> dict[str, Any]:
        """List all caption tracks for a video (`captions.list`) and sync metadata into `YouTubeVault`."""
        pol = load_policy(self.config_dir)
        vid = extract_video_id(video_id)
        pol.assert_allowed(surface="captions", account_id=account_id, channel_id=channel_id, video_id=vid)
        data = self._request(
            "GET",
            f"{YOUTUBE_DATA_API_BASE}/captions",
            account_id=account_id,
            quota_endpoint="captions.list",
            channel_id=channel_id,
            params={"part": "snippet", "videoId": vid},
        )
        saved: list[dict[str, Any]] = []
        for it in data.get("items") or []:
            sn = it.get("snippet") or {}
            saved.append(
                self.vault.upsert_caption(
                    caption_id=str(it.get("id") or ""),
                    video_id=str(sn.get("videoId") or vid),
                    channel_id=channel_id,
                    language=str(sn.get("language") or "en"),
                    name=str(sn.get("name") or ""),
                    track_kind=str(sn.get("trackKind") or "standard"),
                    is_draft=bool(sn.get("isDraft", False)),
                    meta={"source": "youtube_data_api_v3", "status": sn.get("status", "")},
                )
            )
        return {"status": "ok", "video_id": vid, "caption_count": len(saved), "captions": saved}

    def insert_caption(
        self,
        *,
        account_id: str,
        video_id: str,
        language: str,
        caption_path: str = "",
        caption_content: str = "",
        name: str = "",
        is_draft: bool = False,
        sync_timing: bool = False,
        channel_id: str = "",
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """Upload an `.srt` or `.vtt` caption track to a YouTube video (`captions.insert`, dry-run gated)."""
        pol = load_policy(self.config_dir)
        vid = extract_video_id(video_id)
        pol.assert_mutation_allowed(
            "insert_caption",
            surface="captions",
            dry_run=dry_run,
            confirm=confirm,
            account_id=account_id,
            channel_id=channel_id,
            video_id=vid,
        )
        lang = normalize_language_code(language)
        if not vid or not lang:
            raise ValueError("video_id and language are required")

        fmt = "srt"
        raw_text = str(caption_content or "")
        resolved_path = ""
        if caption_path:
            cpath = Path(caption_path).expanduser().resolve()
            if not cpath.is_file():
                raise FileNotFoundError(f"Caption file not found: {cpath}")
            resolved_path = str(cpath)
            raw_text = cpath.read_text(encoding="utf-8-sig")
            if cpath.suffix.lower() == ".vtt":
                fmt = "vtt"
        elif raw_text.lstrip().upper().startswith("WEBVTT"):
            fmt = "vtt"

        cues = parse_subtitles(raw_text, fmt=fmt)
        if not cues:
            return {"status": "validation_failed", "dry_run": dry_run, "errors": ["Caption file/content parsed 0 valid cues."]}

        track_name = str(name or LANGUAGE_META.get(lang, {}).get("native_name") or lang).strip()
        if dry_run:
            return {
                "status": "dry_run_preview",
                "transport": "youtube_data_api_v3",
                "account_id": account_id,
                "channel_id": channel_id,
                "video_id": vid,
                "language": lang,
                "name": track_name,
                "is_draft": bool(is_draft),
                "format": fmt,
                "cue_count": len(cues),
                "caption_path": resolved_path,
                "estimated_quota_units": YOUTUBE_API_QUOTA_COSTS["captions.insert"],
            }

        self._check_and_record_quota(account_id, "captions.insert", channel_id=channel_id)
        headers, auth_params = self._get_auth_headers_and_params(account_id)
        metadata = {
            "snippet": {
                "videoId": vid,
                "language": lang,
                "name": track_name,
                "isDraft": bool(is_draft),
            }
        }
        body, ctype = self._build_multipart_related(metadata, raw_text.encode("utf-8"))
        resp = httpx.post(
            f"{YOUTUBE_UPLOAD_API_BASE}/captions",
            headers={**headers, "Content-Type": ctype},
            params={
                **auth_params,
                "uploadType": "multipart",
                "part": "snippet",
                "sync": "true" if sync_timing else "false",
            },
            content=body,
            timeout=60.0,
        )
        resp.raise_for_status()
        res = resp.json()
        sn = res.get("snippet") or {}
        cap_id = str(res.get("id") or f"cap_{vid}_{lang}")
        vaulted = self.vault.upsert_caption(
            caption_id=cap_id,
            video_id=vid,
            channel_id=channel_id,
            language=str(sn.get("language") or lang),
            name=str(sn.get("name") or track_name),
            track_kind=str(sn.get("trackKind") or "standard"),
            is_draft=bool(sn.get("isDraft", is_draft)),
            fmt=fmt,
            content=raw_text,
            transcript_text=cues_to_plain_text(cues),
            meta={"source": "youtube_data_api_v3_insert"},
        )
        self.vault.log_audit(
            "insert_caption_api",
            surface="captions",
            account_id=account_id,
            channel_id=channel_id,
            target_id=cap_id,
            summary=f"Uploaded {lang} ({fmt}) captions to {vid}",
        )
        return {"status": "uploaded", "transport": "youtube_data_api_v3", "caption": vaulted, "api_response": res}

    def update_caption(
        self,
        *,
        account_id: str,
        caption_id: str,
        video_id: str = "",
        language: str = "",
        caption_path: str = "",
        caption_content: str = "",
        name: str = "",
        is_draft: bool | None = None,
        channel_id: str = "",
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """Update an existing YouTube caption track (`captions.update`, dry-run gated)."""
        pol = load_policy(self.config_dir)
        vid = extract_video_id(video_id) if video_id else ""
        pol.assert_mutation_allowed(
            "update_caption",
            surface="captions",
            dry_run=dry_run,
            confirm=confirm,
            account_id=account_id,
            channel_id=channel_id,
            video_id=vid,
        )
        if not caption_id.strip():
            raise ValueError("caption_id is required")

        raw_text = str(caption_content or "")
        fmt = "srt"
        if caption_path:
            cpath = Path(caption_path).expanduser().resolve()
            if not cpath.is_file():
                raise FileNotFoundError(f"Caption file not found: {cpath}")
            raw_text = cpath.read_text(encoding="utf-8-sig")
            if cpath.suffix.lower() == ".vtt":
                fmt = "vtt"
        elif raw_text.lstrip().upper().startswith("WEBVTT"):
            fmt = "vtt"

        cues = parse_subtitles(raw_text, fmt=fmt) if raw_text.strip() else []
        if raw_text.strip() and not cues:
            return {"status": "validation_failed", "dry_run": dry_run, "errors": ["Replacement caption parsed 0 valid cues."]}

        if dry_run:
            return {
                "status": "dry_run_preview",
                "transport": "youtube_data_api_v3",
                "account_id": account_id,
                "caption_id": caption_id,
                "video_id": vid,
                "language": language,
                "is_draft": is_draft,
                "replacing_content": bool(raw_text.strip()),
                "cue_count": len(cues),
                "estimated_quota_units": YOUTUBE_API_QUOTA_COSTS["captions.update"],
            }

        snippet: dict[str, Any] = {}
        if is_draft is not None:
            snippet["isDraft"] = bool(is_draft)
        if name:
            snippet["name"] = name
        metadata: dict[str, Any] = {"id": caption_id, "snippet": snippet}

        if raw_text.strip():
            self._check_and_record_quota(account_id, "captions.update", channel_id=channel_id)
            headers, auth_params = self._get_auth_headers_and_params(account_id)
            body, ctype = self._build_multipart_related(metadata, raw_text.encode("utf-8"))
            resp = httpx.put(
                f"{YOUTUBE_UPLOAD_API_BASE}/captions",
                headers={**headers, "Content-Type": ctype},
                params={**auth_params, "uploadType": "multipart", "part": "snippet"},
                content=body,
                timeout=60.0,
            )
            resp.raise_for_status()
            res = resp.json()
        else:
            res = self._request(
                "PUT",
                f"{YOUTUBE_DATA_API_BASE}/captions",
                account_id=account_id,
                quota_endpoint="captions.update",
                channel_id=channel_id,
                params={"part": "snippet"},
                json_body=metadata,
            )

        sn = res.get("snippet") or {}
        eff_vid = str(sn.get("videoId") or vid)
        eff_lang = str(sn.get("language") or language or "en")
        vaulted = (
            self.vault.upsert_caption(
                caption_id=str(res.get("id") or caption_id),
                video_id=eff_vid,
                channel_id=channel_id,
                language=eff_lang,
                name=str(sn.get("name") or name),
                track_kind=str(sn.get("trackKind") or "standard"),
                is_draft=bool(sn.get("isDraft", bool(is_draft))),
                fmt=fmt,
                content=raw_text,
                transcript_text=cues_to_plain_text(cues) if cues else "",
                meta={"source": "youtube_data_api_v3_update"},
            )
            if eff_vid
            else None
        )
        return {"status": "updated", "transport": "youtube_data_api_v3", "caption": vaulted, "api_response": res}

    def download_caption(
        self,
        *,
        account_id: str,
        caption_id: str,
        tfmt: str = "srt",
        tlang: str = "",
        video_id: str = "",
        channel_id: str = "",
        output_path: str = "",
    ) -> dict[str, Any]:
        """Download a caption track (`captions.download`), vault transcript text, and optionally save to disk."""
        pol = load_policy(self.config_dir)
        vid = extract_video_id(video_id) if video_id else ""
        pol.assert_allowed(surface="captions", account_id=account_id, channel_id=channel_id, video_id=vid)
        self._check_and_record_quota(account_id, "captions.download", channel_id=channel_id)
        headers, auth_params = self._get_auth_headers_and_params(account_id)
        params: dict[str, Any] = {**auth_params}
        if tfmt:
            params["tfmt"] = tfmt.strip().lower()
        if tlang:
            params["tlang"] = normalize_language_code(tlang)
        resp = httpx.get(
            f"{YOUTUBE_DATA_API_BASE}/captions/{urllib.parse.quote(caption_id, safe='')}",
            headers=headers,
            params=params,
            timeout=30.0,
        )
        resp.raise_for_status()
        text = resp.text
        cues = parse_subtitles(text, fmt=tfmt or "auto")
        saved_path = ""
        if output_path:
            out_p = Path(output_path).expanduser().resolve()
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(text, encoding="utf-8")
            saved_path = str(out_p)
        vaulted = None
        if vid:
            vaulted = self.vault.upsert_caption(
                caption_id=caption_id,
                video_id=vid,
                channel_id=channel_id,
                language=normalize_language_code(tlang) if tlang else "en",
                fmt=tfmt or "srt",
                content=text,
                transcript_text=cues_to_plain_text(cues),
                meta={"source": "youtube_data_api_v3_download"},
            )
        return {
            "status": "downloaded",
            "caption_id": caption_id,
            "format": tfmt or "srt",
            "cue_count": len(cues),
            "output_path": saved_path,
            "content": text,
            "caption": vaulted,
        }

    def apply_youtube_translations(
        self,
        *,
        account_id: str,
        video_id: str,
        localizations: dict[str, dict[str, Any]] | None = None,
        captions: dict[str, Any] | None = None,
        default_language: str = "en",
        default_audio_language: str = "en",
        channel_id: str = "",
        replace_existing_captions: bool = False,
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """Batch-apply multilingual metadata localizations and `.srt`/`.vtt` captions (`dry_run=True` default)."""
        pol = load_policy(self.config_dir)
        vid = extract_video_id(video_id)
        pol.assert_mutation_allowed(
            "apply_youtube_translations",
            surface="captions",
            dry_run=dry_run,
            confirm=confirm,
            account_id=account_id,
            channel_id=channel_id,
            video_id=vid,
        )
        pack = prepare_multilingual_video_package(
            video_id=vid,
            localizations=localizations,
            captions=captions,
            default_language=default_language,
        )
        if not pack["validation"]["valid"]:
            return {"status": "validation_failed", "dry_run": dry_run, "package": pack}

        est_quota = 0
        if pack["localizations"]:
            est_quota += YOUTUBE_API_QUOTA_COSTS["videos.list"] + YOUTUBE_API_QUOTA_COSTS["videos.update"]
        if pack["captions"]:
            est_quota += YOUTUBE_API_QUOTA_COSTS["captions.list"] + len(pack["captions"]) * YOUTUBE_API_QUOTA_COSTS["captions.insert"]

        if dry_run:
            return {
                "status": "dry_run_preview",
                "transport": "youtube_data_api_v3",
                "account_id": account_id,
                "channel_id": channel_id,
                "video_id": vid,
                "default_language": pack["default_language"],
                "localization_languages": list(pack["localizations"].keys()),
                "caption_languages": list(pack["captions"].keys()),
                "estimated_quota_units": est_quota,
                "validation": pack["validation"],
                "next_step": "Pass dry_run=False, confirm=True to apply localizations & upload caption tracks.",
            }

        loc_res = None
        if pack["localizations"]:
            loc_res = self.update_video_localizations(
                account_id=account_id,
                video_id=vid,
                localizations=pack["localizations"],
                default_language=pack["default_language"],
                default_audio_language=default_audio_language,
                channel_id=channel_id,
                dry_run=False,
                confirm=True,
            )

        cap_results: dict[str, Any] = {}
        if pack["captions"]:
            existing_caps = self.list_captions(account_id=account_id, video_id=vid, channel_id=channel_id)
            by_lang = {
                normalize_language_code(c["language"]): c
                for c in (existing_caps.get("captions") or [])
            }
            for lang, cinfo in pack["captions"].items():
                existing = by_lang.get(lang)
                if existing and replace_existing_captions:
                    cap_results[lang] = self.update_caption(
                        account_id=account_id,
                        caption_id=existing["caption_id"],
                        video_id=vid,
                        language=lang,
                        caption_content=cinfo["srt"],
                        name=cinfo["name"],
                        is_draft=False,
                        channel_id=channel_id,
                        dry_run=False,
                        confirm=True,
                    )
                elif existing:
                    cap_results[lang] = {"status": "skipped_existing", "caption_id": existing["caption_id"]}
                else:
                    cap_results[lang] = self.insert_caption(
                        account_id=account_id,
                        video_id=vid,
                        language=lang,
                        caption_content=cinfo["srt"],
                        name=cinfo["name"],
                        is_draft=False,
                        channel_id=channel_id,
                        dry_run=False,
                        confirm=True,
                    )

        return {
            "status": "applied",
            "transport": "youtube_data_api_v3",
            "video_id": vid,
            "localizations": loc_res,
            "captions": cap_results,
        }
