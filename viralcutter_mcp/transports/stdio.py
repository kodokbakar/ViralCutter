"""Line-delimited JSON-RPC 2.0 over stdio transport (100% pure stdlib, zero asyncio.run)."""

import sys
import threading
from typing import BinaryIO, Optional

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
        with self._write_lock:
            self.output_stream.write(data)
            self.output_stream.flush()

    def run(self) -> None:
        while True:
            raw_bytes = self.input_stream.readline()
            if not raw_bytes:
                break
            line = raw_bytes.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            response = self.server.handle_raw_message_sync(
                line, context={"transport_mode": "stdio"}
            )
            if response is not None:
                self._write_line(response)
