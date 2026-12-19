"""Tests for MCP Streamable HTTP transport (/mcp), auth/origin policy, SPA order, and runner banner."""

import ast
import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from viralcutter_mcp import PROTOCOL_VERSION
from viralcutter_mcp.catalog import create_default_server
from viralcutter_mcp.transports.http import StreamableHTTPHandler, create_mcp_router

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_http_session_lifecycle_post_get_delete(monkeypatch):
    monkeypatch.delenv("VIRALCUTTER_MCP_TOKEN", raising=False)
    monkeypatch.delenv("VIRALCUTTER_MCP_ALLOW_ANON", raising=False)

    handler = StreamableHTTPHandler(server=create_default_server())

    # 1. Initialize -> 200 + Mcp-Session-Id
    init_body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": PROTOCOL_VERSION},
        }
    ).encode("utf-8")
    code, hdrs, body = handler.handle_post_sync({}, init_body, client_host="127.0.0.1")
    assert code == 200
    sid = hdrs.get("Mcp-Session-Id")
    assert sid
    assert json.loads(body)["result"]["protocolVersion"] == PROTOCOL_VERSION

    # 2. Notification -> 202 empty
    notif_body = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode("utf-8")
    code, _, body = handler.handle_post_sync(
        {"Mcp-Session-Id": sid}, notif_body, client_host="127.0.0.1"
    )
    assert code == 202
    assert body == b""

    # 3. tools/list with valid session -> 200
    tools_body = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}).encode("utf-8")
    code, _, body = handler.handle_post_sync(
        {"Mcp-Session-Id": sid}, tools_body, client_host="127.0.0.1"
    )
    assert code == 200
    assert len(json.loads(body)["result"]["tools"]) == 22

    # 4. Unknown session -> 404
    code, _, _ = handler.handle_post_sync(
        {"Mcp-Session-Id": "unknown-sid"}, tools_body, client_host="127.0.0.1"
    )
    assert code == 404

    # 5. GET /mcp metadata -> 200 SSE headers + DELETE /mcp terminates session
    g_code, g_hdrs, session_obj = handler.handle_get_meta_sync(
        {"Accept": "text/event-stream", "Mcp-Session-Id": sid},
        client_host="127.0.0.1",
    )
    assert g_code == 200
    assert g_hdrs["Content-Type"] == "text/event-stream"
    assert session_obj.session_id == sid

    d_code, _, d_body = handler.handle_delete_sync({"Mcp-Session-Id": sid}, client_host="127.0.0.1")
    assert d_code == 200
    assert json.loads(d_body)["status"] == "terminated"
    assert session_obj.closed is True
    assert session_obj.queue.get_nowait() is None

    # 6. Using deleted session -> 404
    code, _, _ = handler.handle_post_sync(
        {"Mcp-Session-Id": sid}, tools_body, client_host="127.0.0.1"
    )
    assert code == 404


def test_http_bearer_auth_and_loopback_proxy_policy(monkeypatch):
    handler = StreamableHTTPHandler(server=create_default_server())
    init_body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": PROTOCOL_VERSION},
        }
    ).encode("utf-8")

    # Token set -> require exact Bearer
    monkeypatch.setenv("VIRALCUTTER_MCP_TOKEN", "super-secret-token-123")
    code, _, _ = handler.handle_post_sync({}, init_body, client_host="127.0.0.1")
    assert code == 401

    code, _, _ = handler.handle_post_sync(
        {"Authorization": "Bearer wrong"}, init_body, client_host="127.0.0.1"
    )
    assert code == 401

    code, _, _ = handler.handle_post_sync(
        {"Authorization": "Bearer super-secret-token-123"},
        init_body,
        client_host="198.51.100.10",
    )
    assert code == 200

    # Token unset -> loopback allowed only if NOT proxied, and empty client_host fails closed
    monkeypatch.delenv("VIRALCUTTER_MCP_TOKEN", raising=False)
    monkeypatch.delenv("VIRALCUTTER_MCP_ALLOW_ANON", raising=False)

    code, _, _ = handler.handle_post_sync({}, init_body, client_host="127.0.0.1")
    assert code == 200

    # Missing client_host (request.client is None) fails closed
    code, _, _ = handler.handle_post_sync({}, init_body, client_host="")
    assert code == 401

    # "testclient" is NOT hardcoded as loopback in production security logic
    code, _, _ = handler.handle_post_sync({}, init_body, client_host="testclient")
    assert code == 401

    for proxy_hdr in (
        {"X-Forwarded-For": "203.0.113.5"},
        {"X-Forwarded-Host": "evil.example.com"},
        {"X-Forwarded-Proto": "https"},
        {"CF-Connecting-IP": "203.0.113.5"},
        {"True-Client-IP": "203.0.113.5"},
    ):
        code, _, _ = handler.handle_post_sync(proxy_hdr, init_body, client_host="127.0.0.1")
        assert code == 401, f"Expected 401 for proxy header {proxy_hdr}"


