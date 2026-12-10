"""Streamable HTTP (/mcp) transport handler and lazy FastAPI router."""

from __future__ import annotations

import asyncio
import json
import queue as _queue
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Dict, Optional, Tuple

from viralcutter_mcp.protocol import INVALID_REQUEST, PARSE_ERROR, make_error_response
from viralcutter_mcp.security import authorize_http_request, validate_origin_header
from viralcutter_mcp.server import MCPServer


def _get_header_ci(headers: Dict[str, str], name: str) -> str:
    target = name.lower()
    for k, v in (headers or {}).items():
        if str(k).lower() == target:
            return str(v)
    return ""


@dataclass
class _SessionState:
    session_id: str
    created_at: float = field(default_factory=time.monotonic)
    last_seen: float = field(default_factory=time.monotonic)
    queue: _queue.Queue = field(default_factory=_queue.Queue)
    closed: bool = False


class StreamableHTTPHandler:
    """Pure-Python Streamable HTTP (MCP 2025-03-26) protocol handler (sync + async)."""

    def __init__(self, server: MCPServer, session_ttl: float = 3600.0) -> None:
        self.server = server
        self.session_ttl = float(session_ttl)
        self.sessions: Dict[str, _SessionState] = {}
        self._lock = threading.Lock()

    def _prune_expired(self) -> None:
        now = time.monotonic()
        with self._lock:
            expired = [
                sid
                for sid, st in self.sessions.items()
                if st.closed or (now - st.last_seen) > self.session_ttl
            ]
            for sid in expired:
                st = self.sessions.pop(sid, None)
                if st and not st.closed:
                    st.closed = True
                    st.queue.put(None)

    def _get_valid_session(self, sid: str) -> Optional[_SessionState]:
        self._prune_expired()
        with self._lock:
            st = self.sessions.get(sid)
            if not st or st.closed:
                return None
            st.last_seen = time.monotonic()
            return st

    def _json_error(
        self, status_code: int, message: str, rpc_code: int = INVALID_REQUEST
    ) -> Tuple[int, Dict[str, str], bytes]:
        body = json.dumps(make_error_response(None, rpc_code, message), ensure_ascii=False).encode(
            "utf-8"
        )
        return status_code, {"Content-Type": "application/json"}, body

    def _validate_post_request(
        self,
        headers: Dict[str, str],
        body_bytes: bytes,
        client_host: str,
    ) -> Tuple[Optional[Tuple[int, Dict[str, str], bytes]], Any, bool, str]:
        ok_origin, origin_msg = validate_origin_header(headers)
        if not ok_origin:
            return self._json_error(403, origin_msg), None, False, ""

        ok_auth, auth_code, auth_msg = authorize_http_request(headers, client_host=client_host)
        if not ok_auth:
            return self._json_error(auth_code, auth_msg), None, False, ""

        try:
            raw_text = body_bytes.decode("utf-8")
            payload = json.loads(raw_text)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return self._json_error(400, f"Parse error: {exc}", rpc_code=PARSE_ERROR), None, False, ""

        if not isinstance(payload, (dict, list)) or (isinstance(payload, list) and len(payload) == 0):
            return self._json_error(400, "Invalid JSON-RPC request payload"), None, False, ""

        is_init = (isinstance(payload, dict) and payload.get("method") == "initialize") or (
            isinstance(payload, list)
            and any(isinstance(i, dict) and i.get("method") == "initialize" for i in payload)
        )

        sid = _get_header_ci(headers, "mcp-session-id").strip()
        if sid and not is_init:
            session = self._get_valid_session(sid)
            if session is None:
                return self._json_error(404, "Session not found or expired"), None, False, ""

        return None, payload, is_init, sid

    def _finalize_post_response(
        self, resp: Any, is_init: bool, sid: str
    ) -> Tuple[int, Dict[str, str], bytes]:
        resp_headers: Dict[str, str] = {"Cache-Control": "no-cache"}
        if is_init and resp is not None and not (isinstance(resp, dict) and "error" in resp):
            new_sid = secrets.token_urlsafe(24)
            self._prune_expired()
            with self._lock:
                self.sessions[new_sid] = _SessionState(session_id=new_sid)
            resp_headers["Mcp-Session-Id"] = new_sid
        elif sid:
            resp_headers["Mcp-Session-Id"] = sid

        if resp is None:
            return 202, resp_headers, b""

        resp_headers["Content-Type"] = "application/json"
        return 200, resp_headers, json.dumps(resp, ensure_ascii=False).encode("utf-8")

    def handle_post_sync(
        self,
        headers: Dict[str, str],
        body_bytes: bytes,
        client_host: str = "127.0.0.1",
    ) -> Tuple[int, Dict[str, str], bytes]:
        err_res, payload, is_init, sid = self._validate_post_request(headers, body_bytes, client_host)
        if err_res is not None:
            return err_res
        resp = self.server.handle_json_payload_sync(
            payload, context={"transport_mode": "http", "session_id": sid or None}
        )
        return self._finalize_post_response(resp, is_init, sid)

    async def handle_post(
        self,
        headers: Dict[str, str],
        body_bytes: bytes,
        client_host: str = "127.0.0.1",
    ) -> Tuple[int, Dict[str, str], bytes]:
        err_res, payload, is_init, sid = self._validate_post_request(headers, body_bytes, client_host)
        if err_res is not None:
            return err_res
        resp = await self.server.handle_json_payload(
            payload, context={"transport_mode": "http", "session_id": sid or None}
        )
        return self._finalize_post_response(resp, is_init, sid)

    def handle_get_meta_sync(
        self,
        headers: Dict[str, str],
        client_host: str = "127.0.0.1",
    ) -> Tuple[int, Dict[str, str], Any]:
        ok_origin, origin_msg = validate_origin_header(headers)
        if not ok_origin:
            return self._json_error(403, origin_msg)

        ok_auth, auth_code, auth_msg = authorize_http_request(headers, client_host=client_host)
        if not ok_auth:
            return self._json_error(auth_code, auth_msg)

        accept = _get_header_ci(headers, "accept").lower()
        if accept and "text/event-stream" not in accept and "*/*" not in accept:
            return (
                405,
                {"Allow": "POST, DELETE", "Content-Type": "application/json"},
                json.dumps({"error": "GET /mcp requires Accept: text/event-stream"}).encode("utf-8"),
            )

        sid = _get_header_ci(headers, "mcp-session-id").strip()
        session: Optional[_SessionState] = None
        if sid:
            session = self._get_valid_session(sid)
            if session is None:
                return self._json_error(404, "Session not found or expired")

        resp_headers = {
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
        }
        if sid:
            resp_headers["Mcp-Session-Id"] = sid

        return 200, resp_headers, session

    async def handle_get(
        self,
        headers: Dict[str, str],
        client_host: str = "127.0.0.1",
        ping_interval: float = 15.0,
    ) -> Tuple[int, Dict[str, str], Any]:
        status_code, resp_headers, meta = self.handle_get_meta_sync(headers, client_host=client_host)
        if status_code != 200:
            return status_code, resp_headers, meta

        session: Optional[_SessionState] = meta

        async def _sse_stream() -> AsyncIterator[str]:
            yield ": stream-open\n\n"
            while True:
                if session is not None:
                    if session.closed:
                        break
                    try:
                        item = await asyncio.to_thread(session.queue.get, True, ping_interval)
                    except _queue.Empty:
                        yield ": ping\n\n"
                        continue
                    if item is None:
                        break
                    yield f"event: message\ndata: {json.dumps(item, ensure_ascii=False)}\n\n"
                else:
                    await asyncio.sleep(ping_interval)
                    yield ": ping\n\n"

        return 200, resp_headers, _sse_stream()

    def handle_delete_sync(
        self,
        headers: Dict[str, str],
        client_host: str = "127.0.0.1",
    ) -> Tuple[int, Dict[str, str], bytes]:
        ok_origin, origin_msg = validate_origin_header(headers)
        if not ok_origin:
            return self._json_error(403, origin_msg)

        ok_auth, auth_code, auth_msg = authorize_http_request(headers, client_host=client_host)
        if not ok_auth:
            return self._json_error(auth_code, auth_msg)

        sid = _get_header_ci(headers, "mcp-session-id").strip()
        if not sid:
            return self._json_error(400, "Missing Mcp-Session-Id header")

        session = self._get_valid_session(sid)
        if session is None:
            return self._json_error(404, "Session not found or expired")

        with self._lock:
            session.closed = True
            session.queue.put(None)
            self.sessions.pop(sid, None)
        body = json.dumps({"status": "terminated", "session_id": sid}).encode("utf-8")
        return 200, {"Content-Type": "application/json"}, body

    async def handle_delete(
        self,
        headers: Dict[str, str],
        client_host: str = "127.0.0.1",
    ) -> Tuple[int, Dict[str, str], bytes]:
        return self.handle_delete_sync(headers, client_host=client_host)


