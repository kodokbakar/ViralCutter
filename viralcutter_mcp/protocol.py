"""JSON-RPC 2.0 and MCP 2025-03-26 protocol dispatcher (pure stdlib, sync + async)."""

import asyncio
import inspect
import json
from typing import Any, Dict, List, Optional

from viralcutter_mcp import PROTOCOL_VERSION, SUPPORTED_PROTOCOL_VERSIONS, __version__
from viralcutter_mcp.registry import Registry, validate_schema
from viralcutter_mcp.security import redact_sensitive_text

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

VALID_LOG_LEVELS = {
    "debug",
    "info",
    "notice",
    "warning",
    "error",
    "critical",
    "alert",
    "emergency",
}


def make_success_response(req_id: Any, result: Any) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def make_error_response(
    req_id: Any, code: int, message: str, data: Optional[Any] = None
) -> Dict[str, Any]:
    err: Dict[str, Any] = {"code": code, "message": redact_sensitive_text(message)}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def format_tool_result(data: Any, is_error: bool = False) -> Dict[str, Any]:
    """Format a tool execution outcome into MCP CallToolResult."""
    if isinstance(data, dict):
        structured = data
        text = json.dumps(data, ensure_ascii=False, indent=2)
    elif isinstance(data, list):
        structured = {"items": data}
        text = json.dumps(data, ensure_ascii=False, indent=2)
    else:
        structured = {"result": data}
        text = str(data)
    text = redact_sensitive_text(text)
    return {
        "content": [{"type": "text", "text": text}],
        "structuredContent": structured,
        "isError": bool(is_error),
    }


def _invoke_callable_sync(fn: Any, **kwargs: Any) -> Any:
    if inspect.iscoroutinefunction(fn):
        coro = fn(**kwargs)
        try:
            return asyncio.run(coro)
        except RuntimeError:
            # Fallback if called inside an already-running loop
            loop = asyncio.new_event_loop()
            try:
                return loop.run_until_complete(coro)
            finally:
                loop.close()
    return fn(**kwargs)


async def _invoke_callable_async(fn: Any, **kwargs: Any) -> Any:
    if inspect.iscoroutinefunction(fn):
        return await fn(**kwargs)
    return await asyncio.to_thread(fn, **kwargs)