def test_http_origin_dns_rebinding_protection(monkeypatch):
    monkeypatch.delenv("VIRALCUTTER_MCP_TOKEN", raising=False)
    monkeypatch.delenv("VIRALCUTTER_MCP_ALLOWED_ORIGINS", raising=False)
    monkeypatch.delenv("VIRALCUTTER_MCP_ALLOWED_HOSTS", raising=False)

    handler = StreamableHTTPHandler(server=create_default_server())
    init_body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": PROTOCOL_VERSION},
        }
    ).encode("utf-8")

    # Evil origin -> 403
    code, _, _ = handler.handle_post_sync(
        {"Origin": "https://evil.example.com"}, init_body, client_host="127.0.0.1"
    )
    assert code == 403

    # Cross-origin tunnel attack against localhost Host -> 403
    code, _, _ = handler.handle_post_sync(
        {"Origin": "https://attacker.trycloudflare.com", "Host": "127.0.0.1:7860"},
        init_body,
        client_host="127.0.0.1",
    )
    assert code == 403

    # DNS rebinding: Host == Origin on unconfigured external domain -> 403
    code, _, _ = handler.handle_post_sync(
        {"Origin": "http://rebind.evil.com:7860", "Host": "rebind.evil.com:7860"},
        init_body,
        client_host="127.0.0.1",
    )
    assert code == 403

    # Host-only DNS rebinding (no Origin header) -> 403
    code, _, _ = handler.handle_post_sync(
        {"Host": "rebind.evil.com:7860"},
        init_body,
        client_host="127.0.0.1",
    )
    assert code == 403

    # X-Forwarded-Host must NOT bypass Origin allowlist -> 403
    code, _, _ = handler.handle_post_sync(
        {
            "Origin": "https://my-app.trycloudflare.com",
            "Host": "127.0.0.1:7860",
            "X-Forwarded-Host": "my-app.trycloudflare.com",
        },
        init_body,
        client_host="127.0.0.1",
    )
    assert code == 403

    # Arbitrary loopback scheme/port is NOT allowed -> 403
    code, _, _ = handler.handle_post_sync(
        {"Origin": "https://localhost:9999", "Host": "127.0.0.1:7860"},
        init_body,
        client_host="127.0.0.1",
    )
    assert code == 403

    # Allowed explicit local dev origin -> 200
    code, _, _ = handler.handle_post_sync(
        {"Origin": "http://localhost:5173", "Host": "127.0.0.1:7860"},
        init_body,
        client_host="127.0.0.1",
    )
    assert code == 200

    # Extra allowed origin via env explicitly allows matching Origin & Host
    monkeypatch.setenv("VIRALCUTTER_MCP_ALLOWED_ORIGINS", "https://trusted.antigravity.dev")
    code, _, _ = handler.handle_post_sync(
        {"Origin": "https://trusted.antigravity.dev", "Host": "trusted.antigravity.dev"},
        init_body,
        client_host="127.0.0.1",
    )
    assert code == 200


def test_http_get_rejects_non_sse_accept(monkeypatch):
    monkeypatch.delenv("VIRALCUTTER_MCP_TOKEN", raising=False)
    handler = StreamableHTTPHandler(server=create_default_server())
    code, hdrs, _ = handler.handle_get_meta_sync(
        {"Accept": "application/json"}, client_host="127.0.0.1"
    )
    assert code == 406
    assert hdrs["Content-Type"] == "application/json"


