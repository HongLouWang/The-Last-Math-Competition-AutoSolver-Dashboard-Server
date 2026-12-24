"""Access-key login, logout, and session-status endpoints."""

from __future__ import annotations

import json
from datetime import timedelta

from django.conf import settings
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from dashboard.auth import new_token, token_digest, verify_key
from dashboard.models import AuditLog, LoginAttempt, Session

MAX_FAILURES_PER_MINUTE = 5


def client_ip(request: HttpRequest) -> str:
    if getattr(settings, "TRUST_PROXY_HEADERS", False):
        xff = request.META.get("HTTP_X_FORWARDED_FOR", "").strip()
        if xff:
            return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR") or "127.0.0.1"


@csrf_exempt
@require_POST
def login(request: HttpRequest) -> JsonResponse:
    stored_hash = getattr(settings, "ACCESS_KEY_HASH", "")
    if not stored_hash:
        return JsonResponse({"error": "not_configured", "detail": "access key is not configured"}, status=503)

    ip = client_ip(request)
    now = timezone.now()
    window_start = now - timedelta(seconds=60)
    recent_failures = LoginAttempt.objects.filter(ip=ip, ok=False, ts__gte=window_start).count()
    if recent_failures >= MAX_FAILURES_PER_MINUTE:
        resp = JsonResponse({"error": "rate_limited", "detail": "too many failed attempts"}, status=429)
        resp["Retry-After"] = "60"
        return resp

    try:
        body = json.loads(request.body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JsonResponse({"error": "bad_request", "detail": "invalid JSON"}, status=400)
    if not isinstance(body, dict) or not isinstance(body.get("key"), str) or not body["key"]:
        return JsonResponse({"error": "bad_request", "detail": "key is required"}, status=400)

    if not verify_key(body["key"], stored_hash):
        LoginAttempt.objects.create(ip=ip, ok=False)
        AuditLog.objects.create(session=None, method="POST", path=request.path, status=401, detail={"ip": ip})
        return JsonResponse({"error": "invalid_key", "detail": "invalid access key"}, status=401)

    LoginAttempt.objects.create(ip=ip, ok=True)
    raw_token = new_token()
    ttl_days = getattr(settings, "SESSION_TTL_DAYS", 30)
    expires_at = now + timedelta(days=ttl_days)
    sess = Session.objects.create(
        token_digest=token_digest(raw_token),
        last_seen_at=now,
        expires_at=expires_at,
        ip=ip,
    )
    AuditLog.objects.create(session=sess, method="POST", path=request.path, status=200, detail={"ip": ip})
    return JsonResponse({"token": raw_token, "expires_at": expires_at.isoformat()}, status=200)


@csrf_exempt
@require_POST
def logout(request: HttpRequest) -> HttpResponse:
    sess: Session = request.dashboard_session
    sess.revoked = True
    sess.save(update_fields=["revoked"])
    AuditLog.objects.create(session=sess, method="POST", path=request.path, status=204, detail={})
    return HttpResponse(status=204)


@require_GET
def me(request: HttpRequest) -> JsonResponse:
    sess: Session = request.dashboard_session
    return JsonResponse(
        {"ok": True, "session_id": sess.pk, "expires_at": sess.expires_at.isoformat()},
        status=200,
    )


@require_GET
def sessions_list(request: HttpRequest) -> JsonResponse:
    sess: Session = request.dashboard_session
    rows = Session.objects.order_by("-created_at", "-id")
    items = [
        {
            "id": row.pk,
            "created_at": row.created_at.isoformat(),
            "last_seen_at": row.last_seen_at.isoformat(),
            "expires_at": row.expires_at.isoformat(),
            "ip": row.ip,
            "revoked": row.revoked,
            "is_current": row.pk == sess.pk,
        }
        for row in rows
    ]
    return JsonResponse({"items": items}, status=200)


@csrf_exempt
@require_POST
def session_revoke(request: HttpRequest, session_id: int) -> JsonResponse:
    sess: Session = request.dashboard_session
    target = Session.objects.filter(pk=session_id).first()
    if target is None:
        return JsonResponse({"error": "not_found", "detail": "session not found"}, status=404)
    if not target.revoked:
        target.revoked = True
        target.save(update_fields=["revoked"])
    AuditLog.objects.create(
        session=sess,
        method="POST",
        path=request.path,
        status=200,
        detail={"action": "session.revoke", "target_session_id": target.pk},
    )
    return JsonResponse({"id": target.pk, "revoked": True}, status=200)


@csrf_exempt
@require_POST
def sessions_revoke_others(request: HttpRequest) -> JsonResponse:
    sess: Session = request.dashboard_session
    revoked_count = Session.objects.filter(revoked=False).exclude(pk=sess.pk).update(revoked=True)
    AuditLog.objects.create(
        session=sess,
        method="POST",
        path=request.path,
        status=200,
        detail={"action": "sessions.revoke_others", "revoked_count": revoked_count},
    )
    return JsonResponse({"revoked_count": revoked_count}, status=200)
