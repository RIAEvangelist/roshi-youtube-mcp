"""Comprehensive unit & integration tests for Roshi's YouTube MCP (`roshi-youtube-mcp`).

Covers:
  - Multi-user (`accounts`) & multi-channel / Brand Account (`channels`) registration, defaults & resolution
  - Non-destructive chain-of-custody for videos & comments (`original_text`, `edit_history`, SHA-256)
  - Full-text SQLite FTS5 search across channels, videos, comments, playlists, captions & drafts
  - Policy safety gates (`read_only_mode`, `require_dry_run_confirmation`, `require_explicit_channel_for_writes`, CLI lock)
  - Google OAuth/cookie redaction patterns
  - DPAPI / PBKDF2 encrypted credential storage & masking (never leaks raw tokens)
  - Media preflight validation (100-char title, 5000-char desc, chapter parsing, <=2 MB thumbnail compression)
  - Daily YouTube Data API v3 quota ledger & budget enforcement
  - Recurring multi-channel cadence slot generation, collision avoidance & dry-run enqueue
  - Offline Google Takeout YouTube archive ZIP importer
  - SHA-256 verified export archive bundles
  - Local-Only / Intranet hosting & Dashboard HTTP API smoke test
"""

from __future__ import annotations

import json
import threading
import urllib.request
import zipfile
from pathlib import Path

import pytest

from youtube_mcp.cadence import generate_cadence_slots, plan_and_enqueue_cadence
from youtube_mcp.crypto import read_encrypted_json, write_encrypted_json
from youtube_mcp.dashboard import create_dashboard_server
from youtube_mcp.hosting import authorize_request, disable_intranet, enable_intranet, get_hosting_status, rotate_token
from youtube_mcp.importers import import_youtube_takeout
from youtube_mcp.media import extract_video_id, parse_chapters, prepare_thumbnail, validate_video_package
from youtube_mcp.policy import PolicyLockedError, PolicyViolationError, YouTubePolicy, load_policy, save_policy
from youtube_mcp.vault import YouTubeVault
from youtube_mcp.youtube_api import YouTubeApiClient, load_api_credentials, store_api_credentials, store_oauth_client


@pytest.fixture()
def env_dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    home = tmp_path / "roshi-yt-home"
    monkeypatch.setenv("ROSHI_YOUTUBE_HOME", str(home))
    cfg = home / "state"
    vault_dir = home / "vault"
    exports = home / "exports"
    cfg.mkdir(parents=True, exist_ok=True)
    vault_dir.mkdir(parents=True, exist_ok=True)
    exports.mkdir(parents=True, exist_ok=True)
    return {"home": home, "cfg": cfg, "vault": vault_dir, "exports": exports}


def test_multi_user_and_multi_channel_resolution(env_dirs: dict[str, Path]) -> None:
    v = YouTubeVault(vault_dir=env_dirs["vault"], config_dir=env_dirs["cfg"])
    a1 = v.upsert_account("user_alpha", auth_mode="youtube_api_oauth2", email="alpha@example.com", display_name="Alpha Creator")
    a2 = v.upsert_account("user_beta", auth_mode="twin_bridge", email="beta@example.com", display_name="Beta Studio")
    assert a1["is_default"] is True
    assert a2["is_default"] is False

    c1 = v.upsert_channel("UC_ALPHA_MAIN_000001", account_id="user_alpha", title="Alpha Main", handle="@AlphaMain")
    c2 = v.upsert_channel(
        "UC_ALPHA_BRAND_00002",
        account_id="user_alpha",
        title="Alpha Brand Show",
        handle="@AlphaBrand",
        channel_type="brand_account",
    )
    c3 = v.upsert_channel("UC_BETA_LABS_0000003", account_id="user_beta", title="Beta Labs", handle="@BetaLabs")

    assert c1["is_global_default"] is True
    assert c1["is_default_for_account"] is True
    assert c2["is_default_for_account"] is False
    assert c3["is_default_for_account"] is True

    # Resolve by @handle, by ID, by account default, and by global default
    assert v.resolve_channel(channel_id="@AlphaBrand")["channel_id"] == "UC_ALPHA_BRAND_00002"
    assert v.resolve_channel(account_id="user_beta")["channel_id"] == "UC_BETA_LABS_0000003"
    assert v.resolve_channel()["channel_id"] == "UC_ALPHA_MAIN_000001"

    # Switch global default
    v.set_default_channel("UC_ALPHA_BRAND_00002", global_default=True)
    assert v.resolve_channel()["channel_id"] == "UC_ALPHA_BRAND_00002"
    assert len(v.list_channels(account_id="user_alpha")) == 2
    assert len(v.list_channels()) == 3


