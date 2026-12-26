"""Tests for the /api/v1/* facade routing, validation, audit logging, and error mapping."""

from __future__ import annotations

import json
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from dashboard.auth import new_token, token_digest
from dashboard.control_client import ControlCallError
from dashboard.models import AuditLog, Session


class _FakeClient:
    def __init__(self, response=None, exc: Exception | None = None):
        self.calls: list[tuple[str, dict, str, float]] = []
        self.response = response if response is not None else {"ok": True}
        self.exc = exc

    def call(self, action: str, body: dict | None = None, *, actor: str, timeout_s: float = 10.0):
        self.calls.append((action, dict(body or {}), actor, timeout_s))
        if self.exc is not None:
            raise self.exc
        return self.response


class FacadeTests(TestCase):
    def setUp(self) -> None:
        self.raw_token = new_token()
        now = timezone.now()
        self.session = Session.objects.create(
            token_digest=token_digest(self.raw_token),
            last_seen_at=now,
            expires_at=now + timedelta(days=10),
        )
        self.auth = {"HTTP_AUTHORIZATION": f"Bearer {self.raw_token}"}

    def test_requires_authentication(self) -> None:
        self.assertEqual(self.client.get("/api/v1/status").status_code, 401)

    def test_read_mapping_and_query_params(self) -> None:
        fake = _FakeClient({"items": [], "total": 0})
        with patch("dashboard.facade.get_control_client", return_value=fake):
            r = self.client.get("/api/v1/problems?local_status=submitted&triaged=true&min_triage=0.5&limit=20", **self.auth)
        self.assertEqual(r.status_code, 200)
        action, body, actor, timeout_s = fake.calls[0]
        self.assertEqual(action, "problems.list")
        self.assertEqual(body, {"local_status": "submitted", "triaged": True, "min_triage": 0.5, "limit": 20})
        self.assertEqual(actor, f"session-{self.session.pk}")
        self.assertEqual(timeout_s, 10.0)
        self.assertNotIn(self.raw_token, json.dumps(fake.calls))

    def test_invalid_path_and_method_rejected_before_rpc(self) -> None:
        fake = _FakeClient()
        with patch("dashboard.facade.get_control_client", return_value=fake):
            self.assertEqual(self.client.get("/api/v1/problems/abc", **self.auth).status_code, 404)
            self.assertEqual(self.client.delete("/api/v1/problems/00000000001", **self.auth).status_code, 405)
        self.assertEqual(fake.calls, [])

    def test_write_creates_audit_log_and_validates_body(self) -> None:
        fake = _FakeClient({"revision": 1, "changed": {"max_parallel": [4, 6]}})
        with patch("dashboard.facade.get_control_client", return_value=fake):
            r = self.client.put(
                "/api/v1/config",
                data=json.dumps({"patch": {"max_parallel": 6}}),
                content_type="application/json",
                **self.auth,
            )
            bad = self.client.put(
                "/api/v1/config",
                data="{not-json",
                content_type="application/json",
                **self.auth,
            )
            big = self.client.put(
                "/api/v1/config",
                data="x" * (1024 * 1024 + 10),
                content_type="application/json",
                **self.auth,
            )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(big.status_code, 413)
        log = AuditLog.objects.filter(path="/api/v1/config").get()
        self.assertEqual(log.status, 200)
        self.assertEqual(log.detail["keys"], ["max_parallel"])

    def test_timeout_maps_to_504(self) -> None:
        fake = _FakeClient(exc=ControlCallError(504, "timeout", "timed out"))
        with patch("dashboard.facade.get_control_client", return_value=fake):
            r = self.client.get("/api/v1/status", **self.auth)
        self.assertEqual(r.status_code, 504)
        self.assertEqual(r.json()["error"], "timeout")
