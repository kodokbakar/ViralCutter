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
    ping_body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode("utf-8")

    # Token set -> require exact Bearer
    monkeypatch.setenv("VIRALCUTTER_MCP_TOKEN", "super-secret-token-123")
    code, _, _ = handler.handle_post_sync({}, ping_body, client_host="127.0.0.1")
    assert code == 401

    code, _, _ = handler.handle_post_sync(
        {"Authorization": "Bearer wrong"}, ping_body, client_host="127.0.0.1"
    )
    assert code == 401

    code, _, _ = handler.handle_post_sync(
        {"Authorization": "Bearer super-secret-token-123"},
        ping_body,
        client_host="198.51.100.10",
    )
    assert code == 200

    # Token unset -> loopback allowed only if NOT proxied
    monkeypatch.delenv("VIRALCUTTER_MCP_TOKEN", raising=False)
    monkeypatch.delenv("VIRALCUTTER_MCP_ALLOW_ANON", raising=False)

    code, _, _ = handler.handle_post_sync({}, ping_body, client_host="127.0.0.1")
    assert code == 200

    code, _, _ = handler.handle_post_sync(
        {"X-Forwarded-For": "203.0.113.5"}, ping_body, client_host="127.0.0.1"
    )
    assert code == 401

    code, _, _ = handler.handle_post_sync(
        {"CF-Connecting-IP": "203.0.113.5"}, ping_body, client_host="127.0.0.1"
    )
    assert code == 401

    code, _, _ = handler.handle_post_sync({}, ping_body, client_host="203.0.113.5")
    assert code == 401


def test_http_origin_dns_rebinding_protection(monkeypatch):
    monkeypatch.delenv("VIRALCUTTER_MCP_TOKEN", raising=False)
    monkeypatch.delenv("VIRALCUTTER_MCP_ALLOWED_ORIGINS", raising=False)

    handler = StreamableHTTPHandler(server=create_default_server())
    ping_body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode("utf-8")

    # Evil origin -> 403
    code, _, _ = handler.handle_post_sync(
        {"Origin": "https://evil.example.com"}, ping_body, client_host="127.0.0.1"
    )
    assert code == 403

    # Cross-origin tunnel attack against localhost Host -> 403
    code, _, _ = handler.handle_post_sync(
        {"Origin": "https://attacker.trycloudflare.com", "Host": "127.0.0.1:7860"},
        ping_body,
        client_host="127.0.0.1",
    )
    assert code == 403

    # Allowed origins: localhost, matching Host / X-Forwarded-Host, or VIRALCUTTER_MCP_ALLOWED_ORIGINS
    code, _, _ = handler.handle_post_sync(
        {"Origin": "http://localhost:5173", "Host": "127.0.0.1:7860"},
        ping_body,
        client_host="127.0.0.1",
    )
    assert code == 200

    code, _, _ = handler.handle_post_sync(
        {"Origin": "https://my-app.trycloudflare.com", "Host": "my-app.trycloudflare.com"},
        ping_body,
        client_host="127.0.0.1",
    )
    assert code == 200

    code, _, _ = handler.handle_post_sync(
        {
            "Origin": "https://my-app.trycloudflare.com",
            "Host": "127.0.0.1:7860",
            "X-Forwarded-Host": "my-app.trycloudflare.com",
        },
        ping_body,
        client_host="127.0.0.1",
    )
    assert code == 200

    # Extra allowed origin via env
    monkeypatch.setenv("VIRALCUTTER_MCP_ALLOWED_ORIGINS", "https://trusted.antigravity.dev")
    code, _, _ = handler.handle_post_sync(
        {"Origin": "https://trusted.antigravity.dev"}, ping_body, client_host="127.0.0.1"
    )
    assert code == 200


def test_http_get_rejects_non_sse_accept(monkeypatch):
    monkeypatch.delenv("VIRALCUTTER_MCP_TOKEN", raising=False)
    handler = StreamableHTTPHandler(server=create_default_server())
    code, hdrs, _ = handler.handle_get_meta_sync(
        {"Accept": "application/json"}, client_host="127.0.0.1"
    )
    assert code == 405
    assert "POST" in hdrs["Allow"]


