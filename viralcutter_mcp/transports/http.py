"""Streamable HTTP (/mcp) transport handler and lazy FastAPI router."""

import asyncio
import json
import queue as _queue
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable, Dict, List, Optional, Tuple

from viralcutter_mcp import SUPPORTED_PROTOCOL_VERSIONS
from viralcutter_mcp.protocol import (
    INVALID_REQUEST,
    MAX_BATCH_SIZE,
    PARSE_ERROR,
    make_error_response,
    parse_json_strict,
)
from viralcutter_mcp.security import (
    _get_header_ci,
    authorize_http_request,
    validate_origin_header,
)
from viralcutter_mcp.server import MCPServer

DEFAULT_MAX_BODY_BYTES = 16 * 1024 * 1024
DEFAULT_MAX_SESSIONS = 128


@dataclass
class _SessionState:
    session_id: str
    created_at: float = field(default_factory=time.monotonic)
    last_seen: float = field(default_factory=time.monotonic)
    queue: _queue.Queue = field(default_factory=_queue.Queue)
    closed: bool = False
    _waiters: List[Tuple[asyncio.AbstractEventLoop, asyncio.Event]] = field(
        default_factory=list, repr=False
    )
    _waiter_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def register_waiter(self, loop: asyncio.AbstractEventLoop, event: asyncio.Event) -> None:
        with self._waiter_lock:
            self._waiters.append((loop, event))

    def unregister_waiter(self, loop: asyncio.AbstractEventLoop, event: asyncio.Event) -> None:
        with self._waiter_lock:
            self._waiters = [w for w in self._waiters if w != (loop, event)]

    def notify_waiters(self) -> None:
        with self._waiter_lock:
            waiters = list(self._waiters)
        for loop, event in waiters:
            try:
                if not loop.is_closed():
                    loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                pass

    def push_event(self, item: Any) -> None:
        self.queue.put(item)
        self.notify_waiters()

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.queue.put(None)
        self.notify_waiters()


