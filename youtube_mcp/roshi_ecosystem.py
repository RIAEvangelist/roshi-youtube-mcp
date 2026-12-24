"""Zero-dependency Roshi / TWiN ecosystem discovery & sibling MCP integration for YouTube MCP.

Behavior:
  - Auto-detects `roshi-server-manager-mcp` (https://roshi.servers.local) and registers
    `roshi-youtube-mcp` under canonical URL `https://roshi.youtube.local` on port `8812`
    with `auto_start=False` (on-demand per Core Boot Quartet policy).
  - Delegates any local AI/LLM needs (title/description drafting, chapter generation,
    comment triage) through `roshi-environment-mcp` (https://roshi.env.local) or
    `roshi-model-manager-mcp` (https://roshi.models.local) without spawning unmanaged runtimes.
  - Publishes upload/comment watch alerts to `roshi-agent-board-mcp` (https://roshi.board.local).
  - Sends concise auth/upload alerts via `roshi-speech-mcp` (https://roshi.speech.local).
"""

from __future__ import annotations

import json
import os
import socket
import ssl
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from . import CANONICAL_HOSTNAME, CANONICAL_URL, DEFAULT_DASHBOARD_PORT, SERVICE_ID, SERVICE_NAME

SERVER_MANAGER_URL = os.environ.get("ROSHI_SERVER_MANAGER_URL", "https://roshi.servers.local").rstrip("/")
MODEL_MANAGER_URL = os.environ.get("ROSHI_MODEL_MANAGER_URL", "https://roshi.models.local").rstrip("/")
SPEECH_DAEMON_URL = os.environ.get("ROSHI_SPEECH_DAEMON_URL", "https://roshi.speech.local").rstrip("/")
AGENT_BOARD_URL = os.environ.get("ROSHI_AGENT_BOARD_URL", "https://roshi.board.local").rstrip("/")
ENVIRONMENT_URL = os.environ.get("ROSHI_ENVIRONMENT_URL", "https://roshi.env.local").rstrip("/")
EMISSARY_URL = os.environ.get("ROSHI_EMISSARY_URL", "https://roshi.emissary.local").rstrip("/")

CANONICAL_HOSTNAMES: dict[str, str] = {
    "roshi-server-manager-mcp": "roshi.servers.local",
    "roshi-model-manager-mcp": "roshi.models.local",
    "roshi-agent-board-mcp": "roshi.board.local",
    "roshi-speech-mcp": "roshi.speech.local",
    "roshi-environment-mcp": "roshi.env.local",
    "roshi-emissary-mcp": "roshi.emissary.local",
    "roshi-youtube-mcp": CANONICAL_HOSTNAME,
}

ROSHI_LOCAL_CA_PATH = Path.home() / ".roshi-server-manager-mcp" / "certs" / "roshi-local-ca.crt"

_INTERNAL_FALLBACK_PORTS: dict[str, int] = {
    "roshi.servers.local": 8790,
    "roshi.models.local": 8780,
    "roshi.board.local": 8785,
    "roshi.speech.local": 8765,
    "roshi.env.local": 8795,
    "roshi.emissary.local": 8810,
    "roshi.youtube.local": DEFAULT_DASHBOARD_PORT,
}

_LOCAL_OPENER_CACHE: tuple[float | None, urllib.request.OpenerDirector] | None = None


def _build_local_ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if ROSHI_LOCAL_CA_PATH.exists():
        try:
            ctx.load_verify_locations(cafile=str(ROSHI_LOCAL_CA_PATH))
        except Exception:
            pass
    return ctx


def get_local_opener() -> urllib.request.OpenerDirector:
    global _LOCAL_OPENER_CACHE
    try:
        mtime: float | None = ROSHI_LOCAL_CA_PATH.stat().st_mtime if ROSHI_LOCAL_CA_PATH.exists() else None
    except OSError:
        mtime = None
    if _LOCAL_OPENER_CACHE is None or _LOCAL_OPENER_CACHE[0] != mtime:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=_build_local_ssl_context()),
        )
        _LOCAL_OPENER_CACHE = (mtime, opener)
    return _LOCAL_OPENER_CACHE[1]


def _fallback_loopback_url(url: str) -> str | None:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or host not in _INTERNAL_FALLBACK_PORTS:
        return None
    port = _INTERNAL_FALLBACK_PORTS[host]
    path = parsed.path or ""
    query = f"?{parsed.query}" if parsed.query else ""
    return f"http://127.0.0.1:{port}{path}{query}"


def _http_json(
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
    timeout: float = 0.7,
) -> dict[str, Any] | None:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    opener = get_local_opener()
    urls = [url]
    fallback = _fallback_loopback_url(url)
    if fallback:
        urls.append(fallback)
    for target in urls:
        req = urllib.request.Request(target, data=data, headers=headers, method=method)
        try:
            with opener.open(req, timeout=timeout) as resp:
                if 200 <= resp.status < 300:
                    return json.loads(resp.read().decode("utf-8"))
        except Exception:
            continue
    return None


