"""Tests for access-key login, sessions, sliding expiry, rate limiting, and logout."""

from __future__ import annotations

import json
from datetime import timedelta

from django.test import TestCase, override_settings
from django.utils import timezone

from dashboard.auth import hash_key
from dashboard.models import LoginAttempt, Session

KEY = "super-secret-dashboard-key"
KEY_HASH = hash_key(KEY)


@override_settings(ACCESS_KEY_HASH=KEY_HASH)
class LoginAndSessionTests(TestCase):
    def _login(self, key: str = KEY, ip: str = "127.0.0.1"):
        return self.client.post(
            "/api/auth/login",
            data=json.dumps({"key": key}),
            content_type="application/json",
            REMOTE_ADDR=ip,
        )

    def test_login_me_and_logout_flow(self) -> None:
        resp = self._login()
        self.assertEqual(resp.status_code, 200)
        token = resp.json()["token"]
        # Plaintext token must never be stored in DB
        self.assertFalse(Session.objects.filter(token_digest=token).exists())

        self.assertEqual(self.client.get("/api/auth/me").status_code, 401)
        self.assertEqual(
            self.client.get("/api/auth/me", HTTP_AUTHORIZATION="Bearer wrong").status_code,
            401,
        )
        me = self.client.get("/api/auth/me", HTTP_AUTHORIZATION=f"Bearer {token}")
        self.assertEqual(me.status_code, 200)
        self.assertTrue(me.json()["ok"])

        out = self.client.post("/api/auth/logout", HTTP_AUTHORIZATION=f"Bearer {token}")
        self.assertEqual(out.status_code, 204)
        self.assertEqual(
            self.client.get("/api/auth/me", HTTP_AUTHORIZATION=f"Bearer {token}").status_code,
            401,
        )

    def test_rate_limit_blocks_after_five_failures(self) -> None:
        for _ in range(5):
            r = self._login(key="wrong-key", ip="127.0.0.1")
            self.assertEqual(r.status_code, 401)
        self.assertEqual(LoginAttempt.objects.filter(ip="127.0.0.1", ok=False).count(), 5)
        blocked = self._login(key=KEY, ip="127.0.0.1")
        self.assertEqual(blocked.status_code, 429)
        self.assertIn("Retry-After", blocked)

    def test_expired_session_rejected_and_sliding_window_extends(self) -> None:
        token = self._login().json()["token"]
        sess = Session.objects.get()
        sess.last_seen_at = timezone.now() - timedelta(hours=2)
        old_exp = timezone.now() + timedelta(days=10)
        sess.expires_at = old_exp
        sess.save()

        r = self.client.get("/api/auth/me", HTTP_AUTHORIZATION=f"Bearer {token}")
        self.assertEqual(r.status_code, 200)
        sess.refresh_from_db()
        self.assertGreater(sess.expires_at, old_exp)

        sess.expires_at = timezone.now() - timedelta(seconds=5)
        sess.save()
        self.assertEqual(
            self.client.get("/api/auth/me", HTTP_AUTHORIZATION=f"Bearer {token}").status_code,
            401,
        )

    @override_settings(ACCESS_KEY_HASH="")
    def test_unconfigured_key_returns_503(self) -> None:
        resp = self._login()
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(resp.json()["error"], "not_configured")

    def test_healthz_remains_public(self) -> None:
        self.assertEqual(self.client.get("/healthz").status_code, 200)
