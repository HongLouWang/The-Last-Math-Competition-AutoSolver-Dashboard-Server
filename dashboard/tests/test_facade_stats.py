"""Tests for the /api/v1/stats facade route and the `stats` MCP tool."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from dashboard.auth import new_token, token_digest
from dashboard.mcp.auth import McpAuthContext
from dashboard.mcp.schemas import InvalidParamsError
from dashboard.mcp.tools import call_tool
from dashboard.models import Session


class _FakeClient:
    def __init__(self, response=None):
        self.calls: list[tuple[str, dict, str, float]] = []
        self.response = response if response is not None else {"cached": False}

    def call(self, action, body=None, *, actor, timeout_s=10.0):
        self.calls.append((action, dict(body or {}), actor, timeout_s))
        return self.response


class StatsFacadeTests(TestCase):
    def setUp(self) -> None:
        self.raw_token = new_token()
        now = timezone.now()
        self.session = Session.objects.create(
            token_digest=token_digest(self.raw_token), last_seen_at=now, expires_at=now + timedelta(days=10)
        )
        self.auth = {"HTTP_AUTHORIZATION": f"Bearer {self.raw_token}"}

    def test_get_stats_forwards_query(self) -> None:
        fake = _FakeClient()
        with patch("dashboard.facade.get_control_client", return_value=fake):
            r = self.client.get("/api/v1/stats?range=7d&tz=Asia/Shanghai&fresh=true", **self.auth)
        self.assertEqual(r.status_code, 200)
        action, body, _actor, timeout_s = fake.calls[0]
        self.assertEqual(action, "stats")
        self.assertEqual(body, {"range": "7d", "tz": "Asia/Shanghai", "fresh": True})
        self.assertEqual(timeout_s, 10.0)

    def test_get_stats_custom_window_and_fresh_false(self) -> None:
        fake = _FakeClient()
        with patch("dashboard.facade.get_control_client", return_value=fake):
            r = self.client.get(
                "/api/v1/stats",
                {"range": "custom", "since": "2026-12-01T00:00:00Z", "until": "2026-12-08T00:00:00Z", "fresh": "0"},
                **self.auth,
            )
        self.assertEqual(r.status_code, 200)
        _action, body, _actor, _timeout_s = fake.calls[0]
        self.assertEqual(
            body,
            {"range": "custom", "since": "2026-12-01T00:00:00Z", "until": "2026-12-08T00:00:00Z", "fresh": False},
        )

    def test_post_not_allowed(self) -> None:
        fake = _FakeClient()
        with patch("dashboard.facade.get_control_client", return_value=fake):
            self.assertEqual(self.client.post("/api/v1/stats", **self.auth).status_code, 405)
        self.assertEqual(fake.calls, [])


class StatsMcpToolTests(TestCase):
    def setUp(self) -> None:
        self.auth = McpAuthContext(mode="access_key", session=None, actor="mcp:access-key", ip="10.0.0.9")

    def test_schema_rejects_bad_range(self) -> None:
        with self.assertRaises(InvalidParamsError):
            call_tool("stats", {"range": "1y"}, auth=self.auth)

    def test_call_dispatches_to_stats_action(self) -> None:
        fake = _FakeClient({"cached": True})
        with patch("dashboard.mcp.tools.get_control_client", return_value=fake):
            call_tool("stats", {"range": "custom", "since": "2026-12-01T00:00:00Z", "fresh": True}, auth=self.auth)
        action, body, actor, _ = fake.calls[0]
        self.assertEqual(action, "stats")
        self.assertEqual(body, {"range": "custom", "since": "2026-12-01T00:00:00Z", "fresh": True})
        self.assertEqual(actor, "mcp:access-key")