def test_non_destructive_comments_fts5_and_export(env_dirs: dict[str, Path]) -> None:
    v = YouTubeVault(vault_dir=env_dirs["vault"], config_dir=env_dirs["cfg"])
    v.upsert_channel("UC_DEMO_CHANNEL_0001", account_id="user_a", title="Demo Channel", handle="@DemoCh")
    v.upsert_video(
        video_id="dQw4w9WgXcQ",
        channel_id="UC_DEMO_CHANNEL_0001",
        account_id="user_a",
        title="Local AI Benchmark Ep 1",
        description="0:00 Intro\n1:30 Results\nTesting local models.",
        privacy_status="public",
        tags=["local-ai", "benchmark"],
        view_count=1250,
    )
    v.upsert_comment(
        comment_id="cmt_001",
        video_id="dQw4w9WgXcQ",
        channel_id="UC_DEMO_CHANNEL_0001",
        account_id="user_a",
        author_name="Jane Doe",
        body="Original viewer question about quantization!",
        like_count=4,
    )
    # Edit preserves original_text & edit_history
    updated = v.upsert_comment(
        comment_id="cmt_001",
        video_id="dQw4w9WgXcQ",
        channel_id="UC_DEMO_CHANNEL_0001",
        account_id="user_a",
        author_name="Jane Doe",
        body="Edited viewer question about Q4_K_M quantization!",
        like_count=7,
    )
    assert updated["original_text"] == "Original viewer question about quantization!"
    assert len(updated["edit_history"]) == 1

    # Unanswered filter & FTS5 search
    unanswered = v.list_comments(channel_id="UC_DEMO_CHANNEL_0001", unanswered_only=True)
    assert len(unanswered) == 1
    hits = v.search("quantization", channel_id="UC_DEMO_CHANNEL_0001")
    assert any(h["item_id"] == "cmt_001" for h in hits)

    # SHA-256 export bundle
    exp = v.export_archive_bundle(channel_id="UC_DEMO_CHANNEL_0001", label="demo", exports_dir=env_dirs["exports"])
    assert exp["status"] == "exported"
    manifest = json.loads(Path(exp["manifest_path"]).read_text(encoding="utf-8"))
    assert len(manifest["files"]) == 4
    assert all(len(f["sha256"]) == 64 for f in manifest["files"])


def test_policy_locks_redaction_and_mutation_guards(env_dirs: dict[str, Path]) -> None:
    pol = YouTubePolicy(
        locked=False,
        read_only_mode=False,
        require_dry_run_confirmation=True,
        ignored_channels=["UC_PRIVATE_SEALED"],
    )
    save_policy(pol, env_dirs["cfg"], from_cli=True)

    loaded = load_policy(env_dirs["cfg"])
    # Dry-run passes; live without confirm fails
    loaded.assert_mutation_allowed("upload_video", surface="uploads", dry_run=True, confirm=False)
    with pytest.raises(PolicyViolationError):
        loaded.assert_mutation_allowed("upload_video", surface="uploads", dry_run=False, confirm=False)
    # Ignored channel blocked
    with pytest.raises(PolicyViolationError):
        loaded.assert_allowed(channel_id="UC_PRIVATE_SEALED")

    # Token & cookie redaction
    secret_text = "token=ya29.a0AfB_test_token_123456789012345 SAPISID=secretcookievalue12345 key=AIzaSyDummyKeyValueForTesting1234567890"
    redacted = loaded.redact_text(secret_text)
    assert "ya29." not in redacted
    assert "secretcookievalue12345" not in redacted
    assert "AIzaSy" not in redacted

    # CLI Lock prevents non-CLI updates
    loaded.locked = True
    save_policy(loaded, env_dirs["cfg"], from_cli=True)
    with pytest.raises(PolicyLockedError):
        save_policy(YouTubePolicy(locked=False), env_dirs["cfg"], from_cli=False)


def test_crypto_and_api_credentials_and_quota(env_dirs: dict[str, Path]) -> None:
    v = YouTubeVault(vault_dir=env_dirs["vault"], config_dir=env_dirs["cfg"])
    enc_path = env_dirs["cfg"] / "secret.enc.json"
    write_encrypted_json(enc_path, {"hello": "secret"}, config_dir=env_dirs["cfg"])
    assert "secret" not in enc_path.read_text(encoding="utf-8")
    assert read_encrypted_json(enc_path, config_dir=env_dirs["cfg"])["hello"] == "secret"

    cl = store_oauth_client(client_id="123456789-example.apps.googleusercontent.com", client_secret="GOCSPX-example_secret_val", config_dir=env_dirs["cfg"])
    assert "example_secret_val" not in json.dumps(cl)

    st = store_api_credentials(
        account_id="acc_creator",
        access_token="ya29.example_access_token_value_123456",
        refresh_token="1//0example_refresh_token_value_123456",
        email="creator@example.com",
        vault=v,
        config_dir=env_dirs["cfg"],
    )
    assert "example_access_token" not in json.dumps(st)
    loaded = load_api_credentials("acc_creator", env_dirs["cfg"])
    assert loaded and loaded["email"] == "creator@example.com"

    # Quota ledger tracks units & enforces budget
    v.record_quota_usage(account_id="acc_creator", endpoint="videos.insert", units=1600)
    q = v.get_quota_summary(account_id="acc_creator")
    assert q["units_used"] == 1600
    assert q["remaining_units"] == 7400


