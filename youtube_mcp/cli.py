"""Standalone CLI for Roshi's YouTube MCP (`roshi-youtube-cli`).

Supports Hermes, OpenClaw, scripts, headless automations, multi-user & multi-channel
management, video uploads, comment moderation, analytics/quota inspection, cadences,
hosting control, and CLI-locked privacy policy management (`policy lock` / `policy unlock`).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from . import CANONICAL_URL, DEFAULT_DASHBOARD_PORT, SERVICE_ID, SERVICE_NAME, SUPPORTED_SURFACES, __version__
from .cadence import plan_and_enqueue_cadence
from .dashboard import serve_dashboard
from .desktop_app import open_dashboard_window
from .hosting import disable_intranet, enable_intranet, get_hosting_status, rotate_token
from .importers import import_youtube_takeout
from .live_browser import YouTubeBrowserController, get_browser_diagnostics
from .media import prepare_thumbnail, validate_video_package, verify_video_oembed
from .policy import load_policy, save_policy
from .process_identity import apply_current_process_identity
from .roshi_ecosystem import get_ecosystem_status, register_with_server_manager
from .subtitles import prepare_multilingual_video_package
from .vault import YouTubeVault
from .youtube_api import YouTubeApiClient


def _out(data: Any) -> int:
    print(json.dumps(data, indent=2, default=str))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="roshi-youtube-cli", description=f"{SERVICE_NAME} v{__version__} CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("doctor", help="Show system, TWiN's Bridge, vault, quota, and Roshi ecosystem diagnostics")
    sub.add_parser("accounts", help="List connected Google user accounts")

    p_ch = sub.add_parser("channels", help="List or set default YouTube channels / Brand Accounts")
    p_ch.add_argument("action", choices=["list", "set-default"], default="list", nargs="?")
    p_ch.add_argument("--account-id", default=None)
    p_ch.add_argument("--channel-id", default="")

    p_conn = sub.add_parser("connect", help="Connect a signed-in Google/YouTube profile via TWiN's Bridge")
    p_conn.add_argument("--browser", default=None)
    p_conn.add_argument("--profile", default=None)
    p_conn.add_argument("--email", default=None)

    p_sync = sub.add_parser("sync", help="Sync YouTube channels, videos, comments, or playlists")
    p_sync.add_argument("surface", choices=list(SUPPORTED_SURFACES), default="videos", nargs="?")
    p_sync.add_argument("--transport", choices=["auto", "api", "bridge"], default="auto")
    p_sync.add_argument("--account-id", default="")
    p_sync.add_argument("--channel-id", default="")
    p_sync.add_argument("--video-id", default="")
    p_sync.add_argument("--limit", type=int, default=25)

    p_up = sub.add_parser("upload", help="Validate or upload a video (dry-run by default)")
    p_up.add_argument("video_path", help="Local video file path")
    p_up.add_argument("--title", required=True)
    p_up.add_argument("--description", default="")
    p_up.add_argument("--thumbnail", default="")
    p_up.add_argument("--playlist", default="")
    p_up.add_argument("--channel-id", default="")
    p_up.add_argument("--account-id", default="")
    p_up.add_argument("--privacy", choices=["private", "unlisted", "public", "scheduled"], default="private")
    p_up.add_argument("--publish-at", default="")
    p_up.add_argument("--transport", choices=["auto", "api", "bridge"], default="auto")
    p_up.add_argument("--confirm", action="store_true", help="Actually execute upload (otherwise dry-run preview)")

    p_oe = sub.add_parser("oembed", help="Verify via oEmbed whether a video is live & Public (HTTP 200)")
    p_oe.add_argument("video", help="Video ID or YouTube URL")

    p_th = sub.add_parser("thumbnail", help="Prepare/compress a <= 2 MB JPEG thumbnail")
    p_th.add_argument("source_path")
    p_th.add_argument("--output", default="")

    p_search = sub.add_parser("search", help="Full-text FTS5 search across the local YouTube vault")
    p_search.add_argument("query")
    p_search.add_argument("--channel-id", default=None)
    p_search.add_argument("--type", dest="item_type", default=None)
    p_search.add_argument("--limit", type=int, default=30)

    p_imp = sub.add_parser("import", help="Import an offline Google Takeout YouTube ZIP or folder")
    p_imp.add_argument("source_path")
    p_imp.add_argument("--account-id", default="")
    p_imp.add_argument("--channel-id", default="")

    p_exp = sub.add_parser("export", help="Export a SHA-256 verified YouTube archive bundle")
    p_exp.add_argument("--channel-id", default=None)
    p_exp.add_argument("--label", default="youtube-archive")

    p_watch = sub.add_parser("watch", help="List watch rules or run a cheap read-only SHA-256 delta probe")
    p_watch.add_argument("action", choices=["list", "probe"], default="list", nargs="?")
    p_watch.add_argument("--account-id", default="")
    p_watch.add_argument("--channel-id", default="")
    p_watch.add_argument("--surface", default="")
    p_watch.add_argument("--limit", type=int, default=50)
    p_watch.add_argument("--force", action="store_true")

    p_pol = sub.add_parser("policy", help="Inspect or lock/unlock the local YouTube privacy policy")
    p_pol.add_argument("action", choices=["show", "lock", "unlock", "read-only-on", "read-only-off"])

    p_cad = sub.add_parser("cadence", help="Inspect or plan recurring multi-channel video cadences")
    p_cad.add_argument("action", choices=["list", "items", "plan", "enqueue"])
    p_cad.add_argument("--slug", default="")
    p_cad.add_argument("--start-after", default="")
    p_cad.add_argument("--confirm", action="store_true")

    p_q = sub.add_parser("quota", help="Show YouTube Data API v3 daily quota usage (Pacific day)")
    p_q.add_argument("--account-id", default=None)

    p_host = sub.add_parser("hosting", help="Manage Local-Only / Intranet hosting and Studio dashboard")
    p_host.add_argument(
        "action",
        choices=["status", "start", "enable-intranet", "disable-intranet", "rotate-token", "open-dashboard", "register"],
    )
    p_host.add_argument("--port", type=int, default=DEFAULT_DASHBOARD_PORT)

    p_cap = sub.add_parser("captions", help="List, upload, or download `.srt`/`.vtt` captions (dry-run by default)")
    p_cap.add_argument("action", choices=["list", "upload", "download"])
    p_cap.add_argument("--video-id", required=True)
    p_cap.add_argument("--language", default="en")
    p_cap.add_argument("--file", default="")
    p_cap.add_argument("--caption-id", default="")
    p_cap.add_argument("--name", default="")
    p_cap.add_argument("--format", dest="tfmt", default="srt")
    p_cap.add_argument("--output", default="")
    p_cap.add_argument("--account-id", default="")
    p_cap.add_argument("--channel-id", default="")
    p_cap.add_argument("--transport", choices=["auto", "api", "bridge"], default="auto")
    p_cap.add_argument("--sync", action="store_true")
    p_cap.add_argument("--confirm", action="store_true")

    p_ml = sub.add_parser("multilingual", help="Validate or apply a 10-locale YouTube translation pack")
    p_ml.add_argument("action", choices=["prepare", "apply"])
    p_ml.add_argument("--pack-json", required=True, help="JSON file with localizations & captions")
    p_ml.add_argument("--video-id", default="")
    p_ml.add_argument("--output-dir", default="")
    p_ml.add_argument("--account-id", default="")
    p_ml.add_argument("--channel-id", default="")
    p_ml.add_argument("--confirm", action="store_true")

    return p


def main(argv: list[str] | None = None) -> int:
    apply_current_process_identity(SERVICE_ID, SERVICE_NAME)
    args = build_parser().parse_args(argv)
    vault = YouTubeVault()

    if args.cmd == "doctor":
        return _out(
            {
                "service_id": SERVICE_ID,
                "version": __version__,
                "canonical_url": f"{CANONICAL_URL}/",
                "vault": vault.get_stats(),
                "hosting": get_hosting_status(),
                "browser": get_browser_diagnostics(),
                "ecosystem": get_ecosystem_status(),
                "policy": load_policy().to_dict(),
            }
        )

    if args.cmd == "accounts":
        return _out({"accounts": vault.list_accounts()})

    if args.cmd == "channels":
        if args.action == "set-default":
            return _out({"channel": vault.set_default_channel(args.channel_id)})
        return _out({"channels": vault.list_channels(account_id=args.account_id)})

    if args.cmd == "connect":
        return _out(
            YouTubeBrowserController(vault=vault).connect_session(
                browser_id=args.browser,
                profile_directory=args.profile,
                account_hint=args.email,
            )
        )

    if args.cmd == "sync":
        api_client = YouTubeApiClient(vault=vault)
        use_api = args.transport == "api" or (args.transport == "auto" and args.account_id and api_client.has_credentials(args.account_id))
        if use_api:
            if args.surface == "channels":
                return _out(api_client.sync_my_channels(args.account_id))
            if args.surface == "comments":
                return _out(api_client.sync_comments(account_id=args.account_id, channel_id=args.channel_id, video_id=args.video_id, limit=args.limit))
            if args.surface == "playlists":
                return _out(api_client.sync_playlists(account_id=args.account_id, channel_id=args.channel_id, limit=args.limit))
            return _out(api_client.sync_channel_videos(account_id=args.account_id, channel_id=args.channel_id, limit=args.limit))
        return _out(
            YouTubeBrowserController(vault=vault).sync_surface(
                surface=args.surface,
                channel_id=args.channel_id,
                account_id=args.account_id,
                limit=args.limit,
            )
        )

    if args.cmd == "upload":
        dry_run = not bool(args.confirm)
        api_client = YouTubeApiClient(vault=vault)
        use_api = args.transport == "api" or (args.transport == "auto" and args.account_id and api_client.has_credentials(args.account_id))
        if use_api:
            return _out(
                api_client.upload_video(
                    account_id=args.account_id,
                    video_path=args.video_path,
                    title=args.title,
                    description=args.description,
                    channel_id=args.channel_id,
                    thumbnail_path=args.thumbnail,
                    playlist_id=args.playlist,
                    privacy_status=args.privacy,
                    publish_at=args.publish_at,
                    dry_run=dry_run,
                    confirm=bool(args.confirm),
                )
            )
        return _out(
            YouTubeBrowserController(vault=vault).upload_video_studio(
                video_path=args.video_path,
                title=args.title,
                description=args.description,
                channel_id=args.channel_id,
                account_id=args.account_id,
                thumbnail_path=args.thumbnail,
                playlist_title=args.playlist,
                privacy_status=args.privacy,
                publish_at=args.publish_at,
                dry_run=dry_run,
                confirm=bool(args.confirm),
            )
        )

    if args.cmd == "oembed":
        return _out(verify_video_oembed(args.video))

    if args.cmd == "thumbnail":
        return _out(prepare_thumbnail(args.source_path, output_path=args.output))

    if args.cmd == "search":
        return _out({"query": args.query, "results": vault.search(args.query, channel_id=args.channel_id, item_type=args.item_type, limit=args.limit)})

    if args.cmd == "import":
        return _out(import_youtube_takeout(args.source_path, vault=vault, account_id=args.account_id, channel_id=args.channel_id))

    if args.cmd == "export":
        return _out(vault.export_archive_bundle(channel_id=args.channel_id, label=args.label))

    if args.cmd == "watch":
        if args.action == "probe":
            return _out(
                vault.delta_probe_vault(
                    account_id=args.account_id or None,
                    channel_id=args.channel_id or None,
                    surface=args.surface or None,
                    limit=args.limit,
                    force=bool(args.force),
                )
            )
        return _out({"rules": vault.list_watch_rules()})

    if args.cmd == "policy":
        pol = load_policy()
        if args.action == "lock":
            pol.locked = True
            save_policy(pol, from_cli=True)
        elif args.action == "unlock":
            pol.locked = False
            save_policy(pol, from_cli=True)
        elif args.action == "read-only-on":
            pol.read_only_mode = True
            save_policy(pol, from_cli=True)
        elif args.action == "read-only-off":
            pol.read_only_mode = False
            save_policy(pol, from_cli=True)
        return _out(load_policy().to_dict())

    if args.cmd == "cadence":
        if args.action == "list":
            return _out({"cadences": vault.list_cadence_series()})
        if args.action == "items":
            s = vault.get_cadence_series(args.slug)
            if not s:
                return _out({"error": f"Cadence {args.slug!r} not found"})
            return _out({"cadence": s, "items": vault.list_cadence_items(s["cadence_id"])})
        if args.action == "plan":
            return _out(plan_and_enqueue_cadence(vault, slug=args.slug, start_after_iso=args.start_after, dry_run=True))
        if args.action == "enqueue":
            return _out(plan_and_enqueue_cadence(vault, slug=args.slug, start_after_iso=args.start_after, dry_run=not args.confirm, confirm=args.confirm))

    if args.cmd == "quota":
        return _out(vault.get_quota_summary(account_id=args.account_id))

    if args.cmd == "hosting":
        if args.action == "status":
            return _out(get_hosting_status(port=args.port))
        if args.action == "enable-intranet":
            return _out(enable_intranet(port=args.port))
        if args.action == "disable-intranet":
            return _out(disable_intranet(port=args.port))
        if args.action == "rotate-token":
            return _out(rotate_token(port=args.port))
        if args.action == "register":
            return _out(register_with_server_manager(port=args.port))
        if args.action == "open-dashboard":
            return _out(open_dashboard_window(port=args.port))
        if args.action == "start":
            serve_dashboard(port=args.port)
            return 0

    if args.cmd == "captions":
        api_client = YouTubeApiClient(vault=vault)
        if args.action == "list":
            if args.sync and args.account_id:
                return _out(api_client.list_captions(account_id=args.account_id, video_id=args.video_id, channel_id=args.channel_id))
            return _out({"video_id": args.video_id, "captions": vault.list_captions(video_id=args.video_id)})
        if args.action == "download":
            return _out(
                api_client.download_caption(
                    account_id=args.account_id,
                    caption_id=args.caption_id,
                    tfmt=args.tfmt,
                    video_id=args.video_id,
                    channel_id=args.channel_id,
                    output_path=args.output,
                )
            )
        dry_run = not bool(args.confirm)
        use_api = args.transport == "api" or (args.transport == "auto" and args.account_id and api_client.has_credentials(args.account_id))
        if use_api:
            return _out(
                api_client.insert_caption(
                    account_id=args.account_id,
                    video_id=args.video_id,
                    language=args.language,
                    caption_path=args.file,
                    name=args.name,
                    channel_id=args.channel_id,
                    dry_run=dry_run,
                    confirm=bool(args.confirm),
                )
            )
        return _out(
            YouTubeBrowserController(vault=vault).upload_captions_studio(
                video_id=args.video_id,
                language=args.language,
                caption_path=args.file,
                name=args.name,
                channel_id=args.channel_id,
                account_id=args.account_id,
                dry_run=dry_run,
                confirm=bool(args.confirm),
            )
        )

    if args.cmd == "multilingual":
        raw_pack = json.loads(Path(args.pack_json).expanduser().read_text(encoding="utf-8"))
        vid = args.video_id or str(raw_pack.get("video_id") or "")
        if args.action == "prepare":
            return _out(
                prepare_multilingual_video_package(
                    video_id=vid,
                    localizations=raw_pack.get("localizations"),
                    captions=raw_pack.get("captions"),
                    default_language=str(raw_pack.get("default_language") or "en"),
                    output_dir=args.output_dir or None,
                )
            )
        api_client = YouTubeApiClient(vault=vault)
        return _out(
            api_client.apply_youtube_translations(
                account_id=args.account_id,
                video_id=vid,
                localizations=raw_pack.get("localizations"),
                captions=raw_pack.get("captions"),
                default_language=str(raw_pack.get("default_language") or "en"),
                channel_id=args.channel_id,
                dry_run=not bool(args.confirm),
                confirm=bool(args.confirm),
            )
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
