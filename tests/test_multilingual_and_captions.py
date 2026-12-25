"""Comprehensive tests for SRT/VTT subtitle parsing, 10-locale translations, YouTube API v3 captions/localizations, and TWiN's Bridge Studio support."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from youtube_mcp import cli, server
from youtube_mcp.subtitles import (
    CANONICAL_BRAND_TERMS,
    TWIN_SUPPORTED_LANGUAGES,
    build_cues_from_script,
    convert_subtitles,
    format_srt,
    format_vtt,
    parse_srt,
    parse_vtt,
    prepare_multilingual_video_package,
    validate_translation_text,
)
from youtube_mcp.vault import YouTubeVault
from youtube_mcp.youtube_api import YouTubeApiClient, store_api_credentials


@pytest.fixture()
def yt_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setenv("ROSHI_SERVER_MANAGER_AUTO_REGISTER", "0")
    home = tmp_path / "roshi-yt-ml"
    monkeypatch.setenv("ROSHI_YOUTUBE_HOME", str(home))
    cfg = home / "state"
    vault_dir = home / "vault"
    vault = YouTubeVault(vault_dir=vault_dir, config_dir=cfg)
    store_api_credentials(
        account_id="acc_ml",
        access_token="ya29.test_access_token_for_ml_tests_123456",
        email="creator@example.com",
        vault=vault,
        config_dir=cfg,
    )
    vault.upsert_channel("UC_ML_CHANNEL_00001", account_id="acc_ml", title="TWiN Broadcast")
    vault.upsert_video(
        video_id="Il-S7IIbFO0",
        channel_id="UC_ML_CHANNEL_00001",
        account_id="acc_ml",
        title="KEMPO-100 Ep 1",
        description="0:00 Intro\n1:00 Jury",
    )
    return {"home": home, "cfg": cfg, "vault": vault}


def test_srt_vtt_roundtrip_and_script_cues() -> None:
    sections = [
        {"title": "Cold Open", "start_sec": 0.0, "duration_sec": 8.0, "text": "Welcome to KEMPO-100 by Augmented Intelligence and Captain JZ."},
        {"title": "Results", "start_sec": 8.0, "duration_sec": 8.0, "text": "Four independent international judges completed 400 blind audits locally."},
    ]
    cues = build_cues_from_script(sections)
    assert len(cues) >= 2
    assert cues[0]["start_ms"] == 0

    srt_txt = format_srt(cues)
    vtt_txt = format_vtt(cues)
    assert "00:00:00,000 -->" in srt_txt
    assert vtt_txt.startswith("WEBVTT")
    assert "00:00:00.000 -->" in vtt_txt

    parsed_srt = parse_srt(srt_txt)
    parsed_vtt = parse_vtt(vtt_txt)
    assert len(parsed_srt) == len(cues)
    assert len(parsed_vtt) == len(cues)
    assert convert_subtitles(srt_txt, target_format="vtt").startswith("WEBVTT")
    assert "-->" in convert_subtitles(vtt_txt, target_format="srt")

    # Markdown script timing parser
    md_script = "## Chapter 1: Opening (0:00)\nHello from Roshi and TWiN.\n\n## Chapter 2: Closing (0:12)\nThank you for watching.\n"
    md_cues = build_cues_from_script(md_script)
    assert len(md_cues) == 2
    assert md_cues[1]["start_ms"] >= 12_000


def test_translation_validation_and_10_locale_pack(tmp_path: Path) -> None:
    assert len(TWIN_SUPPORTED_LANGUAGES) == 10
    assert "Augmented Intelligence" in CANONICAL_BRAND_TERMS
    assert "Captain JZ" in CANONICAL_BRAND_TERMS

    # Em dash & PII rejection
    bad_em = validate_translation_text("Hello \u2014 world")
    assert bad_em["valid"] is False
    bad_pii = validate_translation_text("Contact test@example.com for details")
    assert bad_pii["valid"] is False

    # Build complete 10-locale pack
    locs = {}
    caps = {}
    for lang in TWIN_SUPPORTED_LANGUAGES:
        locs[lang] = {
            "title": f"[{lang}] KEMPO-100 Augmented Intelligence & Captain JZ",
            "description": f"[{lang}] TWiN Roshi KEMPO-100 Redress Sentinel PreCrisis BOSS Libraries.\n\n0:00 Intro",
        }
        caps[lang] = f"1\n00:00:00,000 --> 00:00:04,000\n[{lang}] Augmented Intelligence with Captain JZ.\n"

    out_dir = tmp_path / "pack"
    pack = prepare_multilingual_video_package(
        video_id="Il-S7IIbFO0",
        localizations=locs,
        captions=caps,
        required_brands=("Augmented Intelligence", "Captain JZ"),
        output_dir=out_dir,
    )
    assert pack["status"] == "valid"
    assert pack["validation"]["complete_10_locales"] is True
    assert (out_dir / "localizations.json").is_file()
    assert (out_dir / "captions" / "zh-Hans.srt").is_file()
    assert (out_dir / "captions" / "ar.vtt").is_file()


def test_youtube_api_localizations_and_captions_lifecycle(yt_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    vault: YouTubeVault = yt_env["vault"]
    api = YouTubeApiClient(vault=vault, config_dir=yt_env["cfg"])

    calls: list[tuple[str, str, dict[str, Any]]] = []

    class FakeResp:
        def __init__(self, payload: Any, status_code: int = 200, text_body: str = "") -> None:
            self._payload = payload
            self.status_code = status_code
            self.content = json.dumps(payload).encode("utf-8") if payload is not None else text_body.encode("utf-8")
            self.text = text_body

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

        def json(self) -> Any:
            return self._payload

    def fake_request(method: str, url: str, **kwargs: Any) -> FakeResp:
        calls.append((method, url, kwargs))
        if url.endswith("/videos") and method == "GET":
            return FakeResp(
                {
                    "items": [
                        {
                            "id": "Il-S7IIbFO0",
                            "snippet": {"channelId": "UC_ML_CHANNEL_00001", "title": "Orig", "description": "Orig", "categoryId": "28"},
                            "localizations": {},
                        }
                    ]
                }
            )
        if url.endswith("/videos") and method == "PUT":
            jb = kwargs["json"]
            return FakeResp({"id": "Il-S7IIbFO0", "snippet": {**jb["snippet"], "channelId": "UC_ML_CHANNEL_00001"}, "localizations": jb["localizations"]})
        if url.endswith("/playlists") and method == "GET":
            return FakeResp({"items": [{"id": "PL_1", "snippet": {"channelId": "UC_ML_CHANNEL_00001", "title": "PL", "description": "Desc"}, "localizations": {}}]})
        if url.endswith("/playlists") and method == "PUT":
            jb = kwargs["json"]
            return FakeResp({"id": "PL_1", "snippet": {**jb["snippet"], "channelId": "UC_ML_CHANNEL_00001"}, "localizations": jb["localizations"]})
        if url.endswith("/captions") and method == "GET":
            return FakeResp({"items": [{"id": "cap_en_1", "snippet": {"videoId": "Il-S7IIbFO0", "language": "en", "name": "English", "isDraft": False}}]})
        return FakeResp({"status": "ok"})

    def fake_post(url: str, **kwargs: Any) -> FakeResp:
        calls.append(("POST", url, kwargs))
        return FakeResp({"id": "cap_es_1", "snippet": {"videoId": "Il-S7IIbFO0", "language": "es", "name": "Español", "isDraft": False}})

    def fake_put(url: str, **kwargs: Any) -> FakeResp:
        calls.append(("PUT_UPLOAD", url, kwargs))
        return FakeResp({"id": "cap_es_1", "snippet": {"videoId": "Il-S7IIbFO0", "language": "es", "name": "Español", "isDraft": True}})

    def fake_get(url: str, **kwargs: Any) -> FakeResp:
        calls.append(("GET_RAW", url, kwargs))
        return FakeResp(None, text_body="1\n00:00:00,000 --> 00:00:02,000\nHola KEMPO-100.\n")

    monkeypatch.setattr(httpx, "request", fake_request)
    monkeypatch.setattr(httpx, "post", fake_post)
    monkeypatch.setattr(httpx, "put", fake_put)
    monkeypatch.setattr(httpx, "get", fake_get)

    # Dry-run preview first
    prev = api.update_video_localizations(
        account_id="acc_ml",
        video_id="Il-S7IIbFO0",
        localizations={"es": {"title": "Informe KEMPO-100", "description": "0:00 Intro"}},
    )
    assert prev["status"] == "dry_run_preview"
    assert len(calls) == 0

    # Live update_video_localizations + playlist localizations
    upd = api.update_video_localizations(
        account_id="acc_ml",
        video_id="Il-S7IIbFO0",
        localizations={"es": {"title": "Informe KEMPO-100", "description": "0:00 Intro"}},
        default_language="en",
        default_audio_language="en",
        dry_run=False,
        confirm=True,
    )
    assert upd["status"] == "updated"
    assert any(l["language"] == "es" for l in vault.list_localizations(resource_type="video", resource_id="Il-S7IIbFO0"))

    pl_upd = api.update_playlist_localizations(
        account_id="acc_ml",
        playlist_id="PL_1",
        localizations={"fr": {"title": "KEMPO France", "description": "Playlist"}},
        dry_run=False,
        confirm=True,
    )
    assert pl_upd["status"] == "updated"

    # Captions list, insert, update, download
    listed = api.list_captions(account_id="acc_ml", video_id="Il-S7IIbFO0")
    assert listed["caption_count"] == 1

    srt_file = tmp_path / "es.srt"
    srt_file.write_text("1\n00:00:00,000 --> 00:00:02,500\nBienvenidos a KEMPO-100.\n", encoding="utf-8")
    ins_prev = api.insert_caption(account_id="acc_ml", video_id="Il-S7IIbFO0", language="es", caption_path=str(srt_file))
    assert ins_prev["status"] == "dry_run_preview"

    ins = api.insert_caption(account_id="acc_ml", video_id="Il-S7IIbFO0", language="es", caption_path=str(srt_file), dry_run=False, confirm=True)
    assert ins["status"] == "uploaded"
    assert ins["caption"]["caption_id"] == "cap_es_1"

    cap_upd = api.update_caption(account_id="acc_ml", caption_id="cap_es_1", video_id="Il-S7IIbFO0", is_draft=True, caption_path=str(srt_file), dry_run=False, confirm=True)
    assert cap_upd["status"] == "updated"

    dl_out = tmp_path / "dl.srt"
    dl = api.download_caption(account_id="acc_ml", caption_id="cap_es_1", tfmt="srt", video_id="Il-S7IIbFO0", output_path=str(dl_out))
    assert dl["status"] == "downloaded" and dl["cue_count"] == 1 and dl_out.is_file()

    # Batch apply_youtube_translations
    batch_prev = api.apply_youtube_translations(
        account_id="acc_ml",
        video_id="Il-S7IIbFO0",
        localizations={"ja": {"title": "KEMPO-100 日本語", "description": "0:00 開始"}},
        captions={"ja": "1\n00:00:00,000 --> 00:00:02,000\nKEMPO-100へようこそ。\n"},
    )
    assert batch_prev["status"] == "dry_run_preview"
    batch_live = api.apply_youtube_translations(
        account_id="acc_ml",
        video_id="Il-S7IIbFO0",
        localizations={"ja": {"title": "KEMPO-100 日本語", "description": "0:00 開始"}},
        captions={"ja": "1\n00:00:00,000 --> 00:00:02,000\nKEMPO-100へようこそ。\n"},
        dry_run=False,
        confirm=True,
    )
    assert batch_live["status"] == "applied"
    assert len(vault.list_captions(video_id="Il-S7IIbFO0")) >= 2
    assert any(h["item_type"] == "localization" for h in vault.search("日本語"))


def test_studio_bridge_and_mcp_tools(yt_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    vault: YouTubeVault = yt_env["vault"]
    monkeypatch.setattr(server, "_VAULT", vault)
    monkeypatch.setattr(server._BROWSER, "vault", vault)
    monkeypatch.setattr(server._BROWSER, "config_dir", yt_env["cfg"])
    monkeypatch.setattr(server, "_API", YouTubeApiClient(vault=vault, config_dir=yt_env["cfg"]))

    # Bridge dry-run via server tools (force transport='bridge')
    res_loc = json.loads(
        server.update_youtube_localizations(
            video_id="Il-S7IIbFO0",
            localizations={"de": {"title": "KEMPO-100 Deutsch", "description": "0:00 Intro"}},
            channel_id="UC_ML_CHANNEL_00001",
            transport="bridge",
            dry_run=True,
        )
    )
    assert res_loc["status"] == "dry_run_preview"
    assert res_loc["transport"] == "twin_bridge_studio"

    res_cap = json.loads(
        server.upload_youtube_captions(
            video_id="Il-S7IIbFO0",
            language="de",
            caption_content="1\n00:00:00,000 --> 00:00:02,000\nWillkommen bei KEMPO-100.\n",
            channel_id="UC_ML_CHANNEL_00001",
            transport="bridge",
            dry_run=True,
        )
    )
    assert res_cap["status"] == "dry_run_preview"
    assert res_cap["transport"] == "twin_bridge_studio"

    # Mocked Bridge tab live execution
    class FakeTab:
        def show_indicator(self, _msg: str) -> None:
            return

        def evaluate(self, _script: str, *_args: Any) -> Any:
            return {"ok": True}

        def set_input_files(self, _selector: str, _path: str) -> None:
            return

        def clear_indicator(self) -> None:
            return

        def close(self) -> None:
            return

    class FakeClient:
        def new_tab(self, _url: str, active: bool = False) -> FakeTab:  # noqa: ARG002
            return FakeTab()

    monkeypatch.setattr(server._BROWSER, "_acquire_client", lambda *_a, **_kw: (FakeClient(), {"browser": "chrome", "profile_directory": "Default"}))
    monkeypatch.setattr("youtube_mcp.live_browser.time.sleep", lambda _s: None)

    live_cap = json.loads(
        server.upload_youtube_captions(
            video_id="Il-S7IIbFO0",
            language="fr",
            caption_content="1\n00:00:00,000 --> 00:00:02,000\nBienvenue.\n",
            channel_id="UC_ML_CHANNEL_00001",
            transport="bridge",
            dry_run=False,
            confirm=True,
        )
    )
    assert live_cap["status"] == "uploaded_studio"

    listed = json.loads(server.list_youtube_captions(video_id="Il-S7IIbFO0"))
    assert len(listed["captions"]) == 1

    pack_res = json.loads(
        server.prepare_youtube_multilingual_pack(
            video_id="Il-S7IIbFO0",
            localizations={"en": {"title": "KEMPO-100", "description": "0:00 Intro"}},
            script_text="## Opening (0:00)\nWelcome to KEMPO-100.",
            output_dir=str(tmp_path / "out_pack"),
        )
    )
    assert pack_res["video_id"] == "Il-S7IIbFO0"
    assert (tmp_path / "out_pack" / "captions" / "en.srt").is_file()

    # CLI parser smoke check
    ns = cli.build_parser().parse_args(["captions", "list", "--video-id", "Il-S7IIbFO0"])
    assert ns.cmd == "captions" and ns.action == "list"
