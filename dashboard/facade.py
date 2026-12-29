"""Allow-listed /api/v1/* facade translating HTTP requests into signed Redis control RPC calls."""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass
from typing import Any

import redis
from django.conf import settings
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt

from dashboard.control_client import ControlCallError, ControlClient
from dashboard.models import AuditLog

MAX_BODY_BYTES = 1024 * 1024
READ_TIMEOUT_S = 10.0
WRITE_TIMEOUT_S = 30.0
_PDF_CHUNK_BYTES = 524_288
_PDF_MAX_CHUNKS = 40
_PDF_MAX_BYTES = 20 * 1024 * 1024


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
    _Route("GET", re.compile(r"^stats$"), "stats", "read", {}),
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
    _Route("GET", re.compile(r"^system/health$"), "system.health", "read", {}),
    _Route("GET", re.compile(r"^sync-runs$"), "sync_runs.list", "read", {}),
    _Route("GET", re.compile(r"^routing/capabilities$"), "routing.capabilities", "read", {}),
    _Route("GET", re.compile(r"^routing/revisions$"), "routing.revisions", "read", {}),
    _Route("POST", re.compile(r"^routing/export$"), "routing.export", "write", {}),
    _Route("POST", re.compile(r"^routing/import$"), "routing.import", "write", {}),
    _Route("GET", re.compile(r"^providers$"), "providers.list", "read", {}),
    _Route("POST", re.compile(r"^providers$"), "providers.create", "write", {}),
    _Route("PUT", re.compile(r"^providers/(?P<id>[a-z0-9_-]{1,64})$"), "providers.update", "write", {"id": "id"}),
    _Route("DELETE", re.compile(r"^providers/(?P<id>[a-z0-9_-]{1,64})$"), "providers.delete", "write", {"id": "id"}),
    _Route(
        "POST",
        re.compile(r"^providers/(?P<id>[a-z0-9_-]{1,64})/discover-models$"),
        "providers.discover_models",
        "write",
        {"id": "provider_id"},
    ),
    _Route(
        "PUT",
        re.compile(r"^providers/(?P<id>[a-z0-9_-]{1,64})/models$"),
        "providers.upsert_model",
        "write",
        {"id": "provider_id"},
    ),
    _Route(
        "DELETE",
        re.compile(r"^providers/(?P<id>[a-z0-9_-]{1,64})/models$"),
        "providers.delete_model",
        "write",
        {"id": "provider_id"},
    ),
    _Route("GET", re.compile(r"^accounts$"), "accounts.list", "read", {}),
    _Route("POST", re.compile(r"^accounts$"), "accounts.create", "write", {}),
    _Route("POST", re.compile(r"^accounts/test-connection$"), "accounts.test_connection", "write", {}),
    _Route("POST", re.compile(r"^accounts/import-ambient$"), "accounts.import_ambient", "write", {}),
    _Route("POST", re.compile(r"^accounts/refresh-all$"), "accounts.refresh_all", "write", {}),
    _Route("POST", re.compile(r"^accounts/login/start$"), "accounts.login.start", "write", {}),
    _Route(
        "GET",
        re.compile(r"^accounts/login/(?P<session_id>[A-Za-z0-9_-]{8,64})$"),
        "accounts.login.status",
        "read",
        {"session_id": "session_id"},
    ),
    _Route(
        "POST",
        re.compile(r"^accounts/login/(?P<session_id>[A-Za-z0-9_-]{8,64})/input$"),
        "accounts.login.input",
        "write",
        {"session_id": "session_id"},
    ),
    _Route(
        "POST",
        re.compile(r"^accounts/login/(?P<session_id>[A-Za-z0-9_-]{8,64})/cancel$"),
        "accounts.login.cancel",
        "write",
        {"session_id": "session_id"},
    ),
    _Route("GET", re.compile(r"^accounts/(?P<name>[A-Za-z0-9._-]{1,64})$"), "accounts.get", "read", {"name": "name"}),
    _Route("PUT", re.compile(r"^accounts/(?P<name>[A-Za-z0-9._-]{1,64})$"), "accounts.update", "write", {"name": "name"}),
    _Route("POST", re.compile(r"^accounts/(?P<name>[A-Za-z0-9._-]{1,64})/enable$"), "accounts.enable", "write", {"name": "name"}),
    _Route("POST", re.compile(r"^accounts/(?P<name>[A-Za-z0-9._-]{1,64})/disable$"), "accounts.disable", "write", {"name": "name"}),
    _Route("POST", re.compile(r"^accounts/(?P<name>[A-Za-z0-9._-]{1,64})/refresh$"), "accounts.refresh", "write", {"name": "name"}),
    _Route("DELETE", re.compile(r"^accounts/(?P<name>[A-Za-z0-9._-]{1,64})$"), "accounts.remove", "write", {"name": "name"}),
    _Route("GET", re.compile(r"^profiles$"), "profiles.list", "read", {}),
    _Route("POST", re.compile(r"^profiles$"), "profiles.create", "write", {}),
    _Route("PUT", re.compile(r"^profiles/(?P<name>[A-Za-z0-9._-]{1,64})$"), "profiles.update", "write", {"name": "name"}),
    _Route("DELETE", re.compile(r"^profiles/(?P<name>[A-Za-z0-9._-]{1,64})$"), "profiles.delete", "write", {"name": "name"}),
    _Route("GET", re.compile(r"^roles$"), "roles.list", "read", {}),
    _Route("PUT", re.compile(r"^roles/(?P<role>triage|prover|reviewer|rework)$"), "roles.update", "write", {"role": "role"}),
    _Route("GET", re.compile(r"^github-accounts$"), "github.list", "read", {}),
    _Route("POST", re.compile(r"^github-accounts$"), "github.create", "write", {}),
    _Route("POST", re.compile(r"^github-accounts/test$"), "github.test", "write", {}),
    _Route("PUT", re.compile(r"^github-accounts/(?P<name>[A-Za-z0-9._-]{1,64})$"), "github.update", "write", {"name": "name"}),
    _Route(
        "POST",
        re.compile(r"^github-accounts/(?P<name>[A-Za-z0-9._-]{1,64})/enable$"),
        "github.enable",
        "write",
        {"name": "name"},
    ),
    _Route(
        "POST",
        re.compile(r"^github-accounts/(?P<name>[A-Za-z0-9._-]{1,64})/disable$"),
        "github.disable",
        "write",
        {"name": "name"},
    ),
    _Route("DELETE", re.compile(r"^github-accounts/(?P<name>[A-Za-z0-9._-]{1,64})$"), "github.remove", "write", {"name": "name"}),
    _Route("POST", re.compile(r"^tasks/(?P<id>[0-9a-fA-F-]{36})/resume$"), "tasks.resume", "write", {"id": "task_id"}),
    _Route("POST", re.compile(r"^tasks/(?P<id>[0-9a-fA-F-]{36})/pin$"), "tasks.pin", "write", {"id": "task_id"}),
    _Route("POST", re.compile(r"^tasks/(?P<id>[0-9a-fA-F-]{36})/unpin$"), "tasks.unpin", "write", {"id": "task_id"}),
    _Route("GET", re.compile(r"^problems/(?P<id>\d{11})/unprovable-report$"), "problems.unprovable_report", "read", {"id": "id"}),
    _Route("GET", re.compile(r"^tasks/(?P<id>[0-9a-fA-F-]{36})/artifacts$"), "artifacts.list", "read", {"id": "task_id"}),
    _Route("GET", re.compile(r"^tasks/(?P<id>[0-9a-fA-F-]{36})/artifacts/text$"), "artifacts.read_text", "read", {"id": "task_id"}),
    _Route("GET", re.compile(r"^ctx/runs$"), "ctx.runs", "read", {}),
    _Route("GET", re.compile(r"^ctx/runs/(?P<id>\d+)/steps$"), "ctx.steps", "read", {"id": "run_id"}),
    _Route("GET", re.compile(r"^ctx/search$"), "ctx.search", "read", {}),
)

