"""Tests for MCP JSON-RPC 2.0 protocol and Stdio subprocess transport."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from viralcutter_mcp import PROTOCOL_VERSION
from viralcutter_mcp.catalog import create_default_server
from viralcutter_mcp.protocol import INVALID_PARAMS, INVALID_REQUEST, METHOD_NOT_FOUND, PARSE_ERROR

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_initialize_ping_and_capabilities():
    server = create_default_server()
    raw = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}},
        }
    )
    resp = json.loads(server.handle_raw_message_sync(raw))
    assert resp["jsonrpc"] == "2.0"
    assert resp["id"] == 1
    assert resp["result"]["protocolVersion"] == PROTOCOL_VERSION
    assert "tools" in resp["result"]["capabilities"]
    assert "resources" in resp["result"]["capabilities"]
    assert "prompts" in resp["result"]["capabilities"]

    # Notification yields None
    notif = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert server.handle_raw_message_sync(notif) is None

    # Ping
    ping_resp = json.loads(
        server.handle_raw_message_sync(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}))
    )
    assert ping_resp["result"] == {}


def test_list_all_22_tools_resources_templates_and_prompts():
    server = create_default_server()

    tools_resp = json.loads(
        server.handle_raw_message_sync(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}))
    )
    tool_names = [t["name"] for t in tools_resp["result"]["tools"]]
    expected_tools = {
        "get_system_info",
        "list_projects",
        "get_project",
        "rename_project",
        "delete_project",
        "export_project",
        "list_clips",
        "list_gdrive_videos",
        "prepare_video",
        "read_transcript",
        "get_analysis_guide",
        "analyze_gaming_signals",
        "list_broll_templates",
        "list_subtitle_presets",
        "save_viral_segments",
        "render_clips",
        "reburn_subtitles",
        "read_clip_subtitles",
        "update_clip_subtitles",
        "get_job_status",
        "get_job_logs",
        "cancel_job",
    }
    assert set(tool_names) == expected_tools
    assert len(tool_names) == 22

    res_resp = json.loads(
        server.handle_raw_message_sync(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "resources/list"}))
    )
    uris = {r["uri"] for r in res_resp["result"]["resources"]}
    assert uris == {
        "viralcutter://prompt-template",
        "viralcutter://broll-templates",
        "viralcutter://subtitle-presets",
        "viralcutter://system/status",
    }

    tmpl_resp = json.loads(
        server.handle_raw_message_sync(
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "resources/templates/list"})
        )
    )
    tmpl_uris = {t["uriTemplate"] for t in tmpl_resp["result"]["resourceTemplates"]}
    assert tmpl_uris == {
        "viralcutter://projects/{project_name}/transcript",
        "viralcutter://projects/{project_name}/segments",
        "viralcutter://projects/{project_name}/clips",
    }

    prompt_resp = json.loads(
        server.handle_raw_message_sync(json.dumps({"jsonrpc": "2.0", "id": 4, "method": "prompts/list"}))
    )
    prompt_names = {p["name"] for p in prompt_resp["result"]["prompts"]}
    assert prompt_names == {
        "analyze_podcast_viral_segments",
        "analyze_smart_clipping_narrative",
        "analyze_gaming_highlights",
    }


def test_jsonrpc_error_codes_and_batch():
    server = create_default_server()

    parse_err = json.loads(server.handle_raw_message_sync("{not valid json"))
    assert parse_err["error"]["code"] == PARSE_ERROR

    empty_batch = json.loads(server.handle_raw_message_sync("[]"))
    assert empty_batch["error"]["code"] == INVALID_REQUEST

    bad_method = json.loads(
        server.handle_raw_message_sync(json.dumps({"jsonrpc": "2.0", "id": 10, "method": "nonexistent/method"}))
    )
    assert bad_method["error"]["code"] == METHOD_NOT_FOUND

    unknown_tool = json.loads(
        server.handle_raw_message_sync(
            json.dumps({"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": "nope"}})
        )
    )
    assert unknown_tool["error"]["code"] == INVALID_PARAMS

    missing_req = json.loads(
        server.handle_raw_message_sync(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 12,
                    "method": "tools/call",
                    "params": {"name": "get_project", "arguments": {}},
                }
            )
        )
    )
    assert missing_req["error"]["code"] == INVALID_PARAMS

    # Batch with notification + ping + logging/setLevel
    batch_raw = json.dumps(
        [
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 21, "method": "ping"},
            {"jsonrpc": "2.0", "id": 22, "method": "logging/setLevel", "params": {"level": "debug"}},
        ]
    )
    batch_resp = json.loads(server.handle_raw_message_sync(batch_raw))
    assert len(batch_resp) == 2
    assert [r["id"] for r in batch_resp] == [21, 22]


def test_prompts_get_and_static_resources():
    server = create_default_server()

    p_resp = json.loads(
        server.handle_raw_message_sync(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "prompts/get",
                    "params": {
                        "name": "analyze_podcast_viral_segments",
                        "arguments": {"project_name": "demo_proj"},
                    },
                }
            )
        )
    )
    assert "messages" in p_resp["result"]
    assert "demo_proj" in p_resp["result"]["messages"][0]["content"]["text"]

    r_resp = json.loads(
        server.handle_raw_message_sync(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "resources/read",
                    "params": {"uri": "viralcutter://broll-templates"},
                }
            )
        )
    )
    contents = r_resp["result"]["contents"]
    assert len(contents) == 1
    parsed = json.loads(contents[0]["text"])
    assert parsed["count"] >= 7


def test_stdio_subprocess_roundtrip_via_launcher(tmp_path):
    """Verify real OS pipe stdio transport via scripts/launch_mcp.py produces pure JSON-RPC on stdout."""
    env = dict(os.environ)
    env["VIRALCUTTER_OUTPUT_DIR"] = str(tmp_path)
    env["VIRALCUTTER_PYTHON"] = sys.executable

    requests_lines = [
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": PROTOCOL_VERSION}}),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "get_system_info", "arguments": {}}}),
        json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_projects", "arguments": {}}}),
    ]
    stdin_payload = "\n".join(requests_lines) + "\n"

    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "launch_mcp.py")],
        input=stdin_payload,
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        env=env,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, f"stderr: {proc.stderr}"

    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    assert len(lines) == 3, f"Expected 3 JSON-RPC responses, got: {lines}"
    parsed = [json.loads(ln) for ln in lines]
    assert [p["id"] for p in parsed] == [1, 2, 3]
    assert parsed[1]["result"]["isError"] is False
    assert parsed[1]["result"]["structuredContent"]["status"] == "ok"
    assert parsed[2]["result"]["structuredContent"]["count"] == 0


@pytest.mark.parametrize(
    "entrypoint_args",
    [
        [sys.executable, "-u", "-m", "viralcutter_mcp"],
        [sys.executable, str(REPO_ROOT / "scripts" / "launch_mcp.py")],
    ],
    ids=["python_m_viralcutter_mcp", "scripts_launch_mcp"],
)
def test_stdio_subprocess_e2e_both_entrypoints_pure_json(tmp_path, entrypoint_args):
    """Live Stdio E2E for both `python -m viralcutter_mcp` and `scripts/launch_mcp.py`."""
    env = dict(os.environ)
    env["VIRALCUTTER_OUTPUT_DIR"] = str(tmp_path)
    env["VIRALCUTTER_PYTHON"] = sys.executable

    requests_lines = [
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}},
            }
        ),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
        json.dumps({"jsonrpc": "2.0", "id": 3, "method": "resources/list"}),
        json.dumps({"jsonrpc": "2.0", "id": 4, "method": "prompts/list"}),
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "get_system_info", "arguments": {}},
            }
        ),
    ]
    stdin_payload = "\n".join(requests_lines) + "\n"

    proc = subprocess.run(
        entrypoint_args,
        input=stdin_payload,
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        env=env,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, f"stderr: {proc.stderr}"

    raw_lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    assert len(raw_lines) == 5, f"Expected 5 pure JSON-RPC lines on stdout, got: {proc.stdout!r}"

    parsed = []
    for ln in raw_lines:
        obj = json.loads(ln)  # Fails immediately on any non-JSON stdout pollution
        assert obj.get("jsonrpc") == "2.0"
        parsed.append(obj)

    assert [p["id"] for p in parsed] == [1, 2, 3, 4, 5]
    assert parsed[0]["result"]["protocolVersion"] == PROTOCOL_VERSION
    assert len(parsed[1]["result"]["tools"]) == 22
    assert len(parsed[2]["result"]["resources"]) == 4
    assert len(parsed[3]["result"]["prompts"]) == 3
    assert parsed[4]["result"]["isError"] is False
    assert parsed[4]["result"]["structuredContent"]["status"] == "ok"


def test_protocol_structured_content_redaction_and_jsonrpc_edge_cases(tmp_path, monkeypatch):
    import io
    from viralcutter_mcp.protocol import RESOURCE_NOT_FOUND, format_tool_result
    from viralcutter_mcp.transports.stdio import StdioTransport

    monkeypatch.setenv("VIRALCUTTER_MCP_TOKEN", "top-secret-mcp-tok-999")
    monkeypatch.setenv("VIRALCUTTER_OUTPUT_DIR", str(tmp_path))

    # 1. Recursive redaction inside structuredContent (non-error dict/list/nested)
    payload = {
        "active_job": {"error": "failed with --api-key mysecret123 and AIzaSyFakeKey123456"},
        "logs": [
            {"message": "Authorization: Bearer bearer_tok_xyz", "extra": "sk-proj1234567890abcd"},
            "top-secret-mcp-tok-999",
        ],
    }
    res = format_tool_result(payload, is_error=False)
    sc_str = json.dumps(res["structuredContent"])
    for secret in ("mysecret123", "AIzaSyFakeKey123456", "bearer_tok_xyz", "sk-proj1234567890abcd", "top-secret-mcp-tok-999"):
        assert secret not in sc_str
        assert secret not in res["content"][0]["text"]

    server = create_default_server()

    # 2. notifications/* with an "id" must NOT be silently swallowed
    notif_with_id = json.loads(
        server.handle_raw_message_sync(
            json.dumps({"jsonrpc": "2.0", "id": 77, "method": "notifications/initialized"})
        )
    )
    assert notif_with_id["id"] == 77
    assert notif_with_id["error"]["code"] == INVALID_REQUEST

    # 3. Invalid "id" types (bool, dict, list) -> INVALID_REQUEST
    for bad_id in (True, {"k": "v"}, [1, 2]):
        err = json.loads(
            server.handle_raw_message_sync(
                json.dumps({"jsonrpc": "2.0", "id": bad_id, "method": "ping"})
            )
        )
        assert err["error"]["code"] == INVALID_REQUEST

    # 4. initialize missing protocolVersion -> INVALID_PARAMS
    init_err = json.loads(
        server.handle_raw_message_sync(
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {}})
        )
    )
    assert init_err["error"]["code"] == INVALID_PARAMS

    # 5. resources/read unknown URI or FileNotFoundError -> -32002 (RESOURCE_NOT_FOUND)
    res_nf = json.loads(
        server.handle_raw_message_sync(
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": "viralcutter://nope"}})
        )
    )
    assert res_nf["error"]["code"] == RESOURCE_NOT_FOUND

    res_proj_nf = json.loads(
        server.handle_raw_message_sync(
            json.dumps({"jsonrpc": "2.0", "id": 4, "method": "resources/read", "params": {"uri": "viralcutter://projects/missing_proj/segments"}})
        )
    )
    assert res_proj_nf["error"]["code"] == RESOURCE_NOT_FOUND

    # 6. NaN/Infinity rejected by StdioTransport
    in_stream = io.BytesIO(b'{"jsonrpc":"2.0","id":5,"method":"ping","params":{"x":NaN}}\n')
    out_stream = io.BytesIO()
    StdioTransport(server=server, input_stream=in_stream, output_stream=out_stream).run()
    nan_resp = json.loads(out_stream.getvalue().decode("utf-8").strip())
    assert nan_resp["error"]["code"] == PARSE_ERROR

    # 7. Transcript resource includes truncation notice when > 20,000 chars
    proj_dir = tmp_path / "long_proj"
    proj_dir.mkdir()
    segs = [
        {"start": float(i), "end": float(i + 1), "text": f"word_{i} " + ("x" * 120)}
        for i in range(250)
    ]
    (proj_dir / "input.json").write_text(json.dumps({"segments": segs, "language": "en"}), encoding="utf-8")
    tr_resp = json.loads(
        server.handle_raw_message_sync(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "resources/read",
                    "params": {"uri": "viralcutter://projects/long_proj/transcript"},
                }
            )
        )
    )
    tr_text = tr_resp["result"]["contents"][0]["text"]
    assert "[TRUNCATED:" in tr_text


def test_stdio_partial_write_loop_and_launcher_validation(tmp_path, monkeypatch):
    import io
    from scripts.launch_mcp import resolve_python_executable
    from viralcutter_mcp.transports.stdio import StdioTransport

    class _PartialWriteStream:
        def __init__(self) -> None:
            self.buf = bytearray()
            self.write_calls = 0

        def write(self, b) -> int:
            self.write_calls += 1
            chunk = bytes(b)[:5]
            self.buf.extend(chunk)
            return len(chunk)

        def flush(self) -> None:
            pass

    server = create_default_server()
    in_stream = io.BytesIO(b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n')
    out_stream = _PartialWriteStream()
    StdioTransport(server=server, input_stream=in_stream, output_stream=out_stream).run()

    assert out_stream.write_calls > 10
    parsed = json.loads(out_stream.buf.decode("utf-8").strip())
    assert len(parsed["result"]["tools"]) == 22

    # VIRALCUTTER_PYTHON pointing to a directory must NOT be selected
    bad_dir = tmp_path / "not_a_file"
    bad_dir.mkdir()
    monkeypatch.setenv("VIRALCUTTER_PYTHON", str(bad_dir))
    fake_root = tmp_path / "repo"
    venv_py = fake_root / ".venv" / ("Scripts" if os.name == "nt" else "bin") / ("python.exe" if os.name == "nt" else "python")
    venv_py.parent.mkdir(parents=True)
    venv_py.write_text("", encoding="utf-8")
    assert resolve_python_executable(fake_root) == str(venv_py)
