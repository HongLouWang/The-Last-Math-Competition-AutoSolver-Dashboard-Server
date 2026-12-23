"""Bearer session-token authentication middleware for /api/* routes."""

from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.utils import timezone

from dashboard.auth import token_digest
from dashboard.models import Session


class TokenAuthMiddleware:
    OPEN_PATHS = frozenset({"/healthz", "/api/auth/login"})

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        path = request.path
        if path.startswith("/api/") and path not in self.OPEN_PATHS and request.method != "OPTIONS":
            sess = self._authenticate(request)
            if sess is None:
                return JsonResponse({"error": "unauthorized"}, status=401)
            request.dashboard_session = sess
        return self.get_response(request)

    def _authenticate(self, request: HttpRequest) -> Session | None:
        header = request.META.get("HTTP_AUTHORIZATION", "")
        scheme, _, raw_token = header.partition(" ")
        if scheme.lower() != "bearer" or not raw_token.strip():
            return None
        digest = token_digest(raw_token.strip())
        now = timezone.now()
        sess = Session.objects.filter(token_digest=digest, revoked=False, expires_at__gt=now).first()
        if sess is None:
            return None
        if now - sess.last_seen_at >= timedelta(hours=1):
            ttl_days = getattr(settings, "SESSION_TTL_DAYS", 30)
            sess.last_seen_at = now
            sess.expires_at = now + timedelta(days=ttl_days)
            sess.save(update_fields=["last_seen_at", "expires_at"])
        return sess
