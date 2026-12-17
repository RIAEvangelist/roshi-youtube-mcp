"""CLI-lockable privacy, channel scope, ignore lists, redaction & outbound-mutation safety policy.

Stored strictly outside source repositories under `<TWiN/Roshi-MCP>/youtube/state/policy.json`.

Security invariants:
  - Outbound mutations (uploading videos/Shorts, updating metadata/thumbnails, adding/removing
    playlist items, posting or replying to comments, moderating/deleting comments, or enqueueing
    cadences) ALWAYS default to `dry_run=True` and require explicit `dry_run=False, confirm=True`
    — AND are completely blocked if `read_only_mode=True`.
  - Anti-spam / platform-respect guardrail: bulk automated comment spam, artificial views/likes/subs,
    or unreviewed mass mutations are strictly disallowed.
  - When locked from the CLI (`roshi-youtube-cli policy lock`), no AI agent can weaken ignore
    lists, redaction rules, `read_only_mode`, or allowed surfaces.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import SUPPORTED_SURFACES
from .config import ensure_private_dir, get_default_config_dir, get_shared_dir, tighten_file_permissions


class PolicyLockedError(PermissionError):
    """Raised when an MCP tool attempts to modify a CLI-locked YouTube privacy policy."""


class PolicyViolationError(PermissionError):
    """Raised when an operation is blocked by the local YouTube safety or privacy policy."""


def _load_shared_privacy_patterns() -> list[dict[str, str]]:
    """Load optional cross-MCP user redaction patterns from `<TWiN/Roshi-MCP>/shared/privacy_patterns.json`."""
    path = get_shared_dir() / "privacy_patterns.json"
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return [r for r in raw if isinstance(r, dict) and r.get("pattern")]
        if isinstance(raw, dict) and isinstance(raw.get("patterns"), list):
            return [r for r in raw["patterns"] if isinstance(r, dict) and r.get("pattern")]
    except Exception:
        pass
    return []


DEFAULT_REDACTION_PATTERNS: list[dict[str, str]] = [
    {"name": "google_oauth_access_token", "pattern": r"\bya29\.[A-Za-z0-9._\-]{20,}\b", "replacement": "[REDACTED-GOOGLE-TOKEN]"},
    {"name": "google_oauth_refresh_token", "pattern": r"\b1//[A-Za-z0-9._\-]{20,}\b", "replacement": "[REDACTED-GOOGLE-REFRESH]"},
    {"name": "google_api_key", "pattern": r"\bAIza[0-9A-Za-z_\-]{30,}\b", "replacement": "[REDACTED-GOOGLE-API-KEY]"},
    {"name": "google_client_secret", "pattern": r"\bGOCSPX-[A-Za-z0-9_\-]{18,}\b", "replacement": "[REDACTED-GOOGLE-CLIENT-SECRET]"},
    {"name": "google_sapisid_cookie", "pattern": r"(?i)\b(?:__Secure-[13]P)?SAPISID=[^;\s]+", "replacement": "SAPISID=[REDACTED-COOKIE]"},
    {"name": "google_sid_cookie", "pattern": r"(?i)\b(?:HSID|SSID|OSID|SID)=[^;\s]{12,}", "replacement": "SID=[REDACTED-COOKIE]"},
    {"name": "otp_code", "pattern": r"(?i)\b(?:confirmation|verification|security|login|pin)\s+code(?:\s+is)?[:\s]+(\d{4,8})\b", "replacement": "[REDACTED-2FA-CODE]"},
    {"name": "ssn", "pattern": r"\b\d{3}-\d{2}-\d{4}\b", "replacement": "[REDACTED-SSN]"},
    {"name": "card_number", "pattern": r"\b(?:\d[ -]*?){13,16}\b", "replacement": "[REDACTED-CARD]"},
]


@dataclass
class YouTubePolicy:
    locked: bool = False
    read_only_mode: bool = False
    require_dry_run_confirmation: bool = True
    require_explicit_channel_for_writes: bool = False
    max_batch_mutations: int = 5
    daily_quota_budget: int = 9000
    allowed_surfaces: list[str] = field(default_factory=lambda: list(SUPPORTED_SURFACES))
    ignored_accounts: list[str] = field(default_factory=list)
    ignored_channels: list[str] = field(default_factory=list)
    ignored_videos: list[str] = field(default_factory=list)
    ignored_authors: list[str] = field(default_factory=list)
    ignored_keywords: list[str] = field(default_factory=list)
    redaction_patterns: list[dict[str, str]] = field(
        default_factory=lambda: [dict(p) for p in DEFAULT_REDACTION_PATTERNS]
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "locked": bool(self.locked),
            "read_only_mode": bool(self.read_only_mode),
            "require_dry_run_confirmation": bool(self.require_dry_run_confirmation),
            "require_explicit_channel_for_writes": bool(self.require_explicit_channel_for_writes),
            "max_batch_mutations": int(max(1, min(20, self.max_batch_mutations))),
            "daily_quota_budget": int(max(100, min(1_000_000, self.daily_quota_budget))),
            "allowed_surfaces": [s for s in self.allowed_surfaces if s in SUPPORTED_SURFACES] or list(SUPPORTED_SURFACES),
            "ignored_accounts": list(self.ignored_accounts),
            "ignored_channels": list(self.ignored_channels),
            "ignored_videos": list(self.ignored_videos),
            "ignored_authors": list(self.ignored_authors),
            "ignored_keywords": list(self.ignored_keywords),
            "redaction_patterns": list(self.redaction_patterns),
        }

    def is_surface_allowed(self, surface: str) -> bool:
        s = str(surface or "").strip().lower()
        if not s:
            return True
        return s in {x.strip().lower() for x in self.allowed_surfaces}

    def assert_surface_allowed(self, surface: str) -> None:
        if surface and not self.is_surface_allowed(surface):
            raise PolicyViolationError(
                f"Surface {surface!r} is disabled in Roshi's YouTube MCP privacy policy."
            )

    def is_ignored(
        self,
        *,
        account_id: str = "",
        channel_id: str = "",
        video_id: str = "",
        author: str = "",
        text: str = "",
    ) -> bool:
        if account_id and account_id.strip().lower() in {a.strip().lower() for a in self.ignored_accounts}:
            return True
        if channel_id and channel_id.strip().lower() in {c.strip().lower() for c in self.ignored_channels}:
            return True
        if video_id and video_id.strip().lower() in {v.strip().lower() for v in self.ignored_videos}:
            return True
        if author:
            low_a = author.strip().lstrip("@").lower()
            for pat in self.ignored_authors:
                clean = pat.strip().lstrip("@").lower()
                if clean and (clean == low_a or clean in low_a):
                    return True
        if text:
            low_t = text.lower()
            for kw in self.ignored_keywords:
                clean = kw.strip().lower()
                if clean and clean in low_t:
                    return True
        return False

    def assert_allowed(
        self,
        *,
        surface: str = "",
        account_id: str = "",
        channel_id: str = "",
        video_id: str = "",
        author: str = "",
        text: str = "",
    ) -> None:
        if surface:
            self.assert_surface_allowed(surface)
        if self.is_ignored(
            account_id=account_id,
            channel_id=channel_id,
            video_id=video_id,
            author=author,
            text=text,
        ):
            raise PolicyViolationError(
                "Access blocked by local Roshi YouTube MCP privacy/ignore policy."
            )

    def assert_mutation_allowed(
        self,
        operation: str,
        *,
        surface: str = "",
        dry_run: bool = True,
        confirm: bool = False,
        account_id: str = "",
        channel_id: str = "",
        video_id: str = "",
        author: str = "",
    ) -> None:
        self.assert_allowed(
            surface=surface,
            account_id=account_id,
            channel_id=channel_id,
            video_id=video_id,
            author=author,
        )
        if not dry_run:
            if self.read_only_mode:
                raise PolicyViolationError(
                    f"Mutation {operation!r} blocked: Roshi's YouTube MCP is currently in read_only_mode."
                )
            if self.require_dry_run_confirmation and not confirm:
                raise PolicyViolationError(
                    f"Mutation {operation!r} requires explicit confirmation (dry_run=False, confirm=True) "
                    "after reviewing a dry_run preview."
                )

    def redact_text(self, text: str) -> str:
        out = str(text or "")
        if not out:
            return out
        patterns = list(self.redaction_patterns) + _load_shared_privacy_patterns()
        for rule in patterns:
            pat = str(rule.get("pattern") or "")
            rep = str(rule.get("replacement") or "[REDACTED]")
            if not pat:
                continue
            try:
                out = re.sub(pat, rep, out)
            except re.error:
                continue
        return out


def policy_path(config_dir: Path | None = None) -> Path:
    base = Path(config_dir or get_default_config_dir()).expanduser().resolve()
    return base / "policy.json"


def load_policy(config_dir: Path | None = None) -> YouTubePolicy:
    path = policy_path(config_dir)
    if not path.is_file():
        return YouTubePolicy()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return YouTubePolicy()
        allowed = [
            str(s).strip().lower()
            for s in raw.get("allowed_surfaces", list(SUPPORTED_SURFACES))
            if str(s).strip().lower() in SUPPORTED_SURFACES
        ]
        return YouTubePolicy(
            locked=bool(raw.get("locked", False)),
            read_only_mode=bool(raw.get("read_only_mode", False)),
            require_dry_run_confirmation=bool(raw.get("require_dry_run_confirmation", True)),
            require_explicit_channel_for_writes=bool(raw.get("require_explicit_channel_for_writes", False)),
            max_batch_mutations=int(max(1, min(20, raw.get("max_batch_mutations", 5)))),
            daily_quota_budget=int(max(100, min(1_000_000, raw.get("daily_quota_budget", 9000)))),
            allowed_surfaces=allowed or list(SUPPORTED_SURFACES),
            ignored_accounts=[str(x) for x in raw.get("ignored_accounts", []) if str(x).strip()],
            ignored_channels=[str(x) for x in raw.get("ignored_channels", []) if str(x).strip()],
            ignored_videos=[str(x) for x in raw.get("ignored_videos", []) if str(x).strip()],
            ignored_authors=[str(x) for x in raw.get("ignored_authors", []) if str(x).strip()],
            ignored_keywords=[str(x) for x in raw.get("ignored_keywords", []) if str(x).strip()],
            redaction_patterns=(
                [r for r in raw.get("redaction_patterns", []) if isinstance(r, dict) and r.get("pattern")]
                or [dict(p) for p in DEFAULT_REDACTION_PATTERNS]
            ),
        )
    except Exception:
        return YouTubePolicy()


def save_policy(policy: YouTubePolicy, config_dir: Path | None = None, *, from_cli: bool = False) -> YouTubePolicy:
    current = load_policy(config_dir)
    if current.locked and not from_cli:
        raise PolicyLockedError(
            "YouTube privacy policy is locked via CLI. Unlock it explicitly from `roshi-youtube-cli policy unlock`."
        )
    path = policy_path(config_dir)
    ensure_private_dir(path.parent)
    data = policy.to_dict()
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tighten_file_permissions(tmp)
    tmp.replace(path)
    tighten_file_permissions(path)
    return load_policy(config_dir)
