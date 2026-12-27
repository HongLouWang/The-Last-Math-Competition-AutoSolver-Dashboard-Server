"""Tests for dual-mode MCP Bearer authentication, scrypt digest caching, and shared facade helpers."""

from __future__ import annotations

import base64
from datetime import timedelta
from unittest.mock import patch

from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from dashboard.auth import hash_key, new_token, token_digest
from dashboard.facade import PdfAssemblyError, assemble_task_pdf_bytes, build_audit_detail
from dashboard.mcp.auth import (
    McpAuthError,
    authenticate_mcp_request,
    clear_verified_key_cache,
)
from dashboard.models import AuditLog, LoginAttempt, Session

RAW_ACCESS_KEY = "mcp-operator-master-access-key"
ACCESS_KEY_HASH = hash_key(RAW_ACCESS_KEY)
ALT_ACCESS_KEY = "rotated-operator-access-key"
ALT_ACCESS_KEY_HASH = hash_key(ALT_ACCESS_KEY)


class _FakePdfClient:
    def __init__(self, chunks: list[dict]):
        self.chunks = list(chunks)
        self.calls: list[tuple[str, dict, str]] = []

    def call(self, action: str, body: dict | None = None, *, actor: str, timeout_s: float = 10.0):
        self.calls.append((action, dict(body or {}), actor))
        return self.chunks.pop(0)


@override_settings(ACCESS_KEY_HASH=ACCESS_KEY_HASH)
class McpAuthAndFacadeHelperTests(TestCase):
    def setUp(self) -> None:
        clear_verified_key_cache()
        self.rf = RequestFactory()

    def tearDown(self) -> None:
        clear_verified_key_cache()

    def _req(self, token: str | None = None, *, ip: str = "10.10.0.5"):
        headers = {}
        if token is not None:
            headers["HTTP_AUTHORIZATION"] = f"Bearer {token}"
        return self.rf.post("/mcp", data=b"{}", content_type="application/json", REMOTE_ADDR=ip, **headers)

    def test_missing_or_non_bearer_header_raises_401(self) -> None:
        with self.assertRaises(McpAuthError) as ctx:
            authenticate_mcp_request(self._req(None))
        self.assertEqual(ctx.exception.status, 401)

        raw_req = self.rf.post("/mcp", HTTP_AUTHORIZATION="Basic abcdef")
        with self.assertRaises(McpAuthError) as ctx2:
            authenticate_mcp_request(raw_req)
        self.assertEqual(ctx2.exception.status, 401)

    def test_session_token_authenticates_and_slides_ttl_after_one_hour(self) -> None:
        tok = new_token()
        now = timezone.now()
        old_exp = now + timedelta(days=5)
        sess = Session.objects.create(
            token_digest=token_digest(tok),
            last_seen_at=now - timedelta(hours=2),
            expires_at=old_exp,
            ip="10.10.0.1",
        )

        auth = authenticate_mcp_request(self._req(tok))
        self.assertEqual(auth.mode, "session")
        self.assertEqual(auth.session, sess)
        self.assertEqual(auth.actor, f"mcp:session-{sess.pk}")

        sess.refresh_from_db()
        self.assertGreater(sess.expires_at, old_exp)

        sess.revoked = True
        sess.save(update_fields=["revoked"])
        with self.assertRaises(McpAuthError) as revoked_exc:
            authenticate_mcp_request(self._req(tok))
        self.assertEqual(revoked_exc.exception.status, 401)

    def test_access_key_authenticates_uses_digest_cache_and_invalidates_on_rotation(self) -> None:
        with patch("dashboard.mcp.auth.verify_key", wraps=__import__("dashboard.auth", fromlist=["verify_key"]).verify_key) as spy:
            auth1 = authenticate_mcp_request(self._req(RAW_ACCESS_KEY))
            auth2 = authenticate_mcp_request(self._req(RAW_ACCESS_KEY))
            self.assertEqual(spy.call_count, 1)

        self.assertEqual(auth1.mode, "access_key")
        self.assertIsNone(auth1.session)
        self.assertEqual(auth1.actor, "mcp:access-key")
        self.assertEqual(auth2.actor, "mcp:access-key")

        with override_settings(ACCESS_KEY_HASH=ALT_ACCESS_KEY_HASH):
            with self.assertRaises(McpAuthError) as old_exc:
                authenticate_mcp_request(self._req(RAW_ACCESS_KEY))
            self.assertEqual(old_exc.exception.status, 401)

            rotated_auth = authenticate_mcp_request(self._req(ALT_ACCESS_KEY))
            self.assertEqual(rotated_auth.mode, "access_key")

    def test_access_key_brute_force_rate_limit_and_audit_log(self) -> None:
        for _ in range(5):
            with self.assertRaises(McpAuthError) as bad:
                authenticate_mcp_request(self._req("wrong-secret-key", ip="10.20.0.9"))
            self.assertEqual(bad.exception.status, 401)

        self.assertEqual(LoginAttempt.objects.filter(ip="10.20.0.9", ok=False).count(), 5)
        self.assertEqual(AuditLog.objects.filter(method="MCP", status=401).count(), 5)

        with self.assertRaises(McpAuthError) as limited:
            authenticate_mcp_request(self._req(RAW_ACCESS_KEY, ip="10.20.0.9"))
        self.assertEqual(limited.exception.status, 429)
        self.assertEqual(limited.exception.headers.get("Retry-After"), "60")

    def test_shared_audit_detail_and_pdf_assembly_helpers(self) -> None:
        detail = build_audit_detail(
            "accounts.create",
            {"name": "acc1", "api_key": "sk-live-secret", "nested": {"token": "ghp_secret"}},
            auth_mode="access_key",
        )
        self.assertEqual(detail["body"]["api_key"], "[REDACTED]")
        self.assertEqual(detail["body"]["nested"]["token"], "[REDACTED]")
        self.assertEqual(detail["auth"], "access_key")

        c1 = base64.b64encode(b"%PDF-1.5\nhello ").decode("ascii")
        c2 = base64.b64encode(b"world\n%%EOF").decode("ascii")
        client = _FakePdfClient(
            [
                {"b64": c1, "eof": False, "next_offset": 15},
                {"b64": c2, "eof": True, "next_offset": 26},
            ]
        )
        pdf_bytes = assemble_task_pdf_bytes(client, task_id="00000000-0000-0000-0000-000000000001", source="workspace", actor="mcp:access-key")
        self.assertEqual(pdf_bytes, b"%PDF-1.5\nhello world\n%%EOF")

        bad_client = _FakePdfClient([{"b64": "!!!not-base64!!!", "eof": True}])
        with self.assertRaises(PdfAssemblyError) as pdf_err:
            assemble_task_pdf_bytes(bad_client, task_id="00000000-0000-0000-0000-000000000001", source="workspace", actor="mcp:access-key")
        self.assertEqual(pdf_err.exception.status, 502)
