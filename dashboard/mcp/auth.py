"""Dual-mode Bearer authentication (Session token + digest-cached Access Key) for /mcp."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import Literal

from django.conf import settings
from django.http import HttpRequest
from django.utils import timezone

from dashboard.auth import token_digest, verify_key
from dashboard.models import AuditLog, LoginAttempt, Session
from dashboard.views_auth import MAX_FAILURES_PER_MINUTE, client_ip

_CACHE_TTL_SECONDS = 300.0
_CACHE_MAX_ENTRIES = 64
_CACHE_LOCK = threading.Lock()
_VERIFIED_KEY_CACHE: dict[tuple[str, str], float] = {}


@dataclass(frozen=True)
class McpAuthContext:
    mode: Literal["session", "access_key"]
    session: Session | None
    actor: str
    ip: str


class McpAuthError(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        detail: str,
        *,
        headers: dict[str, str] | None = None,
    ):
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail
        self.headers: dict[str, str] = dict(headers or {})


def clear_verified_key_cache() -> None:
    """Clear the process-local verified access-key digest cache."""
    with _CACHE_LOCK:
        _VERIFIED_KEY_CACHE.clear()


def _is_cached_access_key(key_sha256: str, stored_hash: str, now_mono: float) -> bool:
    cache_key = (key_sha256, stored_hash)
    with _CACHE_LOCK:
        exp = _VERIFIED_KEY_CACHE.get(cache_key)
        if exp is None:
            return False
        if exp <= now_mono:
            _VERIFIED_KEY_CACHE.pop(cache_key, None)
            return False
        return True


def _store_cached_access_key(key_sha256: str, stored_hash: str, now_mono: float) -> None:
    cache_key = (key_sha256, stored_hash)
    with _CACHE_LOCK:
        expired = [k for k, exp in _VERIFIED_KEY_CACHE.items() if exp <= now_mono]
        for k in expired:
            _VERIFIED_KEY_CACHE.pop(k, None)
        if len(_VERIFIED_KEY_CACHE) >= _CACHE_MAX_ENTRIES:
            oldest = min(_VERIFIED_KEY_CACHE, key=_VERIFIED_KEY_CACHE.__getitem__)
            _VERIFIED_KEY_CACHE.pop(oldest, None)
        _VERIFIED_KEY_CACHE[cache_key] = now_mono + _CACHE_TTL_SECONDS


def authenticate_mcp_request(request: HttpRequest) -> McpAuthContext:
    """Authenticate `Authorization: Bearer <secret>` via Session table or static Access Key."""
    ip = client_ip(request)
    header = request.META.get("HTTP_AUTHORIZATION", "")
    scheme, _, raw_token = header.partition(" ")
    secret = raw_token.strip()
    if scheme.lower() != "bearer" or not secret:
        raise McpAuthError(401, "unauthorized", "Bearer token is required")

    digest = token_digest(secret)
    now = timezone.now()

    # 1. Fast SHA-256 lookup in active Sessions
    sess = Session.objects.filter(token_digest=digest, revoked=False, expires_at__gt=now).first()
    if sess is not None:
        if now - sess.last_seen_at >= timedelta(hours=1):
            ttl_days = getattr(settings, "SESSION_TTL_DAYS", 30)
            sess.last_seen_at = now
            sess.expires_at = now + timedelta(days=ttl_days)
            sess.save(update_fields=["last_seen_at", "expires_at"])
        return McpAuthContext(mode="session", session=sess, actor=f"mcp:session-{sess.pk}", ip=ip)

    # 2. Fallback to static Access Key with brute-force rate limit & 5-min SHA-256 digest cache
    stored_hash = getattr(settings, "ACCESS_KEY_HASH", "")
    if not stored_hash:
        raise McpAuthError(401, "unauthorized", "invalid or expired token")

    window_start = now - timedelta(seconds=60)
    recent_failures = LoginAttempt.objects.filter(ip=ip, ok=False, ts__gte=window_start).count()
    if recent_failures >= MAX_FAILURES_PER_MINUTE:
        raise McpAuthError(
            429,
            "rate_limited",
            "too many failed attempts",
            headers={"Retry-After": "60"},
        )

    now_mono = time.monotonic()
    if _is_cached_access_key(digest, stored_hash, now_mono):
        return McpAuthContext(mode="access_key", session=None, actor="mcp:access-key", ip=ip)

    if verify_key(secret, stored_hash):
        _store_cached_access_key(digest, stored_hash, now_mono)
        return McpAuthContext(mode="access_key", session=None, actor="mcp:access-key", ip=ip)

    LoginAttempt.objects.create(ip=ip, ok=False)
    AuditLog.objects.create(
        session=None,
        method="MCP",
        path=request.path or "/mcp",
        status=401,
        detail={"ip": ip, "auth": "invalid_bearer"},
    )
    raise McpAuthError(401, "unauthorized", "invalid or expired token")
