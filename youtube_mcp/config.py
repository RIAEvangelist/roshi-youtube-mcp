"""Configuration and unified OS-native TWiN/Roshi storage paths for Roshi's YouTube MCP.

Storage Standard (`TWiN/Roshi-MCP`):
  - Windows: `%LOCALAPPDATA%\\TWiN\\Roshi-MCP\\youtube\\` (`state/`, `vault/`, `exports/`, `logs/`, `media/`)
  - macOS:   `~/Library/Application Support/TWiN/Roshi-MCP/youtube/`
  - Linux:   `${XDG_DATA_HOME:-~/.local/share}/TWiN/Roshi-MCP/youtube/`
  - Shared:  `<root>/shared/` (`auth_preferences.json`, `privacy_patterns.json`, `twin_bridge_auth.json`)
  - Overridable via `TWIN_ROSHI_HOME` or `ROSHI_YOUTUBE_HOME`.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from . import CANONICAL_HOSTNAME, DEFAULT_DASHBOARD_PORT, DEFAULT_MCP_HTTP_PORT

YOUTUBE_DATA_API_BASE = os.environ.get(
    "ROSHI_YOUTUBE_DATA_API_BASE",
    "https://www.googleapis.com/youtube/v3",
).rstrip("/")
YOUTUBE_UPLOAD_API_BASE = os.environ.get(
    "ROSHI_YOUTUBE_UPLOAD_API_BASE",
    "https://www.googleapis.com/upload/youtube/v3",
).rstrip("/")
YOUTUBE_ANALYTICS_API_BASE = os.environ.get(
    "ROSHI_YOUTUBE_ANALYTICS_API_BASE",
    "https://youtubeanalytics.googleapis.com/v2",
).rstrip("/")
GOOGLE_OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_OAUTH_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
DEFAULT_DAILY_QUOTA_LIMIT = int(os.environ.get("ROSHI_YOUTUBE_DAILY_QUOTA") or "10000")

YOUTUBE_DEFAULT_SCOPES: tuple[str, ...] = (
    "https://www.googleapis.com/auth/youtube",
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
    "https://www.googleapis.com/auth/userinfo.email",
)


def get_twin_roshi_root() -> Path:
    """Return the unified OS-native TWiN/Roshi-MCP shared storage root."""
    override = os.environ.get("TWIN_ROSHI_HOME", "").strip()
    if override:
        return Path(os.path.expanduser(override)).resolve()
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return (Path(local_app) / "TWiN" / "Roshi-MCP").resolve()
    if sys.platform == "darwin":
        return (Path.home() / "Library" / "Application Support" / "TWiN" / "Roshi-MCP").resolve()
    xdg = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return (Path(xdg) / "TWiN" / "Roshi-MCP").resolve()


def get_shared_dir() -> Path:
    """Return `<TWiN/Roshi-MCP>/shared/` for cross-MCP user preferences."""
    return get_twin_roshi_root() / "shared"


def get_service_root() -> Path:
    """Return the isolated YouTube service root under `<TWiN/Roshi-MCP>/youtube/`."""
    override = os.environ.get("ROSHI_YOUTUBE_HOME", "").strip()
    if override:
        return Path(os.path.expanduser(override)).resolve()
    return get_twin_roshi_root() / "youtube"


def get_default_config_dir() -> Path:
    override = os.environ.get("ROSHI_YOUTUBE_CONFIG_DIR", "").strip()
    if override:
        return Path(os.path.expanduser(override)).resolve()
    return get_service_root() / "state"


def get_default_vault_dir() -> Path:
    override = os.environ.get("ROSHI_YOUTUBE_VAULT_DIR", "").strip()
    if override:
        return Path(os.path.expanduser(override)).resolve()
    return get_service_root() / "vault"


def get_default_exports_dir() -> Path:
    override = os.environ.get("ROSHI_YOUTUBE_EXPORTS_DIR", "").strip()
    if override:
        return Path(os.path.expanduser(override)).resolve()
    return get_service_root() / "exports"


def get_default_logs_dir() -> Path:
    override = os.environ.get("ROSHI_YOUTUBE_LOGS_DIR", "").strip()
    if override:
        return Path(os.path.expanduser(override)).resolve()
    return get_service_root() / "logs"


def get_default_media_dir() -> Path:
    override = os.environ.get("ROSHI_YOUTUBE_MEDIA_DIR", "").strip()
    if override:
        return Path(os.path.expanduser(override)).resolve()
    return get_service_root() / "media"


DEFAULT_CONFIG_DIR = get_default_config_dir()
DEFAULT_VAULT_DIR = get_default_vault_dir()
DEFAULT_EXPORTS_DIR = get_default_exports_dir()
DEFAULT_LOGS_DIR = get_default_logs_dir()
DEFAULT_MEDIA_DIR = get_default_media_dir()
DEFAULT_PORT = int(os.environ.get("ROSHI_YOUTUBE_PORT") or DEFAULT_DASHBOARD_PORT)
DEFAULT_MCP_PORT = int(os.environ.get("ROSHI_YOUTUBE_MCP_PORT") or DEFAULT_MCP_HTTP_PORT)
DEFAULT_HOSTNAME = CANONICAL_HOSTNAME


def ensure_private_dir(path: Path) -> Path:
    """Create directory if needed and tighten permissions on POSIX (0700)."""
    resolved = Path(path).expanduser().resolve()
    resolved.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(resolved, 0o700)
        except OSError:
            pass
    return resolved


def tighten_file_permissions(path: Path) -> None:
    """Restrict file permissions to owner-only (0600) on POSIX."""
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def mask_secret(value: str | None) -> str:
    """Return a safe masked preview of a token or secret (never leaks raw value)."""
    clean = str(value or "").strip()
    if not clean:
        return ""
    if len(clean) <= 10:
        return f"{clean[:3]}...****"
    return f"{clean[:6]}...{clean[-4:]}"
