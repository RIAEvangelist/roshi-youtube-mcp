"""Zero-PII tests for cheap delta probing, Emissary cadence registration, and auto_star/auto_unstar hooks."""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any

from youtube_mcp import cli, roshi_ecosystem, server, watch_delta
from youtube_mcp.policy import YouTubePolicy, save_policy
from youtube_mcp.vault import YouTubeVault

EMISSARY_REQUIRED_KEYS = {
    "status",
    "checked_at",
    "elapsed_seconds",
    "checked_items",
    "skipped_items",
    "changed_items",
    "unseen_incoming",
    "unseen_ids",
    "any_changed",
    "new_activity",
    "errors",
}


def _make_vault(tmp_path: Path) -> YouTubeVault:
    return YouTubeVault(vault_dir=tmp_path / "vault", config_dir=tmp_path / "cfg")


def test_delta_hashing_and_diff_skip_unchanged() -> None:
    h1 = watch_delta.compute_delta_hash("Uploaded 3 hours ago Live now")
    h2 = watch_delta.compute_delta_hash("Uploaded 2 days ago Premiering now")
    assert len(h1) == 16
    assert h1 == h2

    prev = {"a": {"hash": h1}, "b": {"hash": "1111111111111111"}}
    curr = {"a": {"hash": h1}, "b": {"hash": "2222222222222222"}, "c": {"hash": h1}}
    diff = watch_delta.diff_delta_snapshots(prev, curr)
    assert diff["skipped_items"] == ["a"]
    assert diff["changed_items"] == ["b", "c"]
    assert diff["any_changed"] is True


def test_vault_delta_probe_lifecycle_and_privacy(tmp_path: Path) -> None:
    vault = _make_vault(tmp_path)
    save_policy(YouTubePolicy(ignored_channels=["UC_IGNORED_DEMO"]), vault.config_dir)

    vault.upsert_channel("UC_DEMO_1", account_id="acct_demo", title="Demo Channel", handle="@demo")
    vault.upsert_video(
        video_id="vid_demo_1",
        title="Demo Episode 1",
        channel_id="UC_DEMO_1",
        account_id="acct_demo",
        privacy_status="public",
    )
    vault.upsert_comment(
        comment_id="cmt_demo_1",
        video_id="vid_demo_1",
        channel_id="UC_DEMO_1",
        account_id="acct_demo",
        author_name="Viewer Demo",
        body="Awesome video!",
    )
    vault.upsert_video(
        video_id="vid_ignored",
        title="Hidden Channel Video",
        channel_id="UC_IGNORED_DEMO",
        account_id="acct_demo",
    )

    first = vault.delta_probe_vault(account_id="acct_demo")
    assert EMISSARY_REQUIRED_KEYS.issubset(first.keys())
    assert first["status"] == "ok"
    assert first["any_changed"] is True
    assert "comment:cmt_demo_1" in first["changed_items"]
    assert "video:vid_demo_1" in first["changed_items"]
    assert "channel:UC_DEMO_1" in first["changed_items"]
    assert all("UC_IGNORED_DEMO" not in json.dumps(item) for item in first["unseen_incoming"])

    second = vault.delta_probe_vault(account_id="acct_demo")
    assert second["any_changed"] is False
    assert second["new_activity"] is False
    assert second["changed_items"] == []
    assert set(second["skipped_items"]) == {"comment:cmt_demo_1", "video:vid_demo_1", "channel:UC_DEMO_1"}

    vault.upsert_comment(
        comment_id="cmt_demo_1",
        video_id="vid_demo_1",
        channel_id="UC_DEMO_1",
        account_id="acct_demo",
        author_name="Viewer Demo",
        body="Updated comment text!",
    )
    third = vault.delta_probe_vault(account_id="acct_demo")
    assert third["any_changed"] is True
    assert third["changed_items"] == ["comment:cmt_demo_1"]
    assert len(third["skipped_items"]) == 2


