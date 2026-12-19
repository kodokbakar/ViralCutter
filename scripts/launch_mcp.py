"""Cross-platform zero-dependency launcher for ViralCutter MCP Stdio Server."""

import os
import subprocess
import sys
from pathlib import Path


def resolve_python_executable(repo_root: Path) -> str:
    """Resolve the preferred Python interpreter without printing to stdout."""
    env_py = os.environ.get("VIRALCUTTER_PYTHON", "").strip()
    if env_py and Path(env_py).is_file():
        return env_py

    candidates = [
        repo_root / ".venv" / "Scripts" / "python.exe",
        repo_root / ".venv" / "bin" / "python",
        Path("/content/viralcutter-venv/bin/python"),
    ]
    for cand in candidates:
        if cand.is_file():
            return str(cand)

    return sys.executable


def main() -> int:
    repo_root = Path(__file__).resolve().parent.parent
    python_exec = resolve_python_executable(repo_root)
    cmd = [python_exec, "-u", "-m", "viralcutter_mcp", *sys.argv[1:]]
    if os.name == "posix":
        os.chdir(str(repo_root))
        os.execv(python_exec, cmd)

    proc = subprocess.Popen(
        cmd,
        cwd=str(repo_root),
        stdin=sys.stdin,
        stdout=sys.stdout,
        stderr=sys.stderr,
    )
    try:
        return int(proc.wait())
    except KeyboardInterrupt:
        proc.terminate()
        try:
            return int(proc.wait(timeout=5))
        except subprocess.TimeoutExpired:
            proc.kill()
            return int(proc.wait())


if __name__ == "__main__":
    raise SystemExit(main())
