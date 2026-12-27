"""Stateless Streamable HTTP JSON-RPC 2.0 endpoint (`/mcp` and `/mcp/`)."""

from __future__ import annotations

import json
from typing import Any

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt

from dashboard.facade import MAX_BODY_BYTES
from dashboard.mcp.auth import McpAuthContext, McpAuthError, authenticate_mcp_request
from dashboard.mcp.resources import (
    list_resource_templates_payload,
    list_resources_payload,
    read_resource_payload,
)
from dashboard.mcp.schemas import InvalidParamsError
from dashboard.mcp.tools import McpDomainError, call_tool, list_tools_payload

SERVER_NAME = "tlmc-dashboard-mcp"
SERVER_VERSION = "1.0.0"
DEFAULT_PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_PROTOCOL_VERSIONS = frozenset({"2025-06-18", "2025-03-26", "2024-11-05"})


def _rpc_result(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _rpc_error(req_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def _valid_id(val: Any) -> bool:
    return val is None or (isinstance(val, (str, int)) and not isinstance(val, bool))


def _dispatch_method(method: str, params: dict[str, Any], auth: McpAuthContext) -> dict[str, Any]:
    if method == "initialize":
        requested = params.get("protocolVersion")
        negotiated = (
            requested
            if isinstance(requested, str) and requested in SUPPORTED_PROTOCOL_VERSIONS
            else DEFAULT_PROTOCOL_VERSION
        )
        return {
            "protocolVersion": negotiated,
            "capabilities": {
                "tools": {"listChanged": False},
                "resources": {"subscribe": False, "listChanged": False},
            },
            "serverInfo": {
                "name": SERVER_NAME,
                "version": SERVER_VERSION,
            },
            "instructions": (
                "TLMC AutoSolver Operator MCP Server. Provides 76 1:1 tools and tlmc://* resources "
                "for pipeline monitoring, proof artifact inspection, 4-layer AI routing, and task governance."
            ),
        }

    if method == "ping":
        return {}

    if method == "tools/list":
        return {"tools": list_tools_payload()}

    if method == "tools/call":
        tool_name = params.get("name")
        if not isinstance(tool_name, str) or not tool_name:
            raise InvalidParamsError("params.name must be a non-empty string")
        arguments = params.get("arguments", {})
        return call_tool(tool_name, arguments, auth=auth)

    if method == "resources/list":
        return {"resources": list_resources_payload()}

    if method == "resources/templates/list":
        return {"resourceTemplates": list_resource_templates_payload()}

    if method == "resources/read":
        uri = params.get("uri")
        if not isinstance(uri, str) or not uri:
            raise InvalidParamsError("params.uri must be a non-empty string")
        return read_resource_payload(uri, auth=auth)

    raise KeyError(method)


def _handle_single_message(msg: Any, auth: McpAuthContext) -> dict[str, Any] | None:
    if not isinstance(msg, dict):
        return _rpc_error(None, -32600, "Invalid Request: message must be a JSON object")

    is_notification = "id" not in msg
    req_id = msg.get("id")
    if not is_notification and not _valid_id(req_id):
        return _rpc_error(None, -32600, "Invalid Request: invalid id type")

    if msg.get("jsonrpc") != "2.0":
        return None if is_notification else _rpc_error(req_id, -32600, "Invalid Request: jsonrpc must be '2.0'")

    method = msg.get("method")
    if not isinstance(method, str) or not method:
        return None if is_notification else _rpc_error(req_id, -32600, "Invalid Request: method must be a string")

    raw_params = msg.get("params")
    if raw_params is None:
        params: dict[str, Any] = {}
    elif isinstance(raw_params, dict):
        params = raw_params
    else:
        return None if is_notification else _rpc_error(req_id, -32602, "Invalid params: params must be an object")

    if is_notification or method.startswith("notifications/"):
        return None

    try:
        result = _dispatch_method(method, params, auth)
        return _rpc_result(req_id, result)
    except KeyError:
        return _rpc_error(req_id, -32601, f"Method not found: {method}")
    except InvalidParamsError as exc:
        return _rpc_error(req_id, -32602, f"Invalid params: {exc.detail}")
    except McpDomainError as exc:
        return _rpc_error(
            req_id,
            -32000,
            exc.detail,
            data={"status": exc.status, "code": exc.code},
        )


def _json_response(payload: Any, *, status: int = 200, headers: dict[str, str] | None = None) -> JsonResponse:
    resp = JsonResponse(payload, status=status, safe=isinstance(payload, dict))
    resp["Cache-Control"] = "no-store"
    for k, v in (headers or {}).items():
        resp[k] = v
    return resp


@csrf_exempt
def mcp_endpoint(request: HttpRequest) -> HttpResponse:
    """Handle stateless MCP Streamable HTTP requests at `/mcp` and `/mcp/`."""
    if request.method == "OPTIONS":
        resp = HttpResponse(status=204)
        resp["Allow"] = "POST, OPTIONS"
        return resp

    try:
        auth = authenticate_mcp_request(request)
    except McpAuthError as exc:
        body: dict[str, Any] = {"error": exc.code}
        if exc.code != "unauthorized":
            body["detail"] = exc.detail
        return _json_response(body, status=exc.status, headers=exc.headers)

    if request.method != "POST":
        return _json_response(
            {"error": "method_not_allowed", "detail": "stateless MCP endpoint supports POST only"},
            status=405,
            headers={"Allow": "POST, OPTIONS"},
        )

    raw = request.body or b""
    if len(raw) > MAX_BODY_BYTES:
        return _json_response(
            {"error": "payload_too_large", "detail": "body exceeds 1 MiB"},
            status=413,
        )

    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _json_response(_rpc_error(None, -32700, "Parse error: invalid JSON"))

    if isinstance(parsed, list):
        if not parsed:
            return _json_response(_rpc_error(None, -32600, "Invalid Request: empty batch"))
        replies = [rep for item in parsed if (rep := _handle_single_message(item, auth)) is not None]
        if not replies:
            empty = HttpResponse(status=202)
            empty["Cache-Control"] = "no-store"
            return empty
        return _json_response(replies)

    if isinstance(parsed, dict):
        reply = _handle_single_message(parsed, auth)
        if reply is None:
            empty = HttpResponse(status=202)
            empty["Cache-Control"] = "no-store"
            return empty
        return _json_response(reply)

    return _json_response(_rpc_error(None, -32600, "Invalid Request: payload must be an object or array"))