def create_mcp_router(server: Optional[MCPServer] = None):
    """Create a FastAPI APIRouter for /mcp Streamable HTTP (lazy-imports fastapi)."""
    from fastapi import APIRouter, Request, Response
    from fastapi.responses import StreamingResponse

    if server is None:
        from viralcutter_mcp.catalog import create_default_server

        server = create_default_server()

    handler = StreamableHTTPHandler(server=server)
    router = APIRouter()

    @router.post("/mcp")
    async def mcp_post(request: Request):
        body = await request.body()
        client_host = request.client.host if request.client else "127.0.0.1"
        headers = dict(request.headers.items())
        status_code, resp_headers, resp_body = await handler.handle_post(
            headers=headers, body_bytes=body, client_host=client_host
        )
        return Response(content=resp_body, status_code=status_code, headers=resp_headers)

    @router.get("/mcp")
    async def mcp_get(request: Request):
        client_host = request.client.host if request.client else "127.0.0.1"
        headers = dict(request.headers.items())
        status_code, resp_headers, payload = await handler.handle_get(
            headers=headers, client_host=client_host
        )
        if status_code != 200:
            return Response(content=payload, status_code=status_code, headers=resp_headers)
        return StreamingResponse(
            payload,
            status_code=200,
            headers=resp_headers,
            media_type="text/event-stream",
        )

    @router.delete("/mcp")
    async def mcp_delete(request: Request):
        client_host = request.client.host if request.client else "127.0.0.1"
        headers = dict(request.headers.items())
        status_code, resp_headers, resp_body = await handler.handle_delete(
            headers=headers, client_host=client_host
        )
        return Response(content=resp_body, status_code=status_code, headers=resp_headers)

    return router
