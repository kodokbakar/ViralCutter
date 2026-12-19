"""Line-delimited JSON-RPC 2.0 over stdio transport (100% pure stdlib, zero asyncio.run)."""

import json
import sys
import threading
from typing import BinaryIO, Optional

from viralcutter_mcp.protocol import PARSE_ERROR, make_error_response, parse_json_strict
from viralcutter_mcp.server import MCPServer


class StdioTransport:
    """Synchronous line-delimited UTF-8 JSON-RPC transport over dedicated binary streams."""

    def __init__(
        self,
        server: MCPServer,
        input_stream: Optional[BinaryIO] = None,
        output_stream: Optional[BinaryIO] = None,
    ) -> None:
        self.server = server
        self.input_stream = input_stream if input_stream is not None else sys.stdin.buffer
        self.output_stream = output_stream if output_stream is not None else sys.stdout.buffer
        self._write_lock = threading.Lock()

    def _write_line(self, line: str) -> None:
        data = (line + "\n").encode("utf-8")
        view = memoryview(data)
        with self._write_lock:
            written = 0
            total = len(view)
            while written < total:
                n = self.output_stream.write(view[written:])
                if n is None:
                    break
                if n == 0:
                    raise OSError("Short write: output stream wrote 0 bytes")
                written += n
            self.output_stream.flush()

    def run(self) -> None:
        while True:
            raw_bytes = self.input_stream.readline()
            if not raw_bytes:
                break
            line = raw_bytes.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                payload = parse_json_strict(line)
            except (json.JSONDecodeError, ValueError) as exc:
                err_line = json.dumps(
                    make_error_response(None, PARSE_ERROR, f"Parse error: {exc}"),
                    ensure_ascii=False,
                    allow_nan=False,
                )
                self._write_line(err_line)
                continue

            resp = self.server.handle_json_payload_sync(
                payload, context={"transport_mode": "stdio"}
            )
            if resp is not None:
                self._write_line(
                    json.dumps(resp, ensure_ascii=False, allow_nan=False)
                )
