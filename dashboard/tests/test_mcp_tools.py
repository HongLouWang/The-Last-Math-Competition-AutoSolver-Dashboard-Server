"""Tests for the 76-tool 1:1 MCP catalog, strict JSON Schema validation, PDF reading, and AuditLog redaction."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from dashboard.auth import new_token, token_digest
from dashboard.control_client import ControlCallError
from dashboard.facade import ROUTES
from dashboard.mcp.auth import McpAuthContext
from dashboard.mcp.schemas import InvalidParamsError
from dashboard.mcp.tools import TOOLS, TOOLS_BY_NAME, call_tool, list_tools_payload
from dashboard.models import AuditLog, Session

_TOOL_NAME_RE = re.compile(r"^[a-z0-9_]{1,64}$")


class _RecordingClient:
    def __init__(self, reply=None, exc: Exception | None = None):
        self.calls: list[tuple[str, dict, str, float]] = []
        self.reply = reply if reply is not None else {"ok": True}
        self.exc = exc

    def call(self, action: str, body: dict | None = None, *, actor: str, timeout_s: float = 10.0):
        self.calls.append((action, dict(body or {}), actor, timeout_s))
        if self.exc is not None:
            raise self.exc
        if callable(self.reply):
            return self.reply(action, body or {})
        return self.reply


class McpToolsCatalogTests(TestCase):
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
        self.session_auth = McpAuthContext(
            mode="session",
            session=self.s1,
            actor=f"mcp:session-{self.s1.pk}",
            ip="10.0.0.1",
        )
        self.key_auth = McpAuthContext(
            mode="access_key",
            session=None,
            actor="mcp:access-key",
            ip="10.0.0.9",
        )

    def test_catalog_count_naming_annotations_and_1_to_1_facade_coverage(self) -> None:
        payload = list_tools_payload()
        self.assertEqual(len(TOOLS), 76)
        self.assertEqual(len(payload), 76)

        reads = [t for t in TOOLS if t.kind == "read"]
        writes = [t for t in TOOLS if t.kind == "write"]
        self.assertEqual(len(reads), 36)
        self.assertEqual(len(writes), 40)

        for spec in TOOLS:
            self.assertRegex(spec.name, _TOOL_NAME_RE)
            self.assertTrue(spec.description)
            self.assertEqual(spec.input_schema.get("type"), "object")
            self.assertIs(spec.input_schema.get("additionalProperties"), False)
            self.assertEqual(spec.annotations["readOnlyHint"], spec.kind == "read")

        # Every single one of the 69 facade control actions must have an exact 1:1 MCP tool
        facade_actions = {r.action for r in ROUTES}
        self.assertEqual(len(facade_actions), 69)
        rpc_actions_in_mcp = {t.rpc_action for t in TOOLS if t.rpc_action is not None}
        self.assertEqual(facade_actions, rpc_actions_in_mcp)

    def test_strict_schema_validation_rejects_unknown_keys_bool_as_int_and_bounds(self) -> None:
        with self.assertRaises(InvalidParamsError):
            call_tool("nonexistent_tool", {}, auth=self.session_auth)

        with self.assertRaises(InvalidParamsError):
            call_tool("status", {"unexpected": 1}, auth=self.session_auth)

        # Boolean must NOT pass integer validation
        with self.assertRaises(InvalidParamsError):
            call_tool("events_list", {"limit": True}, auth=self.session_auth)

        # Out-of-range limit and enum check
        with self.assertRaises(InvalidParamsError):
            call_tool("events_list", {"limit": 999}, auth=self.session_auth)

        with self.assertRaises(InvalidParamsError):
            call_tool("pause_set", {"level": "freeze"}, auth=self.session_auth)

    def test_zero_pricing_preserved_and_rpc_arguments_forwarded(self) -> None:
        fake = _RecordingClient({"provider_id": "openrouter", "model_id": "deepseek/deepseek-r1"})
        with patch("dashboard.mcp.tools.get_control_client", return_value=fake):
            res = call_tool(
                "providers_upsert_model",
                {
                    "provider_id": "openrouter",
                    "model_id": "deepseek/deepseek-r1",
                    "input_per_1m_usd": 0.0,
                    "output_per_1m_usd": 2.19,
                    "cache_hit_per_1m_usd": 0.0,
                },
                auth=self.session_auth,
            )
        self.assertFalse(res["isError"])
        action, body, actor, timeout_s = fake.calls[0]
        self.assertEqual(action, "providers.upsert_model")
        self.assertEqual(body["input_per_1m_usd"], 0.0)
        self.assertEqual(body["cache_hit_per_1m_usd"], 0.0)
        self.assertEqual(body["output_per_1m_usd"], 2.19)
        self.assertEqual(actor, f"mcp:session-{self.s1.pk}")
        self.assertEqual(timeout_s, 30.0)

    def test_secret_fields_redacted_in_audit_logs_and_queryable_via_audit_logs_list(self) -> None:
        fake = _RecordingClient({"ok": True})
        with patch("dashboard.mcp.tools.get_control_client", return_value=fake):
            call_tool(
                "accounts_create",
                {
                    "name": "zai-main",
                    "provider_id": "zai_sub",
                    "auth_method": "coding_plan_key",
                    "coding_plan_key": "zai-super-secret-plan-key",
                    "monitor_api_key": "zai-monitor-secret",
                },
                auth=self.key_auth,
            )
            call_tool(
                "github_create",
                {
                    "name": "gh-bot",
                    "github_id": "bot-user",
                    "token": "ghp_very_secret_pat_value",
                },
                auth=self.key_auth,
            )
            call_tool(
                "accounts_login_input",
                {"session_id": "sess_12345678", "text": "oauth-code-secret-999"},
                auth=self.session_auth,
            )
            call_tool(
                "config_patch",
                {"patch": {"max_parallel": 8}, "confirm": False, "reason": "scale up"},
                auth=self.session_auth,
            )

        serialized_logs = json.dumps(list(AuditLog.objects.values("method", "path", "status", "detail")))
        self.assertNotIn("zai-super-secret-plan-key", serialized_logs)
        self.assertNotIn("zai-monitor-secret", serialized_logs)
        self.assertNotIn("ghp_very_secret_pat_value", serialized_logs)
        self.assertNotIn("oauth-code-secret-999", serialized_logs)

        queried = call_tool("audit_logs_list", {"method": "MCP", "limit": 10}, auth=self.key_auth)
        self.assertFalse(queried["isError"])
        self.assertEqual(queried["structuredContent"]["total"], 4)

    def test_domain_error_returns_is_error_true_and_still_audits_write(self) -> None:
        fake = _RecordingClient(exc=ControlCallError(409, "illegal_state", "task is running"))
        with patch("dashboard.mcp.tools.get_control_client", return_value=fake):
            res = call_tool(
                "tasks_pin",
                {"task_id": "00000000-0000-0000-0000-000000000001", "profile_name": "prover-main"},
                auth=self.session_auth,
            )
        self.assertTrue(res["isError"])
        err_obj = json.loads(res["content"][0]["text"])
        self.assertEqual(err_obj["status"], 409)
        self.assertEqual(err_obj["error"], "illegal_state")
        log = AuditLog.objects.get(path="/mcp/tasks_pin")
        self.assertEqual(log.status, 409)
        self.assertEqual(log.method, "MCP")

    def test_artifacts_read_pdf_metadata_and_base64_resource_modes(self) -> None:
        pdf_raw = b"%PDF-1.5\n1 0 obj\n<<>>\nendobj\n%%EOF"
        b64 = base64.b64encode(pdf_raw).decode("ascii")
        expected_sha = hashlib.sha256(pdf_raw).hexdigest()
        fake = _RecordingClient({"b64": b64, "eof": True, "next_offset": len(pdf_raw)})

        with patch("dashboard.mcp.tools.get_control_client", return_value=fake):
            meta_only = call_tool(
                "artifacts_read_pdf",
                {"task_id": "00000000-0000-0000-0000-000000000001"},
                auth=self.session_auth,
            )
            with_blob = call_tool(
                "artifacts_read_pdf",
                {"task_id": "00000000-0000-0000-0000-000000000001", "include_base64": True},
                auth=self.session_auth,
            )

        self.assertFalse(meta_only["isError"])
        self.assertEqual(len(meta_only["content"]), 1)
        self.assertEqual(meta_only["structuredContent"]["sha256"], expected_sha)
        self.assertEqual(meta_only["structuredContent"]["size_bytes"], len(pdf_raw))

        self.assertFalse(with_blob["isError"])
        self.assertEqual(len(with_blob["content"]), 2)
        self.assertEqual(with_blob["content"][1]["type"], "resource")
        self.assertEqual(with_blob["content"][1]["resource"]["mimeType"], "application/pdf")
        self.assertEqual(with_blob["content"][1]["resource"]["blob"], b64)

    def test_local_auth_session_tools_under_session_and_access_key_modes(self) -> None:
        me_sess = call_tool("auth_me", {}, auth=self.session_auth)
        self.assertEqual(me_sess["structuredContent"]["auth_mode"], "session")
        self.assertEqual(me_sess["structuredContent"]["session_id"], self.s1.pk)

        me_key = call_tool("auth_me", {}, auth=self.key_auth)
        self.assertEqual(me_key["structuredContent"]["auth_mode"], "access_key")
        self.assertIsNone(me_key["structuredContent"]["session_id"])

        listed = call_tool("auth_sessions_list", {}, auth=self.key_auth)
        self.assertTrue(all(not item["is_current"] for item in listed["structuredContent"]["items"]))

        # Session mode revoke_others preserves s1 and revokes s2
        rev_other = call_tool("auth_sessions_revoke_others", {}, auth=self.session_auth)
        self.assertEqual(rev_other["structuredContent"]["revoked_count"], 1)
        self.s1.refresh_from_db()
        self.s2.refresh_from_db()
        self.assertFalse(self.s1.revoked)
        self.assertTrue(self.s2.revoked)

        # Access-key mode revoke_others revokes remaining active browser sessions (s1)
        rev_all = call_tool("auth_sessions_revoke_others", {}, auth=self.key_auth)
        self.assertEqual(rev_all["structuredContent"]["revoked_count"], 1)
        self.s1.refresh_from_db()
        self.assertTrue(self.s1.revoked)
