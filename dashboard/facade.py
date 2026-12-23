"""Allow-listed /api/v1/* facade translating HTTP requests into signed Redis control RPC calls."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

import redis
from django.conf import settings
from django.http import HttpRequest, JsonResponse
from django.views.decorators.csrf import csrf_exempt

from dashboard.control_client import ControlCallError, ControlClient
from dashboard.models import AuditLog

MAX_BODY_BYTES = 1024 * 1024
READ_TIMEOUT_S = 10.0
WRITE_TIMEOUT_S = 30.0


@dataclass(frozen=True)
class _Route:
    method: str
    pattern: re.Pattern[str]
    action: str
    kind: str  # "read" | "write"
    param_map: dict[str, str]  # regex group name -> action body key


ROUTES: tuple[_Route, ...] = (
    _Route("GET", re.compile(r"^status$"), "status", "read", {}),
    _Route("GET", re.compile(r"^quota$"), "quota", "read", {}),
    _Route("GET", re.compile(r"^events$"), "events.list", "read", {}),
    _Route("GET", re.compile(r"^problems$"), "problems.list", "read", {}),
    _Route("GET", re.compile(r"^problems/(?P<id>\d{11})$"), "problems.get", "read", {"id": "id"}),
    _Route("GET", re.compile(r"^tasks$"), "tasks.list", "read", {}),
    _Route("GET", re.compile(r"^tasks/(?P<id>[0-9a-fA-F-]{36})$"), "tasks.get", "read", {"id": "id"}),
    _Route("GET", re.compile(r"^prs$"), "prs.list", "read", {}),
    _Route("GET", re.compile(r"^prs/(?P<id>\d+)$"), "prs.get", "read", {"id": "id"}),
    _Route("GET", re.compile(r"^config$"), "config.get", "read", {}),
    _Route("GET", re.compile(r"^config/schema$"), "config.schema", "read", {}),
    _Route("GET", re.compile(r"^config/revisions$"), "config.revisions", "read", {}),
    _Route("GET", re.compile(r"^rework/settings$"), "rework.settings", "read", {}),
    _Route("PUT", re.compile(r"^config$"), "config.patch", "write", {}),
    _Route("POST", re.compile(r"^pause$"), "pause.set", "write", {}),
    _Route("POST", re.compile(r"^problems/(?P<id>\d{11})/reset$"), "problems.reset", "write", {"id": "id"}),
    _Route("POST", re.compile(r"^problems/(?P<id>\d{11})/rework/unlock$"), "rework.unlock", "write", {"id": "problem_id"}),
    _Route("PUT", re.compile(r"^problems/(?P<id>\d{11})/rework/limit$"), "rework.set_limit", "write", {"id": "problem_id"}),
    _Route("POST", re.compile(r"^submissions/(?P<id>[0-9a-fA-F-]{36})/approve$"), "submissions.approve", "write", {"id": "task_id"}),
)

_INT_QUERY_KEYS = frozenset({"limit", "offset", "after_id"})
_FLOAT_QUERY_KEYS = frozenset({"min_triage", "max_triage"})

_cached_client: tuple[str, bytes, ControlClient] | None = None


def get_control_client() -> ControlClient | None:
    global _cached_client
    redis_url = getattr(settings, "TLMC_REDIS_URL", "")
    key: bytes = getattr(settings, "CONTROL_HMAC_KEY", b"")
    if not redis_url or not key:
        return None
    if _cached_client is not None and _cached_client[0] == redis_url and _cached_client[1] == key:
        return _cached_client[2]
    r = redis.Redis.from_url(
        redis_url,
        socket_connect_timeout=5.0,
        socket_timeout=WRITE_TIMEOUT_S + 5.0,
    )
    client = ControlClient(r, key)
    _cached_client = (redis_url, key, client)
    return client


def _coerce_query(query_dict) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in query_dict.items():
        if v == "":
            continue
        if k in _INT_QUERY_KEYS:
            out[k] = int(v)
        elif k in _FLOAT_QUERY_KEYS:
            out[k] = float(v)
        else:
            out[k] = v
    return out


def _audit_detail(action: str, body: dict[str, Any]) -> dict[str, Any]:
    if action == "config.patch":
        patch = body.get("patch") if isinstance(body.get("patch"), dict) else {}
        return {
            "action": action,
            "keys": sorted(patch.keys()),
            "confirm": bool(body.get("confirm", False)),
            "reason": str(body.get("reason", ""))[:300],
        }
    return {"action": action, "body": body}


@csrf_exempt
def handle(request: HttpRequest, path: str) -> JsonResponse:
    clean = path.strip("/")
    matched_route: _Route | None = None
    matched_groups: dict[str, str] = {}
    path_matched_any_method = False

    for route in ROUTES:
        m = route.pattern.match(clean)
        if m:
            path_matched_any_method = True
            if route.method == request.method:
                matched_route = route
                matched_groups = m.groupdict()
                break

    if matched_route is None:
        if path_matched_any_method:
            return JsonResponse({"error": "method_not_allowed", "detail": "method not allowed"}, status=405)
        return JsonResponse({"error": "not_found", "detail": "unknown endpoint"}, status=404)

    body: dict[str, Any] = {}
    if matched_route.kind == "read":
        try:
            body.update(_coerce_query(request.GET))
        except ValueError:
            return JsonResponse({"error": "bad_request", "detail": "invalid query parameter"}, status=400)
    else:
        raw = request.body or b""
        if len(raw) > MAX_BODY_BYTES:
            return JsonResponse({"error": "payload_too_large", "detail": "body exceeds 1 MiB"}, status=413)
        if raw.strip():
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return JsonResponse({"error": "bad_request", "detail": "invalid JSON body"}, status=400)
            if not isinstance(parsed, dict):
                return JsonResponse({"error": "bad_request", "detail": "JSON body must be an object"}, status=400)
            body.update(parsed)

    for grp, target_key in matched_route.param_map.items():
        val: Any = matched_groups[grp]
        if matched_route.action == "prs.get" and target_key == "id":
            val = int(val)
        body[target_key] = val

    client = get_control_client()
    if client is None:
        return JsonResponse({"error": "control_not_configured", "detail": "control channel not configured"}, status=503)

    sess = getattr(request, "dashboard_session", None)
    actor = f"session-{sess.pk}" if sess is not None else "anonymous"
    timeout_s = READ_TIMEOUT_S if matched_route.kind == "read" else WRITE_TIMEOUT_S

    try:
        data = client.call(matched_route.action, body, actor=actor, timeout_s=timeout_s)
        status = 200
        resp = JsonResponse(data, status=200, safe=False)
    except ControlCallError as exc:
        status = exc.status
        resp = JsonResponse({"error": exc.code, "detail": exc.detail}, status=exc.status)

    if matched_route.kind == "write":
        AuditLog.objects.create(
            session=sess,
            method=request.method,
            path=request.path,
            status=status,
            detail=_audit_detail(matched_route.action, body),
        )
    return resp