_INT_QUERY_KEYS = frozenset({"limit", "offset", "after_id", "snapshots_limit", "run_id", "chunk_bytes"})
_FLOAT_QUERY_KEYS = frozenset({"min_triage", "max_triage"})
_BOOL_QUERY_KEYS = frozenset({"has_rejection", "triaged", "fresh"})
_INT_PARAM_KEYS = frozenset({("prs.get", "id"), ("ctx.steps", "run_id")})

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


def _parse_bool(raw: str) -> bool:
    low = raw.lower()
    if low in ("true", "1"):
        return True
    if low in ("false", "0"):
        return False
    raise ValueError(f"invalid boolean value: {raw!r}")


def _coerce_query(query_dict) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in query_dict.items():
        if v == "":
            continue
        if k in _INT_QUERY_KEYS:
            out[k] = int(v)
        elif k in _FLOAT_QUERY_KEYS:
            out[k] = float(v)
        elif k in _BOOL_QUERY_KEYS:
            out[k] = _parse_bool(v)
        else:
            out[k] = v
    return out


def _actor_for(request: HttpRequest) -> tuple[Any, str]:
    sess = getattr(request, "dashboard_session", None)
    actor = f"session-{sess.pk}" if sess is not None else "anonymous"
    return sess, actor


_REDACTED_BODY_KEYS = frozenset(
    {
        "api_key",
        "zai_api_key",
        "coding_plan_key",
        "monitor_api_key",
        "oauth_token",
        "token",
        "text",
        "code",
        "password",
        "secret",
    }
)


