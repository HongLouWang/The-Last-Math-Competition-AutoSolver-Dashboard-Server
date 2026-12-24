"""Tests for session governance and local AuditLog query endpoints."""

from __future__ import annotations

from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from dashboard.auth import new_token, token_digest
from dashboard.models import AuditLog, Session


class SessionsAndAuditTests(TestCase):
    def setUp(self) -> None:
        now = timezone.now()
        self.tok1 = new_token()
        self.tok2 = new_token()
        self.s1 = Session.objects.create(
            token_digest=token_digest(self.tok1),
            last_seen_at=now,
            expires_at=now + timedelta(days=10),
            ip="10.0.0.1",
        )
        self.s2 = Session.objects.create(
            token_digest=token_digest(self.tok2),
            last_seen_at=now,
            expires_at=now + timedelta(days=10),
            ip="10.0.0.2",
        )
        AuditLog.objects.create(
            session=self.s1,
            method="POST",
            path="/api/v1/pause",
            status=200,
            detail={"action": "pause.set", "reason": "Maintenance Window"},
        )
        AuditLog.objects.create(
            session=self.s2,
            method="PUT",
            path="/api/v1/config",
            status=400,
            detail={"action": "config.patch", "keys": ["max_parallel"]},
        )
        self.auth1 = {"HTTP_AUTHORIZATION": f"Bearer {self.tok1}"}

    def test_requires_authentication(self) -> None:
        self.assertEqual(self.client.get("/api/auth/sessions").status_code, 401)
        self.assertEqual(self.client.post(f"/api/auth/sessions/{self.s2.pk}/revoke").status_code, 401)
        self.assertEqual(self.client.post("/api/auth/sessions/revoke-others").status_code, 401)
        self.assertEqual(self.client.get("/api/v1/audit-logs").status_code, 401)

    def test_list_and_revoke_sessions_never_leak_token_digest(self) -> None:
        r = self.client.get("/api/auth/sessions", **self.auth1)
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(len(body["items"]), 2)
        for item in body["items"]:
            self.assertNotIn("token_digest", item)
            self.assertIn("created_at", item)
            self.assertIn("last_seen_at", item)
            self.assertIn("expires_at", item)
            self.assertIn("ip", item)
            self.assertIn("revoked", item)
            self.assertIn("is_current", item)

        cur = next(item for item in body["items"] if item["id"] == self.s1.pk)
        other = next(item for item in body["items"] if item["id"] == self.s2.pk)
        self.assertTrue(cur["is_current"])
        self.assertFalse(other["is_current"])

        rev = self.client.post(f"/api/auth/sessions/{self.s2.pk}/revoke", **self.auth1)
        self.assertEqual(rev.status_code, 200)
        self.assertEqual(rev.json(), {"id": self.s2.pk, "revoked": True})
        self.assertEqual(
            self.client.get("/api/auth/me", HTTP_AUTHORIZATION=f"Bearer {self.tok2}").status_code,
            401,
        )
        self.assertTrue(
            AuditLog.objects.filter(
                session=self.s1,
                method="POST",
                path=f"/api/auth/sessions/{self.s2.pk}/revoke",
                status=200,
            ).exists()
        )

    def test_revoke_missing_session_returns_404_json(self) -> None:
        r = self.client.post("/api/auth/sessions/999999/revoke", **self.auth1)
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.json()["error"], "not_found")

    def test_revoke_others_keeps_current_session(self) -> None:
        tok3 = new_token()
        now = timezone.now()
        Session.objects.create(
            token_digest=token_digest(tok3),
            last_seen_at=now,
            expires_at=now + timedelta(days=10),
        )
        r = self.client.post("/api/auth/sessions/revoke-others", **self.auth1)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["revoked_count"], 2)
        self.assertEqual(self.client.get("/api/auth/me", **self.auth1).status_code, 200)
        self.assertEqual(
            self.client.get("/api/auth/me", HTTP_AUTHORIZATION=f"Bearer {tok3}").status_code,
            401,
        )
        self.assertTrue(
            AuditLog.objects.filter(
                session=self.s1,
                method="POST",
                path="/api/auth/sessions/revoke-others",
                status=200,
            ).exists()
        )

    def test_audit_logs_list_filters_locally_without_redis(self) -> None:
        r = self.client.get("/api/v1/audit-logs?method=POST&status=200", **self.auth1)
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["limit"], 50)
        self.assertEqual(data["offset"], 0)
        self.assertEqual(data["items"][0]["path"], "/api/v1/pause")
        self.assertEqual(data["items"][0]["session_id"], self.s1.pk)

    def test_audit_logs_list_q_session_and_pagination_filters(self) -> None:
        r_session = self.client.get(f"/api/v1/audit-logs?session_id={self.s2.pk}", **self.auth1)
        self.assertEqual(r_session.status_code, 200)
        self.assertEqual(r_session.json()["total"], 1)
        self.assertEqual(r_session.json()["items"][0]["path"], "/api/v1/config")

        r_q_detail = self.client.get("/api/v1/audit-logs?q=maintenance", **self.auth1)
        self.assertEqual(r_q_detail.status_code, 200)
        self.assertEqual(r_q_detail.json()["total"], 1)
        self.assertEqual(r_q_detail.json()["items"][0]["path"], "/api/v1/pause")

        r_q_path = self.client.get("/api/v1/audit-logs?q=CONFIG", **self.auth1)
        self.assertEqual(r_q_path.status_code, 200)
        self.assertEqual(r_q_path.json()["total"], 1)
        self.assertEqual(r_q_path.json()["items"][0]["path"], "/api/v1/config")

        r_page = self.client.get("/api/v1/audit-logs?limit=1&offset=1", **self.auth1)
        self.assertEqual(r_page.status_code, 200)
        self.assertEqual(r_page.json()["total"], 2)
        self.assertEqual(len(r_page.json()["items"]), 1)

    def test_audit_logs_list_validates_query_params(self) -> None:
        for bad_qs in (
            "limit=0",
            "limit=201",
            "limit=abc",
            "offset=-1",
            "status=bad",
            "session_id=bad",
        ):
            r = self.client.get(f"/api/v1/audit-logs?{bad_qs}", **self.auth1)
            self.assertEqual(r.status_code, 400, msg=bad_qs)