def _init_http_session(handler: StreamableHTTPHandler, headers=None, client_host: str = "127.0.0.1") -> str:
    init_body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {"protocolVersion": PROTOCOL_VERSION},
        }
    ).encode("utf-8")
    code, hdrs, _ = handler.handle_post_sync(headers or {}, init_body, client_host=client_host)
    assert code == 200
    sid = hdrs["Mcp-Session-Id"]
    assert sid
    return sid


def test_http_cannot_spoof_transport_mode_to_bypass_path_security(tmp_path, monkeypatch):
    monkeypatch.delenv("VIRALCUTTER_MCP_TOKEN", raising=False)
    virals_dir = tmp_path / "virals"
    virals_dir.mkdir()
    monkeypatch.setenv("VIRALCUTTER_OUTPUT_DIR", str(virals_dir))

    outside_video = tmp_path / "host_secret_outside.mp4"
    outside_video.write_bytes(b"fake-video")

    server = create_default_server()
    handler = StreamableHTTPHandler(server=server)
    sid = _init_http_session(handler)

    # 1. HTTP caller trying to spoof transport_mode="stdio" is rejected at schema validation (-32602)
    spoof_body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "prepare_video",
                "arguments": {"video_path": str(outside_video), "transport_mode": "stdio"},
            },
        }
    ).encode("utf-8")
    code, _, body = handler.handle_post_sync({"Mcp-Session-Id": sid}, spoof_body, client_host="127.0.0.1")
    assert code == 200
    resp = json.loads(body)
    assert resp["error"]["code"] == -32602

    # 2. Defense-in-depth: even at protocol._prepare_tool_call, transport_mode is forcibly overwritten
    _fn, kwargs = server.protocol._prepare_tool_call(
        {"name": "prepare_video", "arguments": {"video_path": str(outside_video)}},
        {"transport_mode": "http"},
    )
    assert kwargs["transport_mode"] == "http"

    # 3. Attempting to access outside_video via HTTP transport fails SecurityError inside tool call
    http_body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "prepare_video",
                "arguments": {"video_path": str(outside_video)},
            },
        }
    ).encode("utf-8")
    code, _, body = handler.handle_post_sync({"Mcp-Session-Id": sid}, http_body, client_host="127.0.0.1")
    assert code == 200
    resp2 = json.loads(body)
    assert resp2["result"]["isError"] is True
    assert "outside allowed directories" in resp2["result"]["structuredContent"]["error"]


def test_fastapi_main_mounts_mcp_before_spa_catch_all():
    main_py = (REPO_ROOT / "webui" / "backend" / "main.py").read_text(encoding="utf-8")
    mcp_idx = main_py.index("create_mcp_router")
    spa_idx = main_py.index("@app.get(\"/{full_path:path}\")")
    assert mcp_idx < spa_idx, "/mcp router must be mounted BEFORE the React SPA catch-all route"
    ast.parse(main_py)


def test_create_mcp_router_registers_post_get_delete(monkeypatch):
    import importlib.util
    import sys
    import types

    has_fastapi = importlib.util.find_spec("fastapi") is not None and importlib.util.find_spec("httpx") is not None
    assert has_fastapi, "fastapi and httpx must be installed in test environment"

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    monkeypatch.setenv("VIRALCUTTER_MCP_TOKEN", "router-test-token")
    monkeypatch.delenv("VIRALCUTTER_MCP_ALLOW_ANON", raising=False)
    app = FastAPI()
    app.include_router(create_mcp_router(create_default_server()))
    client = TestClient(app, base_url="http://127.0.0.1:7860")
    resp = client.post(
        "/mcp",
        headers={"Authorization": "Bearer router-test-token"},
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": PROTOCOL_VERSION},
        },
    )
    assert resp.status_code == 200
    assert resp.headers.get("Mcp-Session-Id")

    class _StubRequest:
        pass

    registered_routes = []

    class _FakeAPIRouter:
        def post(self, path):
            def _dec(fn):
                registered_routes.append(("POST", path, fn))
                return fn
            return _dec

        def get(self, path):
            def _dec(fn):
                registered_routes.append(("GET", path, fn))
                return fn
            return _dec

        def delete(self, path):
            def _dec(fn):
                registered_routes.append(("DELETE", path, fn))
                return fn
            return _dec

    fake_fastapi = types.ModuleType("fastapi")
    fake_fastapi.APIRouter = _FakeAPIRouter
    fake_fastapi.Request = _StubRequest
    fake_fastapi.Response = object
    fake_responses = types.ModuleType("fastapi.responses")
    fake_responses.StreamingResponse = object

    monkeypatch.setitem(sys.modules, "fastapi", fake_fastapi)
    monkeypatch.setitem(sys.modules, "fastapi.responses", fake_responses)

    router = create_mcp_router(create_default_server())
    assert router is not None
    assert [(m, p) for m, p, _ in registered_routes] == [
        ("POST", "/mcp"),
        ("GET", "/mcp"),
        ("DELETE", "/mcp"),
    ]
    for _method, _path, fn in registered_routes:
        req_ann = fn.__annotations__["request"]
        assert not isinstance(req_ann, str)
        assert req_ann is _StubRequest


