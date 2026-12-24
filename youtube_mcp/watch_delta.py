"""Cheap SHA-256 delta probing, optional Emissary cadence registration, and
Antigravity conversation auto-star helpers for Roshi's YouTube MCP.

Pure-stdlib, Zero-PII module matching the Phase 1 `roshi-google-chat-mcp` contract:
- Normalizes volatile UI chrome & relative timestamps before SHA-256 delta hashing so
  periodic probes never emit false positives.
- Atomically persists delta snapshot maps and optional watch-rule metadata (`0600` on POSIX).
- Optionally registers adaptive burst channels with `roshi-emissary-mcp`
  (`https://roshi.emissary.local/api/v1/cadence/channel`) and optionally stars/unstars the
  owning Antigravity conversation (`ConversationService/GetConversation` + `UpdateConversation`)
  with pre-existing star preservation and shared-conversation refcounting.
- Separate from `youtube_mcp/cadence.py` (which owns local video-upload series schedules).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import urllib.request
from pathlib import Path
from typing import Any, Iterable, Mapping

from .roshi_ecosystem import register_emissary_cadence_channel

DEFAULT_CHANNEL = "youtube"
DEFAULT_LABEL = "YouTube"
DEFAULT_CLI_MODULE = "youtube_mcp.cli"

DEFAULT_BURST_OFFSETS: list[int] = [60 * i for i in range(1, 11)] + [900, 1200, 3000]
DEFAULT_BASELINE_SECONDS: int = 3600
DEFAULT_MIN_DELAY_SECONDS: int = 15
DEFAULT_PROBE_TIMEOUT_SECONDS: int = 90


def atomic_write_json(path: Path | str, data: Any, *, indent: int = 2, mode: int = 0o600) -> Path:
    """Atomically write JSON to disk with owner-only permissions on POSIX."""
    dest = Path(path).expanduser()
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=indent, ensure_ascii=False, sort_keys=False) + "\n", encoding="utf-8")
    os.replace(tmp, dest)
    if os.name != "nt":
        try:
            os.chmod(dest, mode)
        except OSError:
            pass
    return dest


def read_json_file(path: Path | str, default: Any = None) -> Any:
    dest = Path(path).expanduser()
    if not dest.is_file():
        return default
    try:
        return json.loads(dest.read_text(encoding="utf-8"))
    except Exception:
        return default


def normalize_text_for_hash(text: str) -> str:
    """Strip volatile UI chrome & relative timestamps before SHA-256 delta hashing."""
    cut = str(text or "")
    cut = re.sub(r"\b\d{1,2}:\d{2}\s*(AM|PM)\b", "<T>", cut, flags=re.IGNORECASE)
    cut = re.sub(
        r"\b\d+\s*(s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days|week|weeks|month|months)\s*(ago)?\b",
        "<T>",
        cut,
        flags=re.IGNORECASE,
    )
    cut = re.sub(r"\b(Just now|Premiering now|Live now)\b", "<T>", cut, flags=re.IGNORECASE)
    cut = re.sub(r"\s+", " ", cut).strip()
    return cut


def compute_delta_hash(text: str, *, window_chars: int = 800) -> str:
    """Compute a stable 16-hex SHA-256 delta hash over normalized text."""
    norm = normalize_text_for_hash(text)
    window = norm[-window_chars:] if window_chars > 0 and len(norm) > window_chars else norm
    return hashlib.sha256(window.encode("utf-8", errors="ignore")).hexdigest()[:16]


def compute_item_signature(item: Mapping[str, Any], fields: Iterable[str] | None = None) -> str:
    """Compute a deterministic 16-hex SHA-256 signature for a normalized vault record."""
    keys = list(fields) if fields is not None else sorted(str(k) for k in item.keys())
    canon: dict[str, Any] = {}
    for k in keys:
        val = item.get(k)
        if isinstance(val, str):
            canon[k] = normalize_text_for_hash(val)
        elif isinstance(val, (int, float, bool)) or val is None:
            canon[k] = val
        else:
            canon[k] = normalize_text_for_hash(json.dumps(val, sort_keys=True, default=str))
    raw = json.dumps(canon, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()[:16]


def compute_surface_signature(items: Iterable[Mapping[str, Any]], *, id_key: str = "id") -> str:
    """Compute a deterministic 16-hex SHA-256 signature over a collection of records."""
    pairs: list[str] = []
    for item in items:
        item_id = str(item.get(id_key) or "")
        item_sig = str(item.get("hash") or "") or compute_item_signature(item)
        pairs.append(f"{item_id}:{item_sig}")
    pairs.sort()
    return hashlib.sha256("\n".join(pairs).encode("utf-8", errors="ignore")).hexdigest()[:16]


def diff_delta_snapshots(
    previous: Mapping[str, Mapping[str, Any]] | None,
    current: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Compare previous and current `{item_id: {"hash": ..., ...}}` snapshot maps."""
    prev = previous if isinstance(previous, Mapping) else {}
    checked_items: list[str] = []
    skipped_items: list[str] = []
    changed_items: list[str] = []
    added_items: list[str] = []
    modified_items: list[str] = []

    for key in sorted(current.keys()):
        checked_items.append(key)
        cur_hash = str((current.get(key) or {}).get("hash") or "")
        prev_entry = prev.get(key)
        prev_hash = str(prev_entry.get("hash") or "") if isinstance(prev_entry, Mapping) else ""
        if not prev_hash:
            added_items.append(key)
            changed_items.append(key)
        elif cur_hash != prev_hash:
            modified_items.append(key)
            changed_items.append(key)
        else:
            skipped_items.append(key)

    removed_items = sorted(k for k in prev.keys() if k not in current)
    return {
        "checked_items": checked_items,
        "skipped_items": skipped_items,
        "changed_items": changed_items,
        "added_items": added_items,
        "modified_items": modified_items,
        "removed_items": removed_items,
        "any_changed": bool(changed_items or removed_items),
        "new_activity": bool(changed_items),
    }