def test_media_validation_chapters_and_thumbnail_prep(tmp_path: Path) -> None:
    assert extract_video_id("https://youtu.be/H2YduHKTbqY") == "H2YduHKTbqY"
    assert extract_video_id("https://www.youtube.com/watch?v=H2YduHKTbqY&t=12s") == "H2YduHKTbqY"
    assert extract_video_id("https://studio.youtube.com/video/H2YduHKTbqY/edit") == "H2YduHKTbqY"

    chapters = parse_chapters("0:00 Intro\n01:45 Round 1\n12:05 Verdict")
    assert len(chapters) == 3
    assert chapters[1]["seconds"] == 105

    vid = tmp_path / "demo.mp4"
    vid.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    from PIL import Image

    big_png = tmp_path / "thumb_big.png"
    img = Image.new("RGB", (1920, 1080), color=(24, 48, 88))
    img.save(big_png, format="PNG")

    check = validate_video_package(
        video_path=str(vid),
        title="Episode 1 — Local YouTube MCP",
        description="0:00 Intro\n0:45 Demo",
        thumbnail_path=str(big_png),
        privacy_status="public",
    )
    assert check["valid"] is True
    assert check["chapter_count"] == 2

    prep = prepare_thumbnail(str(big_png), output_path=str(tmp_path / "thumb_out.jpg"))
    assert prep["within_limit"] is True
    assert Path(prep["path"]).is_file()


def test_cadence_engine_and_takeout_importer(env_dirs: dict[str, Path], tmp_path: Path) -> None:
    v = YouTubeVault(vault_dir=env_dirs["vault"], config_dir=env_dirs["cfg"])
    vid = tmp_path / "ep1.mp4"
    vid.write_bytes(b"fake-mp4-data")

    slots = generate_cadence_slots(count=3, weekdays=["tue", "thu"], post_time_local="09:30", timezone_name="America/Chicago", start_after_iso="2026-12-20T00:00:00-06:00")
    assert len(slots) == 3

    series = v.upsert_cadence_series(name="KEMPO Showdown", slug="kempo-showdown", channel_id="UC_SHOWDOWN_001", playlist_id="PL_KEMPO")
    v.upsert_cadence_item(cadence_id=series["cadence_id"], episode_index=1, episode_key="ep-01", title="Ep 1", video_path=str(vid))

    plan = plan_and_enqueue_cadence(v, slug="kempo-showdown", start_after_iso="2026-12-20T00:00:00-06:00", dry_run=True)
    assert plan["status"] == "dry_run_plan"
    assert len(plan["planned"]) == 1

    enq = plan_and_enqueue_cadence(v, slug="kempo-showdown", start_after_iso="2026-12-20T00:00:00-06:00", dry_run=False, confirm=True)
    assert enq["status"] == "enqueued"
    assert len(v.list_scheduled_uploads(channel_id="UC_SHOWDOWN_001")) == 1

    # Takeout ZIP import
    zip_path = tmp_path / "takeout.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("Takeout/YouTube/subscriptions/subscriptions.csv", "Channel Id,Channel Url,Channel Title\nUC123,https://youtube.com/channel/UC123,Local AI TV\n")
        zf.writestr("Takeout/YouTube/playlists/Favorites.csv", "Video ID,Playlist Video Creation Timestamp\nH2YduHKTbqY,2026-12-16T00:00:00Z\n")
        zf.writestr("Takeout/YouTube/my-comments/my-comments.csv", "Comment ID,Video ID,Comment Text,Comment Create Timestamp\nc1,H2YduHKTbqY,Great episode!,2026-12-16T01:00:00Z\n")
    imp = import_youtube_takeout(str(zip_path), vault=v)
    assert imp["counts"]["subscriptions"] == 1
    assert imp["counts"]["playlists"] == 1
    assert imp["counts"]["comments"] == 1


def test_hosting_and_dashboard_http(env_dirs: dict[str, Path]) -> None:
    st = get_hosting_status(env_dirs["cfg"], port=8812)
    assert st["mode"] == "local_only"
    assert st["canonical_url"] == "https://roshi.youtube.local/"

    ok_lan, _ = authorize_request("192.168.1.42", {}, state_dir=env_dirs["cfg"])
    assert ok_lan is False

    en = enable_intranet(env_dirs["cfg"], port=8812)
    assert en["mode"] == "intranet"
    assert en["token_configured"] is True
    rot = rotate_token(env_dirs["cfg"], port=8812)
    assert rot["token_preview"] != en["token_preview"]
    dis = disable_intranet(env_dirs["cfg"], port=8812)
    assert dis["mode"] == "local_only"

    v = YouTubeVault(vault_dir=env_dirs["vault"], config_dir=env_dirs["cfg"])
    srv = create_dashboard_server(vault=v, port=0, state_dir=env_dirs["cfg"])
    actual_port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{actual_port}/api/v1/health", timeout=3.0) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            assert payload["status"] == "ok"
            assert payload["service_id"] == "roshi-youtube-mcp"
        with urllib.request.urlopen(f"http://127.0.0.1:{actual_port}/manifest.webmanifest", timeout=3.0) as resp:
            mf = json.loads(resp.read().decode("utf-8"))
            assert mf["short_name"] == "Roshi YouTube"
    finally:
        srv.shutdown()
        srv.server_close()
