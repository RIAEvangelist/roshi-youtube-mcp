"""HTTP/HTTPS security regression tests for Roshi's YouTube MCP (`lan_share.py` + `dashboard.py`)."""

from __future__ import annotations

import http.client
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from youtube_mcp.dashboard import create_dashboard_server
from youtube_mcp.lan_share import (
    TRUSTED_TWIN_WEB_DOMAINS,
    evaluate_http_security,
    is_allowed_host_header,
    is_allowed_request_origin,
    is_trusted_twin_web_origin,
    wrap_handler_with_lan_share,
)
from youtube_mcp.vault import YouTubeVault


def _raw_http(
    port: int,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
) -> tuple[int, list[tuple[str, str]], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
    try:
        conn.request(method, path, body=body, headers=dict(headers or {}))
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, [(k.lower(), v) for k, v in resp.getheaders()], raw
    finally:
        conn.close()


def _hdr_map(hdrs: list[tuple[str, str]]) -> dict[str, str]:
    return {k: v for k, v in hdrs}


def _count_header(hdrs: list[tuple[str, str]], name: str) -> int:
    needle = name.lower()
    return sum(1 for k, _ in hdrs if k == needle)


def test_trusted_twin_domains_and_validators() -> None:
    assert TRUSTED_TWIN_WEB_DOMAINS == ("bosslibraries.com", "precrisis.ai", "thewizardnexus.com")
    assert is_trusted_twin_web_origin("https://precrisis.ai") is True
    assert is_trusted_twin_web_origin("https://ai.bosslibraries.com") is True
    assert is_trusted_twin_web_origin("https://sub.thewizardnexus.com") is True
    assert is_trusted_twin_web_origin("http://precrisis.ai") is False
    assert is_trusted_twin_web_origin("https://evilprecrisis.ai") is False

    assert is_allowed_host_header("127.0.0.1:8812") is True
    assert is_allowed_host_header("roshi.youtube.local", local_hostname="roshi.youtube.local") is True
    assert is_allowed_host_header("roshi.youtube.localhost", local_hostname="roshi.youtube.local") is True
    assert is_allowed_host_header("evil.example:9999", local_hostname="roshi.youtube.local") is False

    assert is_allowed_request_origin("https://ai.precrisis.ai", path="/api/v1/videos") is True
    assert is_allowed_request_origin("https://ai.precrisis.ai", path="/api/v1/hosting") is False
    assert is_allowed_request_origin("https://evil.example", path="/api/v1/videos") is False

    sec_host = evaluate_http_security("GET", "/api/v1/health", {"Host": "evil.example:9999"}, local_hostname="roshi.youtube.local")
    assert sec_host["allowed"] is False and sec_host["status"] == 421


def test_dashboard_http_security_probes_and_nosniff_no_duplicates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ROSHI_SERVER_MANAGER_AUTO_REGISTER", "0")
    monkeypatch.setenv("ROSHI_YOUTUBE_HOME", str(tmp_path / "yt-home"))
    state_dir = tmp_path / "yt-home" / "state"
    vault_dir = tmp_path / "yt-home" / "vault"
    v = YouTubeVault(vault_dir=vault_dir, config_dir=state_dir)

    srv = create_dashboard_server(vault=v, port=0, state_dir=state_dir)
    port = int(srv.server_address[1])
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        # 1. Host DNS-rebinding protection -> 421
        st, hdrs, _ = _raw_http(port, "GET", "/api/v1/health", headers={"Host": "evil.example:9999", "Connection": "close"})
        assert st == 421
        assert _count_header(hdrs, "x-content-type-options") == 1
        assert _hdr_map(hdrs).get("x-content-type-options") == "nosniff"

        st_loc, _, _ = _raw_http(port, "GET", "/api/v1/health", headers={"Host": "attacker.local", "Connection": "close"})
        assert st_loc == 421

        # 2. Valid loopback & canonical hosts -> 200 + single X-Content-Type-Options: nosniff
        for valid_host in (f"127.0.0.1:{port}", "roshi.youtube.local", "roshi.youtube.localhost"):
            st_ok, hdr_ok, _ = _raw_http(port, "GET", "/api/v1/health", headers={"Host": valid_host, "Connection": "close"})
            assert st_ok == 200
            assert _count_header(hdr_ok, "x-content-type-options") == 1
            assert _hdr_map(hdr_ok).get("x-content-type-options") == "nosniff"

        # Root HTML response via LanShareWrappedHandler also emits nosniff exactly once
        st_root, hdr_root, raw_root = _raw_http(port, "GET", "/", headers={"Host": f"127.0.0.1:{port}", "Connection": "close"})
        assert st_root == 200
        assert b"Roshi's YouTube Studio" in raw_root
        assert _count_header(hdr_root, "x-content-type-options") == 1

        # 3. Untrusted Origin / Referer / Sec-Fetch-Site -> 403
        assert (
            _raw_http(
                port,
                "POST",
                "/api/v1/drafts",
                headers={
                    "Host": f"127.0.0.1:{port}",
                    "Origin": "https://evil.example",
                    "Content-Type": "application/json",
                    "Connection": "close",
                },
                body=b'{"body":"hello"}',
            )[0]
            == 403
        )
        assert (
            _raw_http(
                port,
                "OPTIONS",
                "/api/v1/status",
                headers={
                    "Host": f"127.0.0.1:{port}",
                    "Origin": "https://evil.example",
                    "Access-Control-Request-Private-Network": "true",
                    "Connection": "close",
                },
            )[0]
            == 403
        )
        assert (
            _raw_http(
                port,
                "GET",
                "/api/v1/status",
                headers={
                    "Host": f"127.0.0.1:{port}",
                    "Referer": "https://evil.example/attack.html",
                    "Connection": "close",
                },
            )[0]
            == 403
        )
        assert (
            _raw_http(
                port,
                "GET",
                "/api/v1/status",
                headers={
                    "Host": f"127.0.0.1:{port}",
                    "Sec-Fetch-Site": "cross-site",
                    "Connection": "close",
                },
            )[0]
            == 403
        )

        # 4. Content-Type CSRF protection -> 415
        assert (
            _raw_http(
                port,
                "POST",
                "/api/v1/drafts",
                headers={
                    "Host": f"127.0.0.1:{port}",
                    "Content-Type": "text/plain",
                    "Connection": "close",
                },
                body=b"body=hello",
            )[0]
            == 415
        )

        # 5. Chrome PNA OPTIONS preflight: allowlist 204 vs host-only 403
        for origin in ("https://ai.precrisis.ai", "https://ai.bosslibraries.com", "https://sub.thewizardnexus.com"):
            st_opt, hdr_opt, _ = _raw_http(
                port,
                "OPTIONS",
                "/api/v1/videos",
                headers={
                    "Host": f"127.0.0.1:{port}",
                    "Origin": origin,
                    "Access-Control-Request-Private-Network": "true",
                    "Connection": "close",
                },
            )
            assert st_opt == 204
            m_opt = _hdr_map(hdr_opt)
            assert m_opt.get("access-control-allow-origin") == origin
            assert m_opt.get("access-control-allow-private-network") == "true"
            assert "Origin" in m_opt.get("vary", "")
            assert _count_header(hdr_opt, "x-content-type-options") == 1

            st_host_only, _, _ = _raw_http(
                port,
                "OPTIONS",
                "/api/v1/hosting",
                headers={
                    "Host": f"127.0.0.1:{port}",
                    "Origin": origin,
                    "Access-Control-Request-Private-Network": "true",
                    "Connection": "close",
                },
            )
            assert st_host_only == 403
    finally:
        srv.shutdown()
        srv.server_close()


def test_native_handler_and_wrapped_handler_single_nosniff() -> None:
    class NativeMiniHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def end_headers(self) -> None:
            needle = b"x-content-type-options:"
            if not any(isinstance(h, (bytes, bytearray)) and bytes(h).lower().startswith(needle) for h in (getattr(self, "_headers_buffer", ()) or ())):
                self.send_header("X-Content-Type-Options", "nosniff")
            super().end_headers()

        def do_GET(self) -> None:  # noqa: N802
            body = json.dumps({"ok": True}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    # Native handler standalone
    native_srv = ThreadingHTTPServer(("127.0.0.1", 0), NativeMiniHandler)
    n_port = int(native_srv.server_address[1])
    threading.Thread(target=native_srv.serve_forever, daemon=True).start()
    try:
        st, hdrs, _ = _raw_http(n_port, "GET", "/", headers={"Host": f"127.0.0.1:{n_port}", "Connection": "close"})
        assert st == 200
        assert _count_header(hdrs, "x-content-type-options") == 1
    finally:
        native_srv.shutdown()
        native_srv.server_close()

    # Wrapped handler also emits nosniff exactly once
    wrapped_cls = wrap_handler_with_lan_share(
        NativeMiniHandler,
        service_name="Test",
        local_hostname="roshi.youtube.local",
        get_state_fn=lambda _h: {"intranet_enabled": False, "require_auth": True, "bearer_token": "tok"},
    )
    wrapped_srv = ThreadingHTTPServer(("127.0.0.1", 0), wrapped_cls)
    w_port = int(wrapped_srv.server_address[1])
    threading.Thread(target=wrapped_srv.serve_forever, daemon=True).start()
    try:
        st, hdrs, _ = _raw_http(w_port, "GET", "/api/test", headers={"Host": f"127.0.0.1:{w_port}", "Connection": "close"})
        assert st == 200
        assert _count_header(hdrs, "x-content-type-options") == 1
    finally:
        wrapped_srv.shutdown()
        wrapped_srv.server_close()