def test_runner_autogenerates_and_restores_mcp_token(monkeypatch, capsys):
    import atexit
    import signal

    monkeypatch.delenv("VIRALCUTTER_MCP_TOKEN", raising=False)
    monkeypatch.delenv("VIRALCUTTER_MCP_ALLOWED_ORIGINS", raising=False)
    monkeypatch.delenv("VIRALCUTTER_TUNNEL_ACTIVE", raising=False)
    monkeypatch.delenv("VIRALCUTTER_BIND_HOST", raising=False)

    orig_sigint = signal.getsignal(signal.SIGINT)
    orig_sigterm = signal.getsignal(signal.SIGTERM)

    from webui.runner import build_cli_parser, launch_modern_webui

    mock_tunnel_cls = MagicMock()
    mock_tunnel_inst = MagicMock()
    mock_tunnel_cls.return_value = mock_tunnel_inst
    mock_tunnel_inst.start.return_value = "https://mcp-demo.trycloudflare.com"

    captured_token_during_run = []
    captured_tunnel_flag = []
    captured_allowed_origins = []

    def _fake_uvicorn(*args, **kwargs):
        captured_token_during_run.append(os.environ.get("VIRALCUTTER_MCP_TOKEN"))
        captured_tunnel_flag.append(os.environ.get("VIRALCUTTER_TUNNEL_ACTIVE"))
        captured_allowed_origins.append(os.environ.get("VIRALCUTTER_MCP_ALLOWED_ORIGINS"))

    try:
        with patch("webui.runner.CloudflaredTunnel", mock_tunnel_cls), \
             patch("webui.runner.ensure_frontend_built"), \
             patch("webui.backend.config.ensure_directories"), \
             patch.dict("sys.modules", {"uvicorn": MagicMock(run=_fake_uvicorn)}):
            parser = build_cli_parser()
            args = parser.parse_args(["--colab", "--tunnel", "cloudflare"])
            launch_modern_webui(args, host="0.0.0.0", port=7860, tunnel_type="cloudflare")
    finally:
        signal.signal(signal.SIGINT, orig_sigint)
        signal.signal(signal.SIGTERM, orig_sigterm)

    assert len(captured_token_during_run) == 1
    assert captured_token_during_run[0] and len(captured_token_during_run[0]) >= 20
    assert captured_tunnel_flag == ["1"]
    assert "https://mcp-demo.trycloudflare.com" in (captured_allowed_origins[0] or "")
    assert "VIRALCUTTER_MCP_TOKEN" not in os.environ
    assert "VIRALCUTTER_TUNNEL_ACTIVE" not in os.environ
    assert "VIRALCUTTER_MCP_ALLOWED_ORIGINS" not in os.environ
    assert signal.getsignal(signal.SIGINT) is orig_sigint
    assert signal.getsignal(signal.SIGTERM) is orig_sigterm

    out = capsys.readouterr().out
    assert "https://mcp-demo.trycloudflare.com/mcp" in out
    assert captured_token_during_run[0] in out


