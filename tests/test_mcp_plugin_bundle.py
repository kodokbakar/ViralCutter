"""Tests for Antigravity plugin bundle under .agents/plugins/viralcutter-mcp/."""

import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_DIR = REPO_ROOT / ".agents" / "plugins" / "viralcutter-mcp"


def test_plugin_bundle_files_and_schema():
    plugin_json_path = PLUGIN_DIR / "plugin.json"
    mcp_cfg_path = PLUGIN_DIR / "mcp_config.json"
    remote_cfg_path = PLUGIN_DIR / "mcp_config.remote.example.json"
    skill_path = PLUGIN_DIR / "skills" / "viralcutter" / "SKILL.md"

    for p in (plugin_json_path, mcp_cfg_path, remote_cfg_path, skill_path):
        assert p.is_file(), f"Missing plugin bundle file: {p}"

    plugin_data = json.loads(plugin_json_path.read_text(encoding="utf-8"))
    assert plugin_data["name"] == "viralcutter-mcp"
    assert plugin_data["mcpConfig"] == "mcp_config.json"
    assert "skills/viralcutter/SKILL.md" in plugin_data["skills"]

    mcp_cfg = json.loads(mcp_cfg_path.read_text(encoding="utf-8"))
    srv = mcp_cfg["mcpServers"]["viralcutter"]
    assert srv["command"] == "python"
    assert srv["args"] == ["scripts/launch_mcp.py"]

    remote_cfg = json.loads(remote_cfg_path.read_text(encoding="utf-8"))
    remote_srv = remote_cfg["mcpServers"]["viralcutter-remote"]
    assert remote_srv["url"].endswith("/mcp")
    assert "Authorization" in remote_srv["headers"]
    assert remote_srv["headers"]["Authorization"].startswith("Bearer ")

    skill_md = skill_path.read_text(encoding="utf-8")
    for keyword in (
        "prepare_video",
        "read_transcript",
        "get_analysis_guide",
        "save_viral_segments",
        "render_clips",
        "smart_clipping",
        "analyze_gaming_signals",
        "reburn_subtitles",
        "VIRALCUTTER_MCP_TOKEN",
    ):
        assert keyword in skill_md


def test_mcp_entrypoint_version_writes_only_to_stderr():
    import subprocess
    import sys

    proc = subprocess.run(
        [sys.executable, "-m", "viralcutter_mcp", "--version"],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0
    assert proc.stdout == ""
    assert "viralcutter-mcp" in proc.stderr