class StreamableHTTPHandler:
    """Pure-Python Streamable HTTP (MCP 2025-03-26) protocol handler (sync + async)."""

    def __init__(
        self,
        server: MCPServer,
        session_ttl: float = 3600.0,
        max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
        max_sessions: int = DEFAULT_MAX_SESSIONS,
        max_batch_size: int = MAX_BATCH_SIZE,
    ) -> None:
        self.server = server
        self.session_ttl = float(session_ttl)
        self.max_body_bytes = int(max_body_bytes)
        self.max_sessions = int(max_sessions)
        self.max_batch_size = int(max_batch_size)
        self.sessions: Dict[str, _SessionState] = {}
        self._lock = threading.Lock()

    def _prune_expired(self) -> None:
        now = time.monotonic()
        expired_states: List[_SessionState] = []
        with self._lock:
            expired = [
                sid
                for sid, st in self.sessions.items()
                if st.closed or (now - st.last_seen) > self.session_ttl
            ]
            for sid in expired:
                st = self.sessions.pop(sid, None)
                if st is not None:
                    expired_states.append(st)
        for st in expired_states:
            st.close()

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
        body = json.dumps(
            make_error_response(None, rpc_code, message),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
        return status_code, {"Content-Type": "application/json"}, body

    def payload_too_large_response(self) -> Tuple[int, Dict[str, str], bytes]:
        return self._json_error(
            413,
            f"Payload too large: exceeds {self.max_body_bytes} bytes limit",
        )

    def validate_post_headers(
        self,
        headers: Dict[str, str],
        client_host: str,
    ) -> Optional[Tuple[int, Dict[str, str], bytes]]:
        ok_origin, origin_msg = validate_origin_header(headers)
        if not ok_origin:
            return self._json_error(403, origin_msg)

        ok_auth, auth_code, auth_msg = authorize_http_request(headers, client_host=client_host)
        if not ok_auth:
            return self._json_error(auth_code, auth_msg)

        proto_ver = _get_header_ci(headers, "mcp-protocol-version").strip()
        if proto_ver and proto_ver not in SUPPORTED_PROTOCOL_VERSIONS:
            return self._json_error(400, f"Unsupported MCP-Protocol-Version: '{proto_ver}'")

        content_type = _get_header_ci(headers, "content-type").strip()
        if content_type:
            media_type = content_type.split(";", 1)[0].strip().lower()
            if media_type != "application/json":
                return self._json_error(
                    415,
                    f"Unsupported Content-Type '{media_type}'; expected 'application/json'",
                )

        accept = _get_header_ci(headers, "accept").lower()
        if accept and (
            "application/json" not in accept
            and "text/event-stream" not in accept
            and "*/*" not in accept
            and "application/*" not in accept
        ):
            return self._json_error(
                406,
                "Not Acceptable: POST /mcp requires application/json or text/event-stream",
            )

        content_length = _get_header_ci(headers, "content-length").strip()
        if content_length:
            try:
                cl_val = int(content_length)
            except ValueError:
                return self._json_error(400, "Invalid Content-Length header")
            if cl_val < 0:
                return self._json_error(400, "Invalid Content-Length header")
            if cl_val > self.max_body_bytes:
                return self.payload_too_large_response()

        return None

    def _validate_post_request(
        self,
        headers: Dict[str, str],
        body_bytes: bytes,
        client_host: str,
    ) -> Tuple[Optional[Tuple[int, Dict[str, str], bytes]], Any, bool, str]:
        hdr_err = self.validate_post_headers(headers, client_host=client_host)
        if hdr_err is not None:
            return hdr_err, None, False, ""

        if len(body_bytes) > self.max_body_bytes:
            return self.payload_too_large_response(), None, False, ""

        try:
            raw_text = body_bytes.decode("utf-8")
            payload = parse_json_strict(raw_text)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            return self._json_error(400, f"Parse error: {exc}", rpc_code=PARSE_ERROR), None, False, ""

        if not isinstance(payload, (dict, list)) or (isinstance(payload, list) and len(payload) == 0):
            return self._json_error(400, "Invalid JSON-RPC request payload"), None, False, ""

        if isinstance(payload, list) and len(payload) > self.max_batch_size:
            return (
                self._json_error(
                    400, f"Batch size exceeds maximum of {self.max_batch_size}"
                ),
                None,
                False,
                "",
            )

        is_init = (isinstance(payload, dict) and payload.get("method") == "initialize") or (
            isinstance(payload, list)
            and any(isinstance(i, dict) and i.get("method") == "initialize" for i in payload)
        )

        sid = _get_header_ci(headers, "mcp-session-id").strip()
        if not is_init:
            if not sid:
                return self._json_error(400, "Missing Mcp-Session-Id header"), None, False, ""
            session = self._get_valid_session(sid)
            if session is None:
                return self._json_error(404, "Session not found or expired"), None, False, ""
        elif sid:
            session = self._get_valid_session(sid)
            if session is None:
                return self._json_error(404, "Session not found or expired"), None, False, ""
        else:
            self._prune_expired()
            with self._lock:
                if len(self.sessions) >= self.max_sessions:
                    return self._json_error(503, "Too many active MCP sessions"), None, False, ""

        return None, payload, is_init, sid

    def _finalize_post_response(
        self, resp: Any, is_init: bool, sid: str
    ) -> Tuple[int, Dict[str, str], bytes]:
        resp_headers: Dict[str, str] = {"Cache-Control": "no-cache"}
        init_succeeded = False
        if is_init and resp is not None:
            if isinstance(resp, dict):
                init_succeeded = "result" in resp and "error" not in resp
            elif isinstance(resp, list):
                init_succeeded = bool(resp) and all(
                    isinstance(r, dict) and "result" in r and "error" not in r for r in resp
                )

        if init_succeeded and not sid:
            self._prune_expired()
            with self._lock:
                if len(self.sessions) >= self.max_sessions:
                    return self._json_error(503, "Too many active MCP sessions")
                new_sid = secrets.token_urlsafe(24)
                self.sessions[new_sid] = _SessionState(session_id=new_sid)
            resp_headers["Mcp-Session-Id"] = new_sid
        elif sid:
            resp_headers["Mcp-Session-Id"] = sid

        if resp is None:
            return 202, resp_headers, b""

        resp_headers["Content-Type"] = "application/json"
        return 200, resp_headers, json.dumps(
            resp, ensure_ascii=False, allow_nan=False
        ).encode("utf-8")

    def handle_post_sync(
        self,
        headers: Dict[str, str],
        body_bytes: bytes,
        client_host: str = "",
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
        client_host: str = "",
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
        client_host: str = "",
    ) -> Tuple[int, Dict[str, str], Any]:
        ok_origin, origin_msg = validate_origin_header(headers)
        if not ok_origin:
            return self._json_error(403, origin_msg)

        ok_auth, auth_code, auth_msg = authorize_http_request(headers, client_host=client_host)
        if not ok_auth:
            return self._json_error(auth_code, auth_msg)

        proto_ver = _get_header_ci(headers, "mcp-protocol-version").strip()
        if proto_ver and proto_ver not in SUPPORTED_PROTOCOL_VERSIONS:
            return self._json_error(400, f"Unsupported MCP-Protocol-Version: '{proto_ver}'")

        accept = _get_header_ci(headers, "accept").lower()
        if accept and "text/event-stream" not in accept and "*/*" not in accept:
            return self._json_error(
                406,
                "Not Acceptable: GET /mcp requires Accept: text/event-stream",
            )

        sid = _get_header_ci(headers, "mcp-session-id").strip()
        if not sid:
            return self._json_error(400, "Missing Mcp-Session-Id header")
        session = self._get_valid_session(sid)
        if session is None:
            return self._json_error(404, "Session not found or expired")

        resp_headers = {
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "Mcp-Session-Id": sid,
        }

        return 200, resp_headers, session

    async def handle_get(
        self,
        headers: Dict[str, str],
        client_host: str = "",
        ping_interval: float = 15.0,
        is_disconnected: Optional[Callable[[], Any]] = None,
    ) -> Tuple[int, Dict[str, str], Any]:
        status_code, resp_headers, meta = self.handle_get_meta_sync(headers, client_host=client_host)
        if status_code != 200:
            return status_code, resp_headers, meta

        session: _SessionState = meta

        async def _sse_stream() -> AsyncIterator[str]:
            loop = asyncio.get_running_loop()
            wake_event = asyncio.Event()
            session.register_waiter(loop, wake_event)
            try:
                yield ": stream-open\n\n"
                while True:
                    if is_disconnected is not None and await is_disconnected():
                        break
                    drained = False
                    while True:
                        try:
                            item = session.queue.get_nowait()
                        except _queue.Empty:
                            break
                        drained = True
                        if item is None:
                            return
                        yield f"event: message\ndata: {json.dumps(item, ensure_ascii=False, allow_nan=False)}\n\n"
                    if session.closed:
                        break
                    wake_event.clear()
                    if not session.queue.empty():
                        continue
                    if drained:
                        continue
                    try:
                        await asyncio.wait_for(wake_event.wait(), timeout=ping_interval)
                    except asyncio.TimeoutError:
                        if is_disconnected is not None and await is_disconnected():
                            break
                        yield ": ping\n\n"
            except asyncio.CancelledError:
                return
            finally:
                session.unregister_waiter(loop, wake_event)

        return 200, resp_headers, _sse_stream()

    def handle_delete_sync(
        self,
        headers: Dict[str, str],
        client_host: str = "",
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
            self.sessions.pop(sid, None)
        session.close()
        body = json.dumps({"status": "terminated", "session_id": sid}).encode("utf-8")
        return 200, {"Content-Type": "application/json"}, body

    async def handle_delete(
        self,
        headers: Dict[str, str],
        client_host: str = "",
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
        client_host = request.client.host if request.client else ""
        headers = dict(request.headers.items())

        hdr_err = handler.validate_post_headers(headers, client_host=client_host)
        if hdr_err is not None:
            status_code, resp_headers, resp_body = hdr_err
            return Response(content=resp_body, status_code=status_code, headers=resp_headers)

        chunks: List[bytes] = []
        total_bytes = 0
        async for chunk in request.stream():
            if not chunk:
                continue
            total_bytes += len(chunk)
            if total_bytes > handler.max_body_bytes:
                status_code, resp_headers, resp_body = handler.payload_too_large_response()
                return Response(content=resp_body, status_code=status_code, headers=resp_headers)
            chunks.append(chunk)
        body = b"".join(chunks)

        status_code, resp_headers, resp_body = await handler.handle_post(
            headers=headers, body_bytes=body, client_host=client_host
        )
        return Response(content=resp_body, status_code=status_code, headers=resp_headers)

    @router.get("/mcp")
    async def mcp_get(request: Request):
        client_host = request.client.host if request.client else ""
        headers = dict(request.headers.items())
        status_code, resp_headers, payload = await handler.handle_get(
            headers=headers,
            client_host=client_host,
            is_disconnected=request.is_disconnected,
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
        client_host = request.client.host if request.client else ""
        headers = dict(request.headers.items())
        status_code, resp_headers, resp_body = await handler.handle_delete(
            headers=headers, client_host=client_host
        )
        return Response(content=resp_body, status_code=status_code, headers=resp_headers)

    return router