def is_server_manager_running() -> bool:
    res = _http_json("GET", f"{SERVER_MANAGER_URL}/api/v1/health", timeout=0.45)
    return bool(isinstance(res, dict) and res.get("status") == "ok")


def is_model_manager_running() -> bool:
    res = _http_json("GET", f"{MODEL_MANAGER_URL}/api/v1/health", timeout=0.45)
    return bool(isinstance(res, dict) and res.get("status") == "ok")


def is_environment_running() -> bool:
    res = _http_json("GET", f"{ENVIRONMENT_URL}/api/v1/health", timeout=0.45)
    return bool(isinstance(res, dict) and res.get("status") == "ok")


def is_agent_board_running() -> bool:
    res = _http_json("GET", f"{AGENT_BOARD_URL}/api/health", timeout=0.45)
    return bool(isinstance(res, dict) and (res.get("status") == "ok" or res.get("ok") is True))


def is_speech_daemon_running() -> bool:
    res = _http_json("GET", f"{SPEECH_DAEMON_URL}/health", timeout=0.45)
    return bool(isinstance(res, dict) and (res.get("status") == "ok" or res.get("ok") is True))


def is_emissary_running() -> bool:
    res = _http_json("GET", f"{EMISSARY_URL}/api/v1/health", timeout=0.45)
    return bool(isinstance(res, dict) and (res.get("status") == "ok" or res.get("ok") is True))


def register_emissary_cadence_channel(
    *,
    channel: str,
    label: str = "",
    account: str = "",
    burst_offsets: list[int] | None = None,
    baseline_seconds: int | None = None,
    min_delay_seconds: int | None = None,
    enabled: bool = True,
    probe_command: list[str] | None = None,
    probe_timeout_seconds: int | None = None,
) -> dict[str, Any]:
    """Register or update an adaptive burst channel in `roshi-emissary-mcp` (gracefully optional)."""
    if not is_emissary_running():
        return {
            "registered": False,
            "emissary_online": False,
            "opted_out_ok": True,
            "emissary_url": EMISSARY_URL,
            "local_hostname": "roshi.emissary.local",
        }
    payload: dict[str, Any] = {
        "channel": str(channel or "youtube").strip().lower(),
        "enabled": bool(enabled),
    }
    if label:
        payload["label"] = str(label)
    if account:
        payload["account"] = str(account)
    if burst_offsets is not None:
        payload["burst_offsets"] = [int(x) for x in burst_offsets if int(x) > 0]
    if baseline_seconds is not None:
        payload["baseline_seconds"] = max(30, int(baseline_seconds))
    if min_delay_seconds is not None:
        payload["min_delay_seconds"] = max(1, int(min_delay_seconds))
    if probe_command is not None:
        payload["probe_command"] = [str(x) for x in probe_command if str(x).strip()]
    if probe_timeout_seconds is not None:
        payload["probe_timeout_seconds"] = max(15, int(probe_timeout_seconds))
    res = _http_json("POST", f"{EMISSARY_URL}/api/v1/cadence/channel", payload=payload, timeout=1.5)
    if isinstance(res, dict) and res.get("status") == "configured":
        return {
            "registered": True,
            "emissary_online": True,
            "emissary_url": EMISSARY_URL,
            "local_hostname": "roshi.emissary.local",
            "emancipated_agent": bool(res.get("emancipated_agent", False)),
            "polling_allowed": bool(res.get("polling_allowed", False)),
            "channel": res.get("channel"),
        }
    return {
        "registered": False,
        "emissary_online": True,
        "emissary_url": EMISSARY_URL,
        "local_hostname": "roshi.emissary.local",
        "response": res,
    }


def discover_running_local_llm_endpoint() -> dict[str, Any] | None:
    """Reuse an already-running local OpenAI-compatible LLM via Model Manager / Environment."""
    for url in (f"{MODEL_MANAGER_URL}/api/v1/running", f"{ENVIRONMENT_URL}/api/v1/models/status"):
        data = _http_json("GET", url, timeout=0.6)
        if not isinstance(data, dict):
            continue
        instances = (
            data.get("instances")
            or data.get("running")
            or (data.get("model_manager") or {}).get("instances")
            or []
        )
        if not isinstance(instances, list):
            continue
        for inst in instances:
            if not isinstance(inst, dict):
                continue
            status = str(inst.get("status") or "").lower()
            if status not in ("running", "ready", "healthy", "active", ""):
                continue
            endpoint = str(
                inst.get("openai_base_url") or inst.get("base_url") or inst.get("endpoint") or ""
            ).rstrip("/")
            if not endpoint and inst.get("port"):
                endpoint = f"http://127.0.0.1:{int(inst['port'])}/v1"
            if not endpoint:
                continue
            if not endpoint.endswith("/v1") and "/v1/" not in endpoint:
                endpoint = f"{endpoint}/v1"
            return {
                "endpoint": endpoint,
                "model": str(inst.get("model_id") or inst.get("served_model_name") or inst.get("name") or "local"),
                "source": "roshi-model-manager-mcp",
            }
    return None