def test_http_cannot_spoof_transport_mode_to_bypass_path_security(tmp_path, monkeypatch):
    monkeypatch.delenv("VIRALCUTTER_MCP_TOKEN", raising=False)
    virals_dir = tmp_path / "virals"
    virals_dir.mkdir()
    monkeypatch.setenv("VIRALCUTTER_OUTPUT_DIR", str(virals_dir))

    outside_video = tmp_path / "host_secret_outside.mp4"
    outside_video.write_bytes(b"fake-video")

    server = create_default_server()
    handler = StreamableHTTPHandler(server=server)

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
    code, _, body = handler.handle_post_sync({}, spoof_body, client_host="127.0.0.1")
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
    code, _, body = handler.handle_post_sync({}, http_body, client_host="127.0.0.1")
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

    if (
        importlib.util.find_spec("fastapi") is not None
        and importlib.util.find_spec("httpx") is not None
    ):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        monkeypatch.delenv("VIRALCUTTER_MCP_TOKEN", raising=False)
        monkeypatch.delenv("VIRALCUTTER_MCP_ALLOW_ANON", raising=False)
        app = FastAPI()
        app.include_router(create_mcp_router(create_default_server()))
        resp = TestClient(app).post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": PROTOCOL_VERSION},
            },
        )
        assert resp.status_code == 200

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
    monkeypatch.delenv("VIRALCUTTER_MCP_TOKEN", raising=False)
    from webui.runner import build_cli_parser, launch_modern_webui

    mock_tunnel_cls = MagicMock()
    mock_tunnel_inst = MagicMock()
    mock_tunnel_cls.return_value = mock_tunnel_inst
    mock_tunnel_inst.start.return_value = "https://mcp-demo.trycloudflare.com"

    captured_token_during_run = []

    def _fake_uvicorn(*args, **kwargs):
        captured_token_during_run.append(os.environ.get("VIRALCUTTER_MCP_TOKEN"))

    with patch("webui.runner.CloudflaredTunnel", mock_tunnel_cls), \
         patch("webui.runner.ensure_frontend_built"), \
         patch("webui.backend.config.ensure_directories"), \
         patch.dict("sys.modules", {"uvicorn": MagicMock(run=_fake_uvicorn)}):
        parser = build_cli_parser()
        args = parser.parse_args(["--colab", "--tunnel", "cloudflare"])
        launch_modern_webui(args, host="0.0.0.0", port=7860, tunnel_type="cloudflare")

    assert len(captured_token_during_run) == 1
    assert captured_token_during_run[0] and len(captured_token_during_run[0]) >= 20
    assert "VIRALCUTTER_MCP_TOKEN" not in os.environ

    out = capsys.readouterr().out
    assert "https://mcp-demo.trycloudflare.com/mcp" in out
    assert captured_token_during_run[0] in out


def test_http_cross_origin_all_methods_spoof_and_error_redaction(tmp_path, monkeypatch):
    monkeypatch.setenv("VIRALCUTTER_MCP_TOKEN", "http-secret-token-xyz")
    monkeypatch.setenv("VIRALCUTTER_OUTPUT_DIR", str(tmp_path))

    handler = StreamableHTTPHandler(server=create_default_server())
    auth_hdr = "Bearer http-secret-token-xyz"
    ping_body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode("utf-8")

    # Cross-origin tunnel Origin rejected with 403 across POST, GET, and DELETE
    evil_headers = {
        "Authorization": auth_hdr,
        "Origin": "https://attacker.trycloudflare.com",
        "Host": "127.0.0.1:7860",
        "Accept": "text/event-stream",
        "Mcp-Session-Id": "any-sid",
    }
    assert handler.handle_post_sync(evil_headers, ping_body, client_host="127.0.0.1")[0] == 403
    assert handler.handle_get_meta_sync(evil_headers, client_host="127.0.0.1")[0] == 403
    assert handler.handle_delete_sync(evil_headers, client_host="127.0.0.1")[0] == 403

    # Non-http(s) Origin scheme rejected with 403
    for bad_origin in ("javascript:alert(1)", "file://localhost"):
        code, _, _ = handler.handle_post_sync(
            {"Authorization": auth_hdr, "Origin": bad_origin},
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
            {"Authorization": auth_hdr}, spoof_body, client_host="127.0.0.1"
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
            {"Authorization": auth_hdr}, err_body, client_host="127.0.0.1"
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