def test_http_cross_origin_all_methods_spoof_and_error_redaction(tmp_path, monkeypatch):
    monkeypatch.setenv("VIRALCUTTER_MCP_TOKEN", "http-secret-token-xyz")
    monkeypatch.setenv("VIRALCUTTER_OUTPUT_DIR", str(tmp_path))

    handler = StreamableHTTPHandler(server=create_default_server())
    auth_hdr = "Bearer http-secret-token-xyz"
    sid = _init_http_session(handler, headers={"Authorization": auth_hdr})
    ping_body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode("utf-8")

    # Cross-origin tunnel Origin rejected with 403 across POST, GET, and DELETE
    evil_headers = {
        "Authorization": auth_hdr,
        "Origin": "https://attacker.trycloudflare.com",
        "Host": "127.0.0.1:7860",
        "Accept": "text/event-stream",
        "Mcp-Session-Id": sid,
    }
    assert handler.handle_post_sync(evil_headers, ping_body, client_host="127.0.0.1")[0] == 403
    assert handler.handle_get_meta_sync(evil_headers, client_host="127.0.0.1")[0] == 403
    assert handler.handle_delete_sync(evil_headers, client_host="127.0.0.1")[0] == 403

    # Non-http(s) Origin scheme rejected with 403
    for bad_origin in ("javascript:alert(1)", "file://localhost"):
        code, _, _ = handler.handle_post_sync(
            {"Authorization": auth_hdr, "Origin": bad_origin, "Mcp-Session-Id": sid},
            ping_body,
            client_host="127.0.0.1",
        )
        assert code == 403

    # transport_mode spoof rejected (-32602) on render_clips and reburn_subtitles too
    for tool_name in ("render_clips", "reburn_subtitles"):
        spoof_body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 9,
                "method": "tools/call",
                "params": {
                    "name": tool_name,
                    "arguments": {"project_name": "demo", "transport_mode": "stdio"},
                },
            }
        ).encode("utf-8")
        code, _, body = handler.handle_post_sync(
            {"Authorization": auth_hdr, "Mcp-Session-Id": sid}, spoof_body, client_host="127.0.0.1"
        )
        assert code == 200
        assert json.loads(body)["error"]["code"] == -32602

    # Secrets inside tool error messages are redacted over HTTP
    for idx, secret_val in enumerate(("AIzaSyFakeGoogleKey99999", "http-secret-token-xyz"), start=10):
        err_body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": idx,
                "method": "tools/call",
                "params": {
                    "name": "get_project",
                    "arguments": {"project_name": secret_val},
                },
            }
        ).encode("utf-8")
        code, _, body = handler.handle_post_sync(
            {"Authorization": auth_hdr, "Mcp-Session-Id": sid}, err_body, client_host="127.0.0.1"
        )
        assert code == 200
        body_text = body.decode("utf-8")
        assert secret_val not in body_text
        assert "[REDACTED" in body_text


def test_http_session_state_queue_does_not_shadow_module():
    import typing
    from viralcutter_mcp.transports.http import _SessionState

    http_src = (REPO_ROOT / "viralcutter_mcp" / "transports" / "http.py").read_text(encoding="utf-8")
    assert "from __future__ import annotations" not in http_src
    assert "import queue as _queue" in http_src
    assert typing.get_type_hints(_SessionState)["queue"].__name__ == "Queue"
    assert _SessionState(session_id="py311-regression").queue.empty()