class _JSONRPCError(Exception):
    def __init__(self, code: int, message: str, data: Optional[Any] = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


class MCPProtocolHandler:
    """Stateless JSON-RPC 2.0 + MCP request dispatcher backed by a Registry."""

    def __init__(self, registry: Registry, server_name: str = "viralcutter-mcp") -> None:
        self.registry = registry
        self.server_name = server_name
        self.log_level = "info"

    def handle_message_sync(
        self, payload: Any, context: Optional[Dict[str, Any]] = None
    ) -> Optional[Any]:
        ctx = context or {}
        if isinstance(payload, list):
            if len(payload) == 0:
                return make_error_response(None, INVALID_REQUEST, "Empty batch array is invalid")
            results: List[Dict[str, Any]] = []
            for item in payload:
                resp = self._handle_single_sync(item, ctx)
                if resp is not None:
                    results.append(resp)
            return results if results else None
        return self._handle_single_sync(payload, ctx)

    async def handle_message(
        self, payload: Any, context: Optional[Dict[str, Any]] = None
    ) -> Optional[Any]:
        ctx = context or {}
        if isinstance(payload, list):
            if len(payload) == 0:
                return make_error_response(None, INVALID_REQUEST, "Empty batch array is invalid")
            results: List[Dict[str, Any]] = []
            for item in payload:
                resp = await self._handle_single_async(item, ctx)
                if resp is not None:
                    results.append(resp)
            return results if results else None
        return await self._handle_single_async(payload, ctx)

    def _validate_request_envelope(
        self, req: Any
    ) -> tuple[bool, Any, Optional[Dict[str, Any]], str, Dict[str, Any]]:
        if not isinstance(req, dict):
            return False, None, make_error_response(None, INVALID_REQUEST, "Request must be a JSON object"), "", {}

        req_id = req.get("id")
        is_notification = "id" not in req

        if req.get("jsonrpc") != "2.0":
            err = None if is_notification else make_error_response(req_id, INVALID_REQUEST, "Invalid jsonrpc version; expected '2.0'")
            return False, req_id, err, "", {}

        method = req.get("method")
        if not isinstance(method, str) or not method:
            err = None if is_notification else make_error_response(req_id, INVALID_REQUEST, "Missing or invalid 'method'")
            return False, req_id, err, "", {}

        params = req.get("params")
        if params is None:
            params = {}
        elif not isinstance(params, dict):
            err = None if is_notification else make_error_response(req_id, INVALID_PARAMS, "'params' must be an object")
            return False, req_id, err, "", {}

        if method.startswith("notifications/"):
            return False, req_id, None, "", {}

        return True, req_id, None, method, params

    def _handle_single_sync(
        self, req: Any, ctx: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        ok, req_id, err_resp, method, params = self._validate_request_envelope(req)
        if not ok:
            return err_resp
        is_notification = "id" not in req
        try:
            result = self._dispatch_method_sync(method, params, ctx)
        except _JSONRPCError as exc:
            return None if is_notification else make_error_response(req_id, exc.code, exc.message, exc.data)
        except Exception as exc:
            return None if is_notification else make_error_response(req_id, INTERNAL_ERROR, f"Internal error: {exc}")
        return None if is_notification else make_success_response(req_id, result)

    async def _handle_single_async(
        self, req: Any, ctx: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        ok, req_id, err_resp, method, params = self._validate_request_envelope(req)
        if not ok:
            return err_resp
        is_notification = "id" not in req
        try:
            result = await self._dispatch_method_async(method, params, ctx)
        except _JSONRPCError as exc:
            return None if is_notification else make_error_response(req_id, exc.code, exc.message, exc.data)
        except Exception as exc:
            return None if is_notification else make_error_response(req_id, INTERNAL_ERROR, f"Internal error: {exc}")
        return None if is_notification else make_success_response(req_id, result)

    def _handle_meta_method(self, method: str, params: Dict[str, Any]) -> tuple[bool, Any]:
        if method == "initialize":
            client_proto = str(params.get("protocolVersion") or PROTOCOL_VERSION)
            negotiated = (
                client_proto if client_proto in SUPPORTED_PROTOCOL_VERSIONS else PROTOCOL_VERSION
            )
            return True, {
                "protocolVersion": negotiated,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "resources": {"subscribe": False, "listChanged": False},
                    "prompts": {"listChanged": False},
                    "logging": {},
                },
                "serverInfo": {
                    "name": self.server_name,
                    "version": __version__,
                },
                "instructions": (
                    "ViralCutter MCP Server: use prepare_video -> read_transcript -> "
                    "get_analysis_guide -> save_viral_segments -> render_clips "
                    "for zero-external-API-key viral clip creation."
                ),
            }
        if method == "ping":
            return True, {}
        if method == "logging/setLevel":
            level = str(params.get("level") or "").lower().strip()
            if level not in VALID_LOG_LEVELS:
                raise _JSONRPCError(
                    INVALID_PARAMS,
                    f"Invalid log level '{level}'. Must be one of {sorted(VALID_LOG_LEVELS)}",
                )
            self.log_level = level
            return True, {}
        if method == "tools/list":
            return True, {"tools": self.registry.list_tools()}
        if method == "resources/list":
            return True, {"resources": self.registry.list_resources()}
        if method == "resources/templates/list":
            return True, {"resourceTemplates": self.registry.list_resource_templates()}
        if method == "prompts/list":
            return True, {"prompts": self.registry.list_prompts()}
        return False, None

    def _prepare_tool_call(
        self, params: Dict[str, Any], ctx: Dict[str, Any]
    ) -> tuple[Any, Dict[str, Any]]:
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise _JSONRPCError(INVALID_PARAMS, "Missing tool 'name'")
        tool = self.registry.tools.get(name)
        if not tool:
            raise _JSONRPCError(INVALID_PARAMS, f"Unknown tool: '{name}'")

        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        ok, err_msg = validate_schema(tool.input_schema, arguments)
        if not ok:
            raise _JSONRPCError(INVALID_PARAMS, err_msg)

        call_kwargs = dict(arguments)
        sig = inspect.signature(tool.handler)
        if "transport_mode" in sig.parameters and "transport_mode" not in call_kwargs:
            call_kwargs["transport_mode"] = ctx.get("transport_mode", "stdio")
        return tool.handler, call_kwargs

    def _prepare_resource_read(
        self, params: Dict[str, Any]
    ) -> tuple[str, str, Any, Dict[str, Any], bool]:
        uri = params.get("uri")
        if not isinstance(uri, str) or not uri:
            raise _JSONRPCError(INVALID_PARAMS, "Missing resource 'uri'")
        res = self.registry.resources.get(uri)
        if res is not None:
            return uri, res.mime_type, res.handler, {}, False
        matched = self.registry.match_resource_template(uri)
        if matched is not None:
            tmpl, tmpl_params = matched
            return uri, tmpl.mime_type, tmpl.handler, tmpl_params, True
        raise _JSONRPCError(INVALID_PARAMS, f"Resource not found: '{uri}'")

    def _prepare_prompt_get(self, params: Dict[str, Any]) -> tuple[str, Any, Dict[str, Any]]:
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise _JSONRPCError(INVALID_PARAMS, "Missing prompt 'name'")
        prompt = self.registry.prompts.get(name)
        if not prompt:
            raise _JSONRPCError(INVALID_PARAMS, f"Unknown prompt: '{name}'")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            raise _JSONRPCError(INVALID_PARAMS, "Prompt 'arguments' must be an object")
        for arg_spec in prompt.arguments:
            if arg_spec.get("required") and not arguments.get(arg_spec["name"]):
                raise _JSONRPCError(
                    INVALID_PARAMS,
                    f"Missing required prompt argument: '{arg_spec['name']}'",
                )
        return name, prompt.handler, arguments

    def _dispatch_method_sync(
        self, method: str, params: Dict[str, Any], ctx: Dict[str, Any]
    ) -> Any:
        handled, meta_res = self._handle_meta_method(method, params)
        if handled:
            return meta_res

        if method == "tools/call":
            handler, call_kwargs = self._prepare_tool_call(params, ctx)
            try:
                output = _invoke_callable_sync(handler, **call_kwargs)
                return format_tool_result(output, is_error=False)
            except Exception as exc:
                return format_tool_result(
                    {"error": redact_sensitive_text(str(exc)), "type": type(exc).__name__},
                    is_error=True,
                )

        if method == "resources/read":
            uri, mime_type, handler, kwargs, is_tmpl = self._prepare_resource_read(params)
            try:
                content = _invoke_callable_sync(handler, **kwargs)
            except FileNotFoundError as exc:
                if is_tmpl:
                    raise _JSONRPCError(INVALID_PARAMS, str(exc))
                raise _JSONRPCError(INTERNAL_ERROR, f"Failed to read resource '{uri}': {exc}")
            except Exception as exc:
                raise _JSONRPCError(INTERNAL_ERROR, f"Failed to read resource '{uri}': {exc}")
            text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, indent=2)
            return {"contents": [{"uri": uri, "mimeType": mime_type, "text": redact_sensitive_text(text)}]}

        if method == "prompts/get":
            name, handler, arguments = self._prepare_prompt_get(params)
            try:
                return _invoke_callable_sync(handler, **arguments)
            except Exception as exc:
                raise _JSONRPCError(INTERNAL_ERROR, f"Failed to render prompt '{name}': {exc}")

        raise _JSONRPCError(METHOD_NOT_FOUND, f"Method not found: '{method}'")

    async def _dispatch_method_async(
        self, method: str, params: Dict[str, Any], ctx: Dict[str, Any]
    ) -> Any:
        handled, meta_res = self._handle_meta_method(method, params)
        if handled:
            return meta_res

        if method == "tools/call":
            handler, call_kwargs = self._prepare_tool_call(params, ctx)
            try:
                output = await _invoke_callable_async(handler, **call_kwargs)
                return format_tool_result(output, is_error=False)
            except Exception as exc:
                return format_tool_result(
                    {"error": redact_sensitive_text(str(exc)), "type": type(exc).__name__},
                    is_error=True,
                )

        if method == "resources/read":
            uri, mime_type, handler, kwargs, is_tmpl = self._prepare_resource_read(params)
            try:
                content = await _invoke_callable_async(handler, **kwargs)
            except FileNotFoundError as exc:
                if is_tmpl:
                    raise _JSONRPCError(INVALID_PARAMS, str(exc))
                raise _JSONRPCError(INTERNAL_ERROR, f"Failed to read resource '{uri}': {exc}")
            except Exception as exc:
                raise _JSONRPCError(INTERNAL_ERROR, f"Failed to read resource '{uri}': {exc}")
            text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, indent=2)
            return {"contents": [{"uri": uri, "mimeType": mime_type, "text": redact_sensitive_text(text)}]}

        if method == "prompts/get":
            name, handler, arguments = self._prepare_prompt_get(params)
            try:
                return await _invoke_callable_async(handler, **arguments)
            except Exception as exc:
                raise _JSONRPCError(INTERNAL_ERROR, f"Failed to render prompt '{name}': {exc}")

        raise _JSONRPCError(METHOD_NOT_FOUND, f"Method not found: '{method}'")
