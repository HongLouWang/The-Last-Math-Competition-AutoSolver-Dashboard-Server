"""Tests for Stage 2 /api/v1/* facade routes, coercion, validation, and PDF chunk streaming."""

from __future__ import annotations

import base64
import json
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from dashboard.auth import new_token, token_digest
from dashboard.control_client import ControlCallError
from dashboard.models import AuditLog, Session


class _SeqPdfClient:
    def __init__(self, payload: bytes = b""):
        self.payload = payload
        self.calls: list[tuple[str, dict, str, float]] = []

    def call(self, action: str, body: dict | None = None, *, actor: str, timeout_s: float = 10.0):
        b = dict(body or {})
        self.calls.append((action, b, actor, timeout_s))
        if action == "artifacts.read_pdf_chunk":
            off = int(b.get("offset", 0))
            chunk_size = int(b.get("chunk_bytes", 524288))
            part = self.payload[off : off + chunk_size]
            nxt = off + len(part)
            eof = nxt >= len(self.payload)
            return {
                "task_id": b["task_id"],
                "source": b.get("source", "workspace"),
                "path": "submission/report.pdf",
                "total_bytes": len(self.payload),
                "sha256": "a" * 64,
                "offset": off,
                "next_offset": None if eof else nxt,
                "eof": eof,
                "b64": base64.b64encode(part).decode("ascii"),
            }
        return {"ok": True}


class _CustomStubClient:
    def __init__(self, handler):
        self.handler = handler
        self.calls: list[tuple[str, dict]] = []

    def call(self, action: str, body: dict | None = None, *, actor: str, timeout_s: float = 10.0):
        b = dict(body or {})
        self.calls.append((action, b))
        return self.handler(action, b, len(self.calls))