def _resolve_managed_launch_spec(port: int = DEFAULT_DASHBOARD_PORT) -> dict[str, Any]:
    pkg_root = Path(__file__).resolve().parent.parent
    installed_plugin = Path.home() / ".gemini" / "config" / "plugins" / SERVICE_ID
    cwd = installed_plugin if installed_plugin.exists() else pkg_root

    venv_dir = Path.home() / ".cache" / SERVICE_ID / "venv"
    branded_exe: Path | None = None
    extra_env: dict[str, str] = {}
    if venv_dir.exists():
        try:
            from .process_identity import ensure_branded_launcher

            logo_png = cwd / "assets" / "logo.png"
            cand, extra = ensure_branded_launcher(
                plugin_id=SERVICE_ID,
                display_name=SERVICE_NAME,
                venv_dir=venv_dir,
                logo_png_path=logo_png if logo_png.exists() else None,
            )
            if cand.exists():
                branded_exe = cand
                extra_env.update(extra)
        except Exception:
            pass

    cmd = str(branded_exe) if branded_exe else sys.executable
    env = {"PYTHONPATH": str(cwd), **extra_env}
    return {
        "command": cmd,
        "args": ["-m", "youtube_mcp.cli", "hosting", "start", "--port", str(int(port))],
        "cwd": str(cwd),
        "env": env,
    }


def register_with_server_manager(
    *,
    port: int = DEFAULT_DASHBOARD_PORT,
    expected_exposure: str = "local_only",
    local_hostname: str = CANONICAL_HOSTNAME,
) -> dict[str, Any]:
    """Register Roshi's YouTube MCP with Server Manager (`managed=True`, `auto_start=False`)."""
    canonical_url = f"https://{local_hostname}"
    if not is_server_manager_running():
        return {"registered": False, "server_manager_online": False, "opted_out_ok": True, "url": canonical_url}

    launch = _resolve_managed_launch_spec(port=port)
    payload: dict[str, Any] = {
        "server_id": SERVICE_ID,
        "name": SERVICE_NAME,
        "blurb": "100% local multi-user & multi-channel YouTube MCP — Resumable Video & Shorts Uploads, Thumbnails, Playlists, Captions, Comment Moderation, Data & Analytics API, TWiN's Bridge Studio Automation, Series Cadence Scheduler, Takeout Importer, and SHA-256 FTS5 Vault.",
        "local_hostname": local_hostname,
        "port": int(port),
        "bind_host": "127.0.0.1",
        "expected_exposure": expected_exposure,
        "category": "media",
        "avatar_kind": "preset",
        "avatar_value": "media-studio",
        "health_url": f"{canonical_url}/api/v1/health",
        "command": launch["command"],
        "args": launch["args"],
        "cwd": launch["cwd"],
        "env": launch["env"],
        "tags": [
            "roshi-mcp",
            "twin",
            "twin-bridge",
            "youtube",
            "video-upload",
            "comments",
            "analytics",
            "multi-channel",
            "multi-user",
            "cadence",
            "on-demand-wake",
        ],
        "managed": True,
        "auto_start": False,
        "auto_restart": False,
        "allow_port_conflict": True,
    }
    res = _http_json("POST", f"{SERVER_MANAGER_URL}/api/v1/servers", payload=payload, timeout=1.5)
    return {
        "registered": bool(res and (res.get("status") == "ok" or res.get("ok") is True)),
        "server_manager_online": True,
        "url": canonical_url,
        "local_hostname": local_hostname,
        "response": res,
    }


def is_local_dashboard_healthy(port: int = DEFAULT_DASHBOARD_PORT, timeout: float = 0.6) -> bool:
    res = _http_json("GET", f"http://127.0.0.1:{int(port)}/api/v1/health", timeout=timeout)
    return bool(isinstance(res, dict) and res.get("status") == "ok")