def _safe_scope(scope: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", (scope or "default").strip()).strip("_") or "default"


def default_delta_snapshot_path(state_dir: Path | str, scope: str = "default") -> Path:
    return Path(state_dir).expanduser() / f"delta_probe_snapshots_{_safe_scope(scope)}.json"


def load_delta_snapshots(path: Path | str) -> dict[str, dict[str, Any]]:
    raw = read_json_file(path, default={})
    if not isinstance(raw, dict):
        return {}
    return {str(k): dict(v) for k, v in raw.items() if isinstance(v, dict)}


def save_delta_snapshots(path: Path | str, snapshots: Mapping[str, Mapping[str, Any]]) -> Path:
    clean = {str(k): dict(v) for k, v in snapshots.items() if isinstance(v, Mapping)}
    return atomic_write_json(path, clean, indent=2, mode=0o600)


def default_rule_meta_path(state_dir: Path | str) -> Path:
    return Path(state_dir).expanduser() / "watch_rule_meta.json"


def load_rule_meta(path: Path | str) -> dict[str, dict[str, Any]]:
    raw = read_json_file(path, default={})
    if not isinstance(raw, dict):
        return {}
    return {str(k): dict(v) for k, v in raw.items() if isinstance(v, dict)}


def save_rule_meta(path: Path | str, meta: Mapping[str, Mapping[str, Any]]) -> Path:
    clean = {str(k): dict(v) for k, v in meta.items() if isinstance(v, Mapping)}
    return atomic_write_json(path, clean, indent=2, mode=0o600)


def build_default_probe_command(
    *,
    account: str | None = None,
    target: str | None = None,
    target_flag: str = "--channel-id",
    cli_module: str = DEFAULT_CLI_MODULE,
    extra_args: Iterable[str] = (),
) -> list[str]:
    """Build the default headless delta probe command registered with `roshi-emissary-mcp`."""
    cmd = [sys.executable, "-m", cli_module, "watch", "probe"]
    if account and str(account).strip():
        cmd.extend(["--account-id", str(account).strip()])
    if target and str(target).strip() and str(target).strip().lower() != "all":
        cmd.extend([target_flag, str(target).strip()])
    for arg in extra_args:
        s = str(arg).strip()
        if s:
            cmd.append(s)
    return cmd


def maybe_register_emissary_cadence(
    cadence_spec: bool | Mapping[str, Any] | None,
    *,
    channel: str = DEFAULT_CHANNEL,
    label: str = DEFAULT_LABEL,
    account: str | None = None,
    target: str | None = None,
    target_flag: str = "--channel-id",
    rule_name: str = "",
    cli_module: str = DEFAULT_CLI_MODULE,
    extra_args: Iterable[str] = (),
) -> dict[str, Any]:
    """Optionally register an adaptive burst polling channel in `roshi-emissary-mcp`."""
    if not cadence_spec:
        return {"requested": False, "registered": False}

    cfg: dict[str, Any] = dict(cadence_spec) if isinstance(cadence_spec, Mapping) else {}
    eff_channel = str(cfg.get("channel") or channel).strip().lower() or DEFAULT_CHANNEL
    default_lbl = f"{label} ({rule_name})" if rule_name else label
    eff_label = str(cfg.get("label") or default_lbl).strip()
    offsets = cfg.get("burst_offsets")
    if offsets is None:
        burst_offsets = list(DEFAULT_BURST_OFFSETS)
    else:
        burst_offsets = [int(x) for x in offsets if int(x) > 0]
    baseline_seconds = int(cfg.get("baseline_seconds") or DEFAULT_BASELINE_SECONDS)
    min_delay_seconds = int(cfg.get("min_delay_seconds") or DEFAULT_MIN_DELAY_SECONDS)
    probe_timeout_seconds = (
        int(cfg["probe_timeout_seconds"])
        if cfg.get("probe_timeout_seconds") is not None
        else DEFAULT_PROBE_TIMEOUT_SECONDS
    )
    eff_account = str(account or cfg.get("account") or "").strip()
    probe_command = cfg.get("probe_command")
    if probe_command is None:
        probe_command = build_default_probe_command(
            account=eff_account or None,
            target=target,
            target_flag=target_flag,
            cli_module=cli_module,
            extra_args=extra_args,
        )
    elif isinstance(probe_command, list):
        probe_command = [str(x) for x in probe_command if str(x).strip()]
    else:
        probe_command = []

    res = register_emissary_cadence_channel(
        channel=eff_channel,
        label=eff_label,
        account=eff_account,
        burst_offsets=burst_offsets,
        baseline_seconds=baseline_seconds,
        min_delay_seconds=min_delay_seconds,
        enabled=bool(cfg.get("enabled", True)),
        probe_command=probe_command,
        probe_timeout_seconds=probe_timeout_seconds,
    )
    return {
        "requested": True,
        "channel": eff_channel,
        "baseline_seconds": baseline_seconds,
        "burst_offsets": burst_offsets,
        "min_delay_seconds": min_delay_seconds,
        "probe_command": probe_command,
        **res,
    }


def _call_conversation_service(
    method: str,
    payload: dict[str, Any],
    *,
    ls_address: str = "",
    csrf_token: str = "",
) -> dict[str, Any] | None:
    addr = (ls_address or os.environ.get("ANTIGRAVITY_LS_ADDRESS") or "").strip()
    csrf = (csrf_token or os.environ.get("ANTIGRAVITY_CSRF_TOKEN") or "").strip()
    if not addr or not csrf:
        return None
    host = addr.split(":", 1)[0].strip().lower()
    if host not in ("127.0.0.1", "localhost", "::1", "[::1]"):
        return None
    url = f"http://{addr}/product.v1.ConversationService/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf,
        },
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=5.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def maybe_star_conversation(
    conversation_id: str | None = None,
    *,
    starred: bool = True,
    ls_address: str = "",
    csrf_token: str = "",
) -> dict[str, Any]:
    """Star or unstar an Antigravity conversation via `ConversationService/UpdateConversation`.

    Degrades gracefully outside Antigravity (`status='skipped'`). Preserves `was_already_starred`
    so disabling or deleting a rule never clears a user-set star.
    """
    cid = str(conversation_id or os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip()
    if not cid:
        return {"status": "skipped", "reason": "missing_conversation_id"}
    try:
        if starred:
            current = _call_conversation_service(
                "GetConversation",
                {"conversationId": cid},
                ls_address=ls_address,
                csrf_token=csrf_token,
            )
            if current is None:
                return {"status": "skipped", "reason": "no_ls_env", "conversation_id": cid}
            was_starred = bool((current.get("annotations") or {}).get("starred"))
            if not was_starred:
                _call_conversation_service(
                    "UpdateConversation",
                    {"conversationId": cid, "annotations": {"starred": True}},
                    ls_address=ls_address,
                    csrf_token=csrf_token,
                )
            return {
                "status": "starred",
                "conversation_id": cid,
                "was_already_starred": was_starred,
                "changed": not was_starred,
            }

        res = _call_conversation_service(
            "UpdateConversation",
            {"conversationId": cid, "annotations": {"starred": False}},
            ls_address=ls_address,
            csrf_token=csrf_token,
        )
        if res is None:
            return {"status": "skipped", "reason": "no_ls_env", "conversation_id": cid}
        return {"status": "unstarred", "conversation_id": cid, "changed": True}
    except Exception as exc:
        return {"status": "error", "conversation_id": cid, "error": str(exc)}


def _rule_key(rule: Mapping[str, Any]) -> str:
    return str(rule.get("rule_id") or rule.get("id") or "").strip()


def _rule_auto_star(rule: Mapping[str, Any]) -> Mapping[str, Any]:
    top = rule.get("autoStar")
    if isinstance(top, Mapping):
        return top
    nested = rule.get("meta")
    if isinstance(nested, Mapping) and isinstance(nested.get("autoStar"), Mapping):
        return nested["autoStar"]
    return {}


def should_unstar_for_rule(rules: Iterable[Mapping[str, Any]], target: Mapping[str, Any]) -> str:
    """Return `conversation_id` to unstar ONLY if this rule added the star and no other enabled rule shares it."""
    meta = _rule_auto_star(target)
    if not meta.get("enabled") or not meta.get("autoStarred") or meta.get("wasAlreadyStarred"):
        return ""
    cid = str(meta.get("conversationId") or "").strip()
    if not cid:
        return ""
    target_id = _rule_key(target)
    for other in rules:
        if target_id and _rule_key(other) == target_id:
            continue
        if not other.get("enabled", True):
            continue
        ometa = _rule_auto_star(other)
        if ometa.get("enabled") and str(ometa.get("conversationId") or "").strip() == cid:
            return ""
    return cid


def make_auto_star_meta(
    conversation_id: str | None = None,
    *,
    ls_address: str = "",
    csrf_token: str = "",
) -> dict[str, Any]:
    """Attempt to star a conversation and return the persisted `autoStar` metadata record."""
    s_res = maybe_star_conversation(
        conversation_id,
        starred=True,
        ls_address=ls_address,
        csrf_token=csrf_token,
    )
    return {
        "enabled": True,
        "conversationId": str(s_res.get("conversation_id") or conversation_id or ""),
        "status": str(s_res.get("status") or ""),
        "wasAlreadyStarred": bool(s_res.get("was_already_starred", False)),
        "autoStarred": bool(s_res.get("changed", False)),
    }
