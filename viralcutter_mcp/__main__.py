"""Stdio entrypoint for `python -m viralcutter_mcp`."""

import os
import sys
from pathlib import Path

# CRITICAL: Duplicate fd 1 for exclusive JSON-RPC protocol output BEFORE importing
# any module that could accidentally print to stdout.
_proto_fd = os.dup(1)
os.dup2(2, 1)
sys.stdout = sys.stderr
_proto_stream = os.fdopen(_proto_fd, "wb", buffering=0)

_REPO_ROOT = Path(__file__).resolve().parent.parent
os.chdir(str(_REPO_ROOT))
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from viralcutter_mcp.catalog import create_default_server  # noqa: E402
from viralcutter_mcp.transports.stdio import StdioTransport  # noqa: E402


def main() -> int:
    server = create_default_server()
    transport = StdioTransport(server=server, output_stream=_proto_stream)
    try:
        transport.run()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
