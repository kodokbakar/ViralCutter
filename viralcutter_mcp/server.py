"""MCPServer orchestrating registry + protocol dispatcher (sync + async)."""

import json
from typing import Any, Dict, Optional

from viralcutter_mcp.protocol import MCPProtocolHandler, PARSE_ERROR, make_error_response
from viralcutter_mcp.registry import Registry


class MCPServer:
    """High-level ViralCutter MCP server shared by Stdio and Streamable HTTP transports."""

    def __init__(self, registry: Optional[Registry] = None, server_name: str = "viralcutter-mcp") -> None:
        self.registry = registry if registry is not None else Registry()
        self.protocol = MCPProtocolHandler(self.registry, server_name=server_name)

    def handle_json_payload_sync(
        self, payload: Any, context: Optional[Dict[str, Any]] = None
    ) -> Optional[Any]:
        return self.protocol.handle_message_sync(payload, context=context)

    def handle_raw_message_sync(
        self, raw_text: str, context: Optional[Dict[str, Any]] = None
    ) -> Optional[str]:
        try:
            payload = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            err = make_error_response(None, PARSE_ERROR, f"Parse error: {exc}")
            return json.dumps(err, ensure_ascii=False)

        resp = self.handle_json_payload_sync(payload, context=context)
        if resp is None:
            return None
        return json.dumps(resp, ensure_ascii=False)

    async def handle_json_payload(
        self, payload: Any, context: Optional[Dict[str, Any]] = None
    ) -> Optional[Any]:
        return await self.protocol.handle_message(payload, context=context)

    async def handle_raw_message(
        self, raw_text: str, context: Optional[Dict[str, Any]] = None
    ) -> Optional[str]:
        try:
            payload = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            err = make_error_response(None, PARSE_ERROR, f"Parse error: {exc}")
            return json.dumps(err, ensure_ascii=False)

        resp = await self.handle_json_payload(payload, context=context)
        if resp is None:
            return None
        return json.dumps(resp, ensure_ascii=False)