def test_real_fastapi_app_mcp_security_cors_and_api_auth(monkeypatch):
    from fastapi.testclient import TestClient
    from webui.backend.main import app

    monkeypatch.delenv("VIRALCUTTER_MCP_TOKEN", raising=False)
    monkeypatch.delenv("VIRALCUTTER_API_TOKEN", raising=False)
    monkeypatch.delenv("VIRALCUTTER_TUNNEL_ACTIVE", raising=False)
    monkeypatch.delenv("VIRALCUTTER_BIND_HOST", raising=False)
    monkeypatch.delenv("VIRALCUTTER_MCP_ALLOW_ANON", raising=False)
    monkeypatch.delenv("VIRALCUTTER_ALLOW_CUSTOM_CMD", raising=False)

    client = TestClient(app, base_url="http://127.0.0.1:7860")

    # 1. Local /api/v1/* works seamlessly when no tunnel/token is active
    assert client.get("/api/v1/jobs/active").status_code == 200

    # 2. custom_cmd is gated behind VIRALCUTTER_ALLOW_CUSTOM_CMD=1
    r_custom = client.post("/api/v1/jobs/run", json={"custom_cmd": ["python", "-c", "print(1)"]})
    assert r_custom.status_code == 422

    # 3. /mcp is excluded from wildcard CORSMiddleware
    r_opt = client.options(
        "/mcp",
        headers={
            "Origin": "https://evil.example.com",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert "access-control-allow-origin" not in {k.lower() for k in r_opt.headers.keys()}

    # 4. Token active protects BOTH /mcp and /api/v1/*
    monkeypatch.setenv("VIRALCUTTER_MCP_TOKEN", "real-app-secret-tok")

    assert client.get("/api/v1/jobs/active").status_code == 401
    assert client.post("/api/v1/jobs/run", json={"url": "https://youtu.be/abc"}).status_code == 401
    assert (
        client.get(
            "/api/v1/jobs/active",
            headers={"Authorization": "Bearer real-app-secret-tok"},
        ).status_code
        == 200
    )

    # 5. X-Forwarded-Host and DNS rebinding attacks are blocked with 403 and no CORS leak
    r_xfh = client.post(
        "/mcp",
        headers={
            "Authorization": "Bearer real-app-secret-tok",
            "Origin": "https://evil.example.com",
            "X-Forwarded-Host": "evil.example.com",
        },
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": PROTOCOL_VERSION}},
    )
    assert r_xfh.status_code == 403
    assert "access-control-allow-origin" not in {k.lower() for k in r_xfh.headers.keys()}

    r_rebind = client.post(
        "/mcp",
        headers={
            "Authorization": "Bearer real-app-secret-tok",
            "Host": "rebind.evil.com:7860",
            "Origin": "http://rebind.evil.com:7860",
        },
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": PROTOCOL_VERSION}},
    )
    assert r_rebind.status_code == 403

    # 6. Mcp-Session-Id enforcement on POST /mcp, Content-Type 415, Content-Length 413, GET 406, DELETE
    auth = {"Authorization": "Bearer real-app-secret-tok"}
    r_no_sid = client.post("/mcp", headers=auth, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert r_no_sid.status_code == 400

    r_ct = client.post("/mcp", headers={**auth, "Content-Type": "text/plain"}, content=b"{}")
    assert r_ct.status_code == 415

    r_big_hdr = client.post(
        "/mcp",
        headers={**auth, "Content-Type": "application/json", "Content-Length": str(17 * 1024 * 1024)},
        content=b"{}",
    )
    assert r_big_hdr.status_code == 413

    r_init = client.post(
        "/mcp",
        headers=auth,
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": PROTOCOL_VERSION}},
    )
    assert r_init.status_code == 200
    sid = r_init.headers["Mcp-Session-Id"]

    r_status = client.post(
        "/mcp",
        headers={**auth, "Mcp-Session-Id": sid},
        json={"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": "viralcutter://system/status"}},
    )
    assert r_status.status_code == 200
    status_data = json.loads(r_status.json()["result"]["contents"][0]["text"])
    assert status_data["transport_mode"] == "http"

    r_get_406 = client.get("/mcp", headers={**auth, "Accept": "application/json", "Mcp-Session-Id": sid})
    assert r_get_406.status_code == 406

    r_del = client.delete("/mcp", headers={**auth, "Mcp-Session-Id": sid})
    assert r_del.status_code == 200
    assert r_del.json()["status"] == "terminated"

    r_after_del = client.post(
        "/mcp",
        headers={**auth, "Mcp-Session-Id": sid},
        json={"jsonrpc": "2.0", "id": 4, "method": "ping"},
    )
    assert r_after_del.status_code == 404

    # 7. Tunnel active without token fails closed on /api/v1/*
    monkeypatch.delenv("VIRALCUTTER_MCP_TOKEN", raising=False)
    monkeypatch.setenv("VIRALCUTTER_TUNNEL_ACTIVE", "1")
    assert client.get("/api/v1/jobs/active").status_code == 401


@pytest.mark.anyio
async def test_http_pre_auth_never_reads_body_and_enforces_413_and_null_client(monkeypatch):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    monkeypatch.setenv("VIRALCUTTER_MCP_TOKEN", "preauth-tok")
    app = FastAPI()
    app.include_router(create_mcp_router(create_default_server()))

    read_attempted = False

    async def _exploding_stream():
        nonlocal read_attempted
        read_attempted = True
        yield b'{"jsonrpc":"2.0","id":1,"method":"ping"}'

    # Unauthenticated request must reject BEFORE reading request stream
    async with AsyncClient(transport=ASGITransport(app=app, client=("203.0.113.9", 1234)), base_url="http://127.0.0.1:7860") as ac:
        resp = await ac.post("/mcp", content=_exploding_stream(), headers={"Content-Type": "application/json"})
        assert resp.status_code == 401
        assert read_attempted is False

    # Missing client (request.client is None) fails closed even when token is unset
    monkeypatch.delenv("VIRALCUTTER_MCP_TOKEN", raising=False)
    monkeypatch.delenv("VIRALCUTTER_MCP_ALLOW_ANON", raising=False)
    async with AsyncClient(transport=ASGITransport(app=app, client=None), base_url="http://127.0.0.1:7860") as ac:
        resp_null = await ac.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": PROTOCOL_VERSION}},
        )
        assert resp_null.status_code == 401

    # Chunked oversized body without Content-Length returns 413
    monkeypatch.setenv("VIRALCUTTER_MCP_TOKEN", "preauth-tok")

    async def _oversized_chunks():
        chunk = b"x" * (1024 * 1024)
        for _ in range(17):
            yield chunk

    async with AsyncClient(transport=ASGITransport(app=app, client=("127.0.0.1", 1234)), base_url="http://127.0.0.1:7860") as ac:
        resp_big = await ac.post(
            "/mcp",
            content=_oversized_chunks(),
            headers={"Authorization": "Bearer preauth-tok", "Content-Type": "application/json"},
        )
        assert resp_big.status_code == 413


@pytest.mark.anyio
async def test_http_async_sse_stream_delivers_events_and_wakes_on_delete(monkeypatch):
    monkeypatch.delenv("VIRALCUTTER_MCP_TOKEN", raising=False)
    handler = StreamableHTTPHandler(server=create_default_server())
    sid = _init_http_session(handler)

    status_code, hdrs, stream = await handler.handle_get(
        {"Accept": "text/event-stream", "Mcp-Session-Id": sid},
        client_host="127.0.0.1",
        ping_interval=5.0,
    )
    assert status_code == 200
    assert hdrs["Content-Type"] == "text/event-stream"

    first = await anext(stream)
    assert first == ": stream-open\n\n"

    session = handler.sessions[sid]
    session.push_event({"jsonrpc": "2.0", "method": "notifications/message", "params": {"msg": "hi"}})
    ev = await anext(stream)
    assert "event: message" in ev
    assert '"msg": "hi"' in ev

    # DELETE wakes and ends stream cleanly without waiting for ping_interval
    d_code, _, _ = await handler.handle_delete({"Mcp-Session-Id": sid}, client_host="127.0.0.1")
    assert d_code == 200
    with pytest.raises(StopAsyncIteration):
        await anext(stream)


def test_http_session_cap_batch_cap_and_failing_batch_init(monkeypatch):
    monkeypatch.delenv("VIRALCUTTER_MCP_TOKEN", raising=False)
    handler = StreamableHTTPHandler(server=create_default_server(), max_sessions=2, max_batch_size=2)

    init_ok = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": PROTOCOL_VERSION}}
    ).encode("utf-8")
    # Batch with failing initialize must NOT mint Mcp-Session-Id
    bad_init_batch = json.dumps(
        [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        ]
    ).encode("utf-8")
    code, hdrs, body = handler.handle_post_sync({}, bad_init_batch, client_host="127.0.0.1")
    assert code == 200
    assert "Mcp-Session-Id" not in hdrs
    assert "error" in json.loads(body)[0]

    # Batch size cap -> 400
    over_batch = json.dumps([{"jsonrpc": "2.0", "id": i, "method": "ping"} for i in range(3)]).encode("utf-8")
    assert handler.handle_post_sync({}, over_batch, client_host="127.0.0.1")[0] == 400

    # Session cap -> 503 on 3rd session
    assert handler.handle_post_sync({}, init_ok, client_host="127.0.0.1")[0] == 200
    assert handler.handle_post_sync({}, init_ok, client_host="127.0.0.1")[0] == 200
    assert handler.handle_post_sync({}, init_ok, client_host="127.0.0.1")[0] == 503