def test_emissary_registration_online_and_offline(monkeypatch: Any) -> None:
    assert roshi_ecosystem.CANONICAL_HOSTNAMES["roshi-emissary-mcp"] == "roshi.emissary.local"
    assert roshi_ecosystem._INTERNAL_FALLBACK_PORTS["roshi.emissary.local"] == 8810
    assert "roshi.emissary.local" in roshi_ecosystem.EMISSARY_URL

    monkeypatch.setattr(roshi_ecosystem, "_http_json", lambda *a, **k: None)
    off = watch_delta.maybe_register_emissary_cadence(True, account="acct_demo", target="UC_DEMO_1", rule_name="Comments")
    assert off["requested"] is True
    assert off["registered"] is False
    assert off["emissary_online"] is False
    assert "youtube_mcp.cli" in off["probe_command"]

    captured: list[tuple[str, str, dict[str, Any] | None]] = []

    def fake_http(method: str, url: str, payload: dict[str, Any] | None = None, timeout: float = 0.7) -> dict[str, Any]:
        captured.append((method, url, payload))
        if url.endswith("/api/v1/health"):
            return {"status": "ok"}
        return {"status": "configured", "channel": "youtube", "emancipated_agent": True, "polling_allowed": True}

    monkeypatch.setattr(roshi_ecosystem, "_http_json", fake_http)
    on = watch_delta.maybe_register_emissary_cadence({"baseline_seconds": 1800}, account="acct_demo", target="UC_DEMO_1")
    assert on["registered"] is True
    post_call = next(c for c in captured if c[0] == "POST")
    assert post_call[2] is not None and post_call[2]["channel"] == "youtube"


def test_auto_star_preservation_refcount_and_toggle_repersist(tmp_path: Path, monkeypatch: Any) -> None:
    vault = _make_vault(tmp_path)
    stars: dict[str, bool] = {"conv-pre": True, "conv-shared": False}

    def fake_cs(method: str, payload: dict[str, Any], **_: Any) -> dict[str, Any]:
        cid = str(payload["conversationId"])
        if method == "GetConversation":
            return {"annotations": {"starred": stars.get(cid, False)}}
        stars[cid] = bool((payload.get("annotations") or {}).get("starred"))
        return {"ok": True}

    monkeypatch.setattr(watch_delta, "_call_conversation_service", fake_cs)

    r_pre = vault.upsert_watch_rule(name="Pre", channel_id="UC_DEMO_1", auto_star=True, conversation_id="conv-pre")
    assert r_pre["autoStar"]["wasAlreadyStarred"] is True
    vault.toggle_watch_rule(r_pre["rule_id"], False)
    vault.delete_watch_rule(r_pre["rule_id"])
    assert stars["conv-pre"] is True

    r1 = vault.upsert_watch_rule(name="One", channel_id="UC_DEMO_1", auto_star=True, conversation_id="conv-shared")
    r2 = vault.upsert_watch_rule(name="Two", channel_id="UC_DEMO_1", auto_star=True, conversation_id="conv-shared")
    assert stars["conv-shared"] is True
    vault.toggle_watch_rule(r1["rule_id"], False)
    assert stars["conv-shared"] is True
    vault.toggle_watch_rule(r1["rule_id"], True)
    vault.delete_watch_rule(r2["rule_id"])
    assert stars["conv-shared"] is True

    vault.toggle_watch_rule(r1["rule_id"], False)
    assert stars["conv-shared"] is False
    saved = next(r for r in vault.list_watch_rules() if r["rule_id"] == r1["rule_id"])
    assert saved["autoStar"]["status"] == "unstarred"
    assert saved["autoStar"]["autoStarred"] is False

    vault.toggle_watch_rule(r1["rule_id"], True)
    assert stars["conv-shared"] is True
    vault.delete_watch_rule(r1["rule_id"])
    assert stars["conv-shared"] is False


def test_cli_watch_probe_and_mcp_tool_signature(tmp_path: Path, monkeypatch: Any, capsys: Any) -> None:
    ns = cli.build_parser().parse_args(["watch", "probe", "--account-id", "acct_demo", "--channel-id", "UC_DEMO_1", "--force"])
    assert ns.cmd == "watch" and ns.action == "probe" and ns.channel_id == "UC_DEMO_1" and ns.force is True

    sig = inspect.signature(server.manage_watch_rules)
    for param in ("cadence", "auto_star", "conversation_id", "limit", "force"):
        assert param in sig.parameters

    vault = _make_vault(tmp_path)
    monkeypatch.setattr(server, "_VAULT", vault)
    payload = json.loads(server.manage_watch_rules(action="delta_probe", channel_id="UC_DEMO_1"))
    assert EMISSARY_REQUIRED_KEYS.issubset(payload.keys())
    assert payload["status"] == "ok"

    monkeypatch.setattr(cli, "YouTubeVault", lambda: vault)
    assert cli.main(["watch", "probe"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "ok"