def sanitize_audit_payload(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {
            k: ("[REDACTED]" if isinstance(k, str) and k.lower() in _REDACTED_BODY_KEYS else sanitize_audit_payload(v))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [sanitize_audit_payload(v) for v in obj]
    return obj


_sanitize_audit_payload = sanitize_audit_payload


def build_audit_detail(action: str, body: dict[str, Any], *, auth_mode: str | None = None) -> dict[str, Any]:
    if action == "config.patch":
        patch = body.get("patch") if isinstance(body.get("patch"), dict) else {}
        out: dict[str, Any] = {
            "action": action,
            "keys": sorted(patch.keys()),
            "confirm": bool(body.get("confirm", False)),
            "reason": str(body.get("reason", ""))[:300],
        }
    else:
        out = {"action": action, "body": sanitize_audit_payload(body)}
    if auth_mode is not None:
        out["auth"] = auth_mode
    return out


_audit_detail = build_audit_detail


class PdfAssemblyError(Exception):
    def __init__(self, status: int, code: str, detail: str):
        super().__init__(f"{status} {code}: {detail}")
        self.status = status
        self.code = code
        self.detail = detail


def assemble_task_pdf_bytes(
    client: ControlClient,
    *,
    task_id: str,
    source: str = "workspace",
    actor: str,
) -> bytes:
    """Fetch and validate chunked report.pdf bytes up to 20 MiB from AutoSolver."""
    buf = bytearray()
    offset = 0
    eof = False
    for _ in range(_PDF_MAX_CHUNKS):
        chunk = client.call(
            "artifacts.read_pdf_chunk",
            {
                "task_id": task_id,
                "source": source,
                "offset": offset,
                "chunk_bytes": _PDF_CHUNK_BYTES,
            },
            actor=actor,
            timeout_s=READ_TIMEOUT_S,
        )
        if not isinstance(chunk, dict) or "b64" not in chunk:
            raise PdfAssemblyError(502, "bad_reply", "malformed pdf chunk")

        try:
            raw = base64.b64decode(chunk["b64"], validate=True)
        except (ValueError, TypeError) as exc:
            raise PdfAssemblyError(502, "bad_reply", "invalid pdf chunk base64") from exc

        if len(buf) + len(raw) > _PDF_MAX_BYTES:
            raise PdfAssemblyError(502, "payload_too_large", "pdf exceeds 20 MiB limit")
        buf.extend(raw)

        if chunk.get("eof"):
            eof = True
            break

        if not raw:
            raise PdfAssemblyError(502, "bad_reply", "empty non-eof pdf chunk")

        next_offset = chunk.get("next_offset")
        if not isinstance(next_offset, int) or isinstance(next_offset, bool) or next_offset <= offset:
            raise PdfAssemblyError(502, "bad_reply", "invalid next_offset")
        offset = next_offset

    if not eof:
        raise PdfAssemblyError(502, "payload_too_large", "pdf exceeds max chunk limit")
    if not buf:
        raise PdfAssemblyError(502, "bad_reply", "empty pdf")
    return bytes(buf)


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
        if request.method == "DELETE" and request.GET:
            try:
                body.update(_coerce_query(request.GET))
            except ValueError:
                return JsonResponse({"error": "bad_request", "detail": "invalid query parameter"}, status=400)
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
        if (matched_route.action, target_key) in _INT_PARAM_KEYS:
            val = int(val)
        body[target_key] = val

    client = get_control_client()
    if client is None:
        return JsonResponse({"error": "control_not_configured", "detail": "control channel not configured"}, status=503)

    sess, actor = _actor_for(request)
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


@csrf_exempt
def handle_task_artifact_pdf(request: HttpRequest, task_id: Any) -> HttpResponse:
    """Assemble chunked report.pdf bytes from AutoSolver into an application/pdf response."""
    if request.method != "GET":
        return JsonResponse({"error": "method_not_allowed", "detail": "method not allowed"}, status=405)

    client = get_control_client()
    if client is None:
        return JsonResponse({"error": "control_not_configured", "detail": "control channel not configured"}, status=503)

    _, actor = _actor_for(request)
    source = request.GET.get("source") or "workspace"
    try:
        pdf_bytes = assemble_task_pdf_bytes(client, task_id=str(task_id), source=source, actor=actor)
    except (ControlCallError, PdfAssemblyError) as exc:
        return JsonResponse({"error": exc.code, "detail": exc.detail}, status=exc.status)

    resp = HttpResponse(pdf_bytes, content_type="application/pdf")
    resp["Cache-Control"] = "no-store"
    resp["Content-Disposition"] = 'inline; filename="report.pdf"'
    return resp