def test_runner_local_default_host_is_loopback():
    from webui.runner import main as runner_main

    with patch("webui.runner.launch_modern_webui") as mock_launch:
        runner_main([])
        mock_launch.assert_called_once()
        assert mock_launch.call_args.kwargs["host"] == "127.0.0.1"


def test_security_drive_boundary_symlink_and_svg_removed(tmp_path, monkeypatch):
    from viralcutter_mcp.security import (
        ALLOWED_IMAGE_EXTENSIONS,
        SecurityError,
        is_drive_path,
        resolve_input_video_path,
    )
    from webui.backend.schemas.jobs import JobRunRequest

    assert ".svg" not in ALLOWED_IMAGE_EXTENSIONS
    assert is_drive_path("/content/drive/MyDrive/video.mp4") is True
    assert is_drive_path("/content/drive_secrets/secret.mp4") is False

    # JobRunRequest guards against writing to protected VIRALS/uploads
    req = JobRunRequest(project_name="uploads")
    with pytest.raises(ValueError):
        req.to_cli_args("python", "main_improved.py")

    # Symlink input.mp4 inside directory escaping VIRALS is blocked in http mode
    virals_dir = tmp_path / "virals"
    proj_dir = virals_dir / "demo_proj"
    proj_dir.mkdir(parents=True)
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"secret")
    monkeypatch.setenv("VIRALCUTTER_OUTPUT_DIR", str(virals_dir))

    link_path = proj_dir / "input.mp4"
    try:
        os.symlink(str(outside), str(link_path))
    except (OSError, NotImplementedError):
        # Fallback when OS forbids unprivileged symlinks: simulate symlink resolution of input.mp4 -> outside
        link_path.write_bytes(b"placeholder")
        orig_resolve = Path.resolve

        def _fake_resolve(self, strict=False):
            if self == link_path:
                return outside
            return orig_resolve(self, strict=strict)

        monkeypatch.setattr(Path, "resolve", _fake_resolve)

    with pytest.raises(SecurityError):
        resolve_input_video_path(str(proj_dir), transport_mode="http")