class FacadeV2Tests(TestCase):
    def setUp(self) -> None:
        self.raw_token = new_token()
        now = timezone.now()
        self.session = Session.objects.create(
            token_digest=token_digest(self.raw_token),
            last_seen_at=now,
            expires_at=now + timedelta(days=10),
        )
        self.auth = {"HTTP_AUTHORIZATION": f"Bearer {self.raw_token}"}
        self.tid = "00000000-0000-0000-0000-000000000001"

    def test_stage2_read_and_write_routes(self) -> None:
        fake = _SeqPdfClient()
        with patch("dashboard.facade.get_control_client", return_value=fake):
            self.assertEqual(self.client.get("/api/v1/system/health", **self.auth).status_code, 200)
            self.assertEqual(self.client.get("/api/v1/sync-runs?limit=25&offset=5", **self.auth).status_code, 200)
            self.assertEqual(self.client.get("/api/v1/accounts?provider=zcode", **self.auth).status_code, 200)
            self.assertEqual(
                self.client.get("/api/v1/accounts/glm_1.a-b?snapshots_limit=48", **self.auth).status_code, 200
            )
            self.assertEqual(
                self.client.post(
                    "/api/v1/accounts/glm-1/enable",
                    data="",
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                200,
            )
            self.assertEqual(
                self.client.post(
                    "/api/v1/accounts/glm-1/disable",
                    data=json.dumps({"reason": "maintenance"}),
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                200,
            )
            self.assertEqual(
                self.client.post(
                    "/api/v1/accounts/glm-1/refresh",
                    data="",
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                200,
            )
            self.assertEqual(
                self.client.put(
                    "/api/v1/accounts/glm-1/limits",
                    data=json.dumps({"priority": 5, "max_concurrent": 3}),
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                200,
            )
            self.assertEqual(
                self.client.post(
                    "/api/v1/tasks/sync-policy",
                    data="{}",
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                200,
            )
            self.assertEqual(
                self.client.post(
                    f"/api/v1/tasks/{self.tid}/resume",
                    data="{}",
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                200,
            )
            self.assertEqual(
                self.client.post(
                    f"/api/v1/tasks/{self.tid}/rebind-account",
                    data=json.dumps({"account": "codex-1"}),
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                200,
            )
            self.assertEqual(
                self.client.get("/api/v1/problems/00000000001/unprovable-report", **self.auth).status_code, 200
            )
            self.assertEqual(
                self.client.get(f"/api/v1/tasks/{self.tid}/artifacts?source=round-1", **self.auth).status_code, 200
            )
            self.assertEqual(
                self.client.get(
                    f"/api/v1/tasks/{self.tid}/artifacts/text?path=submission/lean/Main.lean", **self.auth
                ).status_code,
                200,
            )
            self.assertEqual(
                self.client.get(f"/api/v1/ctx/runs?task_id={self.tid}&limit=10", **self.auth).status_code, 200
            )
            self.assertEqual(
                self.client.get("/api/v1/ctx/runs/42/steps?kind=thinking&limit=50&offset=0", **self.auth).status_code,
                200,
            )
            self.assertEqual(self.client.get("/api/v1/ctx/search?q=Schur&limit=30", **self.auth).status_code, 200)

        recorded = [(a, b) for a, b, _, _ in fake.calls]
        self.assertEqual(
            recorded,
            [
                ("system.health", {}),
                ("sync_runs.list", {"limit": 25, "offset": 5}),
                ("accounts.list", {"provider": "zcode"}),
                ("accounts.get", {"name": "glm_1.a-b", "snapshots_limit": 48}),
                ("accounts.enable", {"name": "glm-1"}),
                ("accounts.disable", {"name": "glm-1", "reason": "maintenance"}),
                ("accounts.refresh", {"name": "glm-1"}),
                ("accounts.set_limits", {"name": "glm-1", "priority": 5, "max_concurrent": 3}),
                ("tasks.sync_policy", {}),
                ("tasks.resume", {"task_id": self.tid}),
                ("tasks.rebind_account", {"task_id": self.tid, "account": "codex-1"}),
                ("problems.unprovable_report", {"id": "00000000001"}),
                ("artifacts.list", {"task_id": self.tid, "source": "round-1"}),
                ("artifacts.read_text", {"task_id": self.tid, "path": "submission/lean/Main.lean"}),
                ("ctx.runs", {"task_id": self.tid, "limit": 10}),
                ("ctx.steps", {"run_id": 42, "kind": "thinking", "limit": 50, "offset": 0}),
                ("ctx.search", {"q": "Schur", "limit": 30}),
            ],
        )
        self.assertIsInstance(recorded[15][1]["run_id"], int)
        self.assertTrue(AuditLog.objects.filter(path="/api/v1/tasks/sync-policy").exists())
        self.assertTrue(AuditLog.objects.filter(path=f"/api/v1/tasks/{self.tid}/resume").exists())
        self.assertTrue(AuditLog.objects.filter(path=f"/api/v1/tasks/{self.tid}/rebind-account").exists())
        self.assertTrue(AuditLog.objects.filter(path="/api/v1/accounts/glm-1/limits").exists())

    def test_bool_and_int_query_coercion(self) -> None:
        fake = _SeqPdfClient()
        with patch("dashboard.facade.get_control_client", return_value=fake):
            self.assertEqual(self.client.get("/api/v1/prs?has_rejection=true", **self.auth).status_code, 200)
            self.assertEqual(self.client.get("/api/v1/prs?has_rejection=1", **self.auth).status_code, 200)
            self.assertEqual(self.client.get("/api/v1/prs?has_rejection=false", **self.auth).status_code, 200)
            self.assertEqual(self.client.get("/api/v1/prs?has_rejection=0", **self.auth).status_code, 200)
            bad_bool = self.client.get("/api/v1/prs?has_rejection=maybe", **self.auth)
            bad_int = self.client.get("/api/v1/accounts/glm-1?snapshots_limit=abc", **self.auth)

        self.assertEqual(bad_bool.status_code, 400)
        self.assertEqual(bad_int.status_code, 400)
        self.assertEqual(
            [(a, b) for a, b, _, _ in fake.calls],
            [
                ("prs.list", {"has_rejection": True}),
                ("prs.list", {"has_rejection": True}),
                ("prs.list", {"has_rejection": False}),
                ("prs.list", {"has_rejection": False}),
            ],
        )

    def test_account_name_validation_and_method_checks(self) -> None:
        fake = _SeqPdfClient()
        too_long = "a" * 65
        with patch("dashboard.facade.get_control_client", return_value=fake):
            self.assertEqual(self.client.get(f"/api/v1/accounts/{too_long}", **self.auth).status_code, 404)
            self.assertEqual(self.client.get("/api/v1/accounts/bad$name", **self.auth).status_code, 404)
            self.assertEqual(self.client.get("/api/v1/accounts/bad name", **self.auth).status_code, 404)
            self.assertEqual(self.client.put("/api/v1/accounts/glm-1", **self.auth).status_code, 405)
            self.assertEqual(self.client.get("/api/v1/accounts/glm-1/enable", **self.auth).status_code, 405)
        self.assertEqual(fake.calls, [])

    def test_delete_account_allows_empty_body_and_writes_audit_log(self) -> None:
        fake = _SeqPdfClient()
        with patch("dashboard.facade.get_control_client", return_value=fake):
            r_empty = self.client.delete("/api/v1/accounts/glm-1", **self.auth)
            r_body = self.client.delete(
                "/api/v1/accounts/glm-2",
                data=json.dumps({"force": True}),
                content_type="application/json",
                **self.auth,
            )
        self.assertEqual(r_empty.status_code, 200)
        self.assertEqual(r_body.status_code, 200)
        self.assertEqual(
            [(a, b) for a, b, _, _ in fake.calls],
            [
                ("accounts.remove", {"name": "glm-1"}),
                ("accounts.remove", {"name": "glm-2", "force": True}),
            ],
        )
        log = AuditLog.objects.filter(path="/api/v1/accounts/glm-1", method="DELETE").get()
        self.assertEqual(log.status, 200)
        self.assertEqual(log.detail, {"action": "accounts.remove", "body": {"name": "glm-1"}})

    def test_pdf_endpoint_reassembles_chunks_with_headers(self) -> None:
        pdf_bytes = b"%PDF-1.4\n" + (b"Z" * 600_000) + b"\n%%EOF"
        fake = _SeqPdfClient(pdf_bytes)
        with patch("dashboard.facade.get_control_client", return_value=fake):
            resp = self.client.get(f"/api/v1/tasks/{self.tid}/artifacts/pdf?source=round-2", **self.auth)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Content-Type"], "application/pdf")
        self.assertEqual(resp["Cache-Control"], "no-store")
        self.assertEqual(resp["Content-Disposition"], 'inline; filename="report.pdf"')
        self.assertEqual(resp.content, pdf_bytes)
        self.assertEqual(len(fake.calls), 2)
        self.assertEqual(
            fake.calls[0][1],
            {"task_id": self.tid, "source": "round-2", "offset": 0, "chunk_bytes": 524288},
        )
        self.assertEqual(
            fake.calls[1][1],
            {"task_id": self.tid, "source": "round-2", "offset": 524288, "chunk_bytes": 524288},
        )

    def test_pdf_endpoint_method_and_missing_pdf_404(self) -> None:
        def _raise_404(action, body, idx):
            raise ControlCallError(404, "not_found", "report.pdf not found")

        fake = _CustomStubClient(_raise_404)
        with patch("dashboard.facade.get_control_client", return_value=fake):
            bad_method = self.client.post(f"/api/v1/tasks/{self.tid}/artifacts/pdf", **self.auth)
            missing = self.client.get(f"/api/v1/tasks/{self.tid}/artifacts/pdf", **self.auth)
        self.assertEqual(bad_method.status_code, 405)
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.json()["error"], "not_found")
        self.assertEqual(fake.calls[0][1]["source"], "workspace")

    def test_pdf_endpoint_empty_and_max_chunk_guards(self) -> None:
        # 1. Empty chunk with eof=False
        empty_non_eof = _CustomStubClient(
            lambda _a, _b, _i: {"b64": "", "eof": False, "next_offset": 0}
        )
        with patch("dashboard.facade.get_control_client", return_value=empty_non_eof):
            r1 = self.client.get(f"/api/v1/tasks/{self.tid}/artifacts/pdf", **self.auth)
        self.assertEqual(r1.status_code, 502)
        self.assertEqual(len(empty_non_eof.calls), 1)

        # 2. Empty PDF (eof=True with zero bytes)
        empty_pdf = _CustomStubClient(
            lambda _a, _b, _i: {"b64": "", "eof": True, "next_offset": None}
        )
        with patch("dashboard.facade.get_control_client", return_value=empty_pdf):
            r2 = self.client.get(f"/api/v1/tasks/{self.tid}/artifacts/pdf", **self.auth)
        self.assertEqual(r2.status_code, 502)

        # 3. Exceeding 40 chunks without eof
        small_chunk = base64.b64encode(b"A").decode("ascii")
        too_many_chunks = _CustomStubClient(
            lambda _a, b, _i: {"b64": small_chunk, "eof": False, "next_offset": b["offset"] + 1}
        )
        with patch("dashboard.facade.get_control_client", return_value=too_many_chunks):
            r3 = self.client.get(f"/api/v1/tasks/{self.tid}/artifacts/pdf", **self.auth)
        self.assertEqual(r3.status_code, 502)
        self.assertEqual(len(too_many_chunks.calls), 40)

        # 4. Exceeding 20 MiB total size
        oversize_chunk = base64.b64encode(b"B" * 600_000).decode("ascii")
        too_big = _CustomStubClient(
            lambda _a, b, _i: {"b64": oversize_chunk, "eof": False, "next_offset": b["offset"] + 600_000}
        )
        with patch("dashboard.facade.get_control_client", return_value=too_big):
            r4 = self.client.get(f"/api/v1/tasks/{self.tid}/artifacts/pdf", **self.auth)
        self.assertEqual(r4.status_code, 502)
        self.assertLess(len(too_big.calls), 40)

    def test_account_onboarding_routes_and_audit_secret_redaction(self) -> None:
        fake = _SeqPdfClient()
        sid = "sess1234abcd"
        with patch("dashboard.facade.get_control_client", return_value=fake):
            self.assertEqual(
                self.client.post(
                    "/api/v1/accounts",
                    data=json.dumps(
                        {
                            "name": "codex-1",
                            "provider": "codex",
                            "api_key": "sk-super-secret",
                            "oauth_token": "oauth-secret",
                        }
                    ),
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                200,
            )
            self.assertEqual(
                self.client.post(
                    "/api/v1/accounts/import-ambient",
                    data=json.dumps({"prefix": "ambient", "overwrite": True}),
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                200,
            )
            self.assertEqual(
                self.client.post(
                    "/api/v1/accounts/refresh-all",
                    data="{}",
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                200,
            )
            self.assertEqual(
                self.client.post(
                    "/api/v1/accounts/login/start",
                    data=json.dumps({"name": "z-1", "provider": "zcode", "zai_api_key": "zai-secret-1"}),
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                200,
            )
            self.assertEqual(
                self.client.get(f"/api/v1/accounts/login/{sid}", **self.auth).status_code,
                200,
            )
            self.assertEqual(
                self.client.post(
                    f"/api/v1/accounts/login/{sid}/input",
                    data=json.dumps({"text": "auth-code-secret"}),
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                200,
            )
            self.assertEqual(
                self.client.post(
                    f"/api/v1/accounts/login/{sid}/cancel",
                    data="{}",
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                200,
            )

        self.assertEqual(
            [(a, b) for a, b, _, _ in fake.calls],
            [
                (
                    "accounts.create",
                    {
                        "name": "codex-1",
                        "provider": "codex",
                        "api_key": "sk-super-secret",
                        "oauth_token": "oauth-secret",
                    },
                ),
                ("accounts.import_ambient", {"prefix": "ambient", "overwrite": True}),
                ("accounts.refresh_all", {}),
                ("accounts.login.start", {"name": "z-1", "provider": "zcode", "zai_api_key": "zai-secret-1"}),
                ("accounts.login.status", {"session_id": sid}),
                ("accounts.login.input", {"session_id": sid, "text": "auth-code-secret"}),
                ("accounts.login.cancel", {"session_id": sid}),
            ],
        )

        # Ensure secrets are redacted in AuditLog
        create_log = AuditLog.objects.filter(path="/api/v1/accounts", method="POST").get()
        self.assertEqual(create_log.detail["body"]["api_key"], "[REDACTED]")
        self.assertEqual(create_log.detail["body"]["oauth_token"], "[REDACTED]")

        start_log = AuditLog.objects.filter(path="/api/v1/accounts/login/start", method="POST").get()
        self.assertEqual(start_log.detail["body"]["zai_api_key"], "[REDACTED]")

        input_log = AuditLog.objects.filter(path=f"/api/v1/accounts/login/{sid}/input", method="POST").get()
        self.assertEqual(input_log.detail["body"]["text"], "[REDACTED]")

        all_audit = json.dumps(list(AuditLog.objects.values_list("detail", flat=True)))
        for secret in ("sk-super-secret", "oauth-secret", "zai-secret-1", "auth-code-secret"):
            self.assertNotIn(secret, all_audit)

    def test_decoupled_open_provider_account_and_agent_profiles_audit(self) -> None:
        fake = _SeqPdfClient()
        with patch("dashboard.facade.get_control_client", return_value=fake):
            r1 = self.client.post(
                "/api/v1/accounts",
                data=json.dumps(
                    {
                        "name": "ds-prod",
                        "provider": "openai_compat",
                        "api_key": "sk-deepseek-secret-999",
                        "base_url": "https://api.deepseek.com/v1",
                        "wire_api": "chat_completions",
                        "models": ["deepseek-reasoner"],
                    }
                ),
                content_type="application/json",
                **self.auth,
            )
            r2 = self.client.put(
                "/api/v1/config",
                data=json.dumps(
                    {
                        "patch": {
                            "agent_profiles.zcode-ds": {
                                "coding_agent": "zcode",
                                "account_provider": "openai_compat",
                                "model": "deepseek-reasoner",
                                "thinking_effort": "max",
                            },
                            "prover.profile": "zcode-ds",
                        }
                    }
                ),
                content_type="application/json",
                **self.auth,
            )
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)

        acct_log = AuditLog.objects.filter(path="/api/v1/accounts", method="POST").order_by("-id").first()
        self.assertIsNotNone(acct_log)
        self.assertEqual(acct_log.detail["body"]["api_key"], "[REDACTED]")
        self.assertEqual(acct_log.detail["body"]["base_url"], "https://api.deepseek.com/v1")
        self.assertEqual(acct_log.detail["body"]["models"], ["deepseek-reasoner"])

        cfg_log = AuditLog.objects.filter(path="/api/v1/config", method="PUT").order_by("-id").first()
        self.assertIsNotNone(cfg_log)
        self.assertEqual(cfg_log.detail["keys"], ["agent_profiles.zcode-ds", "prover.profile"])