def ensure_service_started_via_server_manager(
    *,
    port: int = DEFAULT_DASHBOARD_PORT,
    expected_exposure: str = "local_only",
    wait_seconds: float = 8.0,
) -> dict[str, Any]:
    import time

    if is_local_dashboard_healthy(port=port):
        register_with_server_manager(port=port, expected_exposure=expected_exposure)
        return {
            "started": False,
            "already_running": True,
            "managed_by": "server_manager" if is_server_manager_running() else "standalone",
            "canonical_url": f"{CANONICAL_URL}/",
        }

    if not is_server_manager_running():
        return {
            "started": False,
            "already_running": False,
            "server_manager_online": False,
            "canonical_url": f"{CANONICAL_URL}/",
        }

    register_with_server_manager(port=port, expected_exposure=expected_exposure)
    start_res = _http_json(
        "POST",
        f"{SERVER_MANAGER_URL}/api/v1/servers/{SERVICE_ID}/start",
        payload={},
        timeout=3.0,
    )
    deadline = time.monotonic() + max(1.0, float(wait_seconds))
    while time.monotonic() < deadline:
        if is_local_dashboard_healthy(port=port, timeout=0.5):
            return {
                "started": True,
                "already_running": False,
                "managed_by": "server_manager",
                "canonical_url": f"{CANONICAL_URL}/",
                "server_manager_response": start_res,
            }
        time.sleep(0.25)

    return {
        "started": False,
        "already_running": False,
        "server_manager_online": True,
        "managed_by": "server_manager",
        "canonical_url": f"{CANONICAL_URL}/",
        "server_manager_response": start_res,
    }


def ensure_canonical_hostname_viable(
    *,
    hostname: str = CANONICAL_HOSTNAME,
    port: int = DEFAULT_DASHBOARD_PORT,
    health_path: str = "/api/v1/health",
    timeout: float = 1.5,
) -> dict[str, Any]:
    url = f"https://{hostname}{health_path}"
    dns_ok = False
    try:
        socket.getaddrinfo(hostname, 443)
        dns_ok = True
    except OSError:
        dns_ok = False

    if not dns_ok:
        register_with_server_manager(port=port, local_hostname=hostname)
        try:
            socket.getaddrinfo(hostname, 443)
            dns_ok = True
        except OSError:
            dns_ok = False

    https_ok = False
    error = ""
    if dns_ok:
        try:
            req = urllib.request.Request(url, method="GET")
            with get_local_opener().open(req, timeout=timeout) as resp:
                https_ok = 200 <= resp.status < 300
        except Exception as exc:
            error = str(exc)

    return {
        "viable": bool(dns_ok and https_ok),
        "hostname": hostname,
        "canonical_url": f"https://{hostname}/",
        "dns_resolved": dns_ok,
        "https_healthy": https_ok,
        "error": error,
    }


def notify_speech(text: str, *, priority: str = "normal", title: str = SERVICE_NAME) -> dict[str, Any]:
    if not is_speech_daemon_running():
        return {"spoken": False, "speech_online": False}
    res = _http_json(
        "POST",
        f"{SPEECH_DAEMON_URL}/notify",
        payload={"message": text, "title": title, "priority": priority},
        timeout=1.2,
    )
    return {"spoken": bool(res), "speech_online": True}


def publish_agent_board_event(
    *,
    subject: str,
    body: str,
    topic: str = "youtube.activity",
    channel_name: str = "announcements",
    priority: str = "normal",
) -> dict[str, Any]:
    if not is_agent_board_running():
        return {"published": False, "agent_board_online": False}
    res = _http_json(
        "POST",
        f"{AGENT_BOARD_URL}/api/messages",
        payload={
            "scope": "channel",
            "channel_name": channel_name,
            "topic": topic,
            "priority": priority,
            "subject": subject,
            "body": body,
        },
        timeout=1.2,
    )
    return {"published": bool(res), "agent_board_online": True}


_ECO_CACHE: tuple[float, dict[str, Any]] | None = None


def get_ecosystem_status(*, max_age_sec: float = 5.0) -> dict[str, Any]:
    global _ECO_CACHE
    import concurrent.futures
    import time

    now = time.monotonic()
    if _ECO_CACHE is not None and (now - _ECO_CACHE[0]) < max_age_sec:
        return dict(_ECO_CACHE[1])

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        f_sm = pool.submit(is_server_manager_running)
        f_env = pool.submit(is_environment_running)
        f_mm = pool.submit(is_model_manager_running)
        f_ab = pool.submit(is_agent_board_running)
        f_sp = pool.submit(is_speech_daemon_running)
        f_llm = pool.submit(discover_running_local_llm_endpoint)
        llm = f_llm.result()
        out = {
            "service_id": SERVICE_ID,
            "canonical_url": f"{CANONICAL_URL}/",
            "auto_start": False,
            "server_manager_online": f_sm.result(),
            "environment_online": f_env.result(),
            "model_manager_online": f_mm.result(),
            "local_llm_ready": bool(llm),
            "local_llm_model": (llm or {}).get("model", ""),
            "agent_board_online": f_ab.result(),
            "speech_daemon_online": f_sp.result(),
        }
    _ECO_CACHE = (now, out)
    return dict(out)