def test_real_fastapi_app_with_spa_dist_serves_spa_and_routes_mcp(tmp_path, monkeypatch):
    import importlib
    from fastapi.testclient import TestClient
    import webui.backend.config as backend_config
    import webui.backend.main as backend_main

    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "index.html").write_text("<html><body><div id='root'></div></body></html>", encoding="utf-8")

    monkeypatch.setattr(backend_config, "FRONTEND_DIST_DIR", dist_dir)
    monkeypatch.setenv("VIRALCUTTER_MCP_TOKEN", "spa-mcp-tok")
    try:
        reloaded_main = importlib.reload(backend_main)
        client = TestClient(reloaded_main.app, base_url="http://127.0.0.1:7860")

        # SPA catch-all serves index.html
        spa_res = client.get("/library", headers={"Accept": "text/html"})
        assert spa_res.status_code == 200
        assert "<div id='root'></div>" in spa_res.text

        # /mcp POST/GET/DELETE still routed BEFORE SPA catch-all
        init_res = client.post(
            "/mcp",
            headers={"Authorization": "Bearer spa-mcp-tok"},
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": PROTOCOL_VERSION}},
        )
        assert init_res.status_code == 200
        sid = init_res.headers["Mcp-Session-Id"]

        del_res = client.delete("/mcp", headers={"Authorization": "Bearer spa-mcp-tok", "Mcp-Session-Id": sid})
        assert del_res.status_code == 200
    finally:
        monkeypatch.undo()
        importlib.reload(backend_main)
