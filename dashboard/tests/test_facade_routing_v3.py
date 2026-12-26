"""Tests for unified AI routing v3 /api/v1/* facade routes, DELETE query merging, and secret redaction."""

from __future__ import annotations

import json
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from dashboard.auth import new_token, token_digest
from dashboard.models import AuditLog, Session


class _RecordingControlClient:
    def __init__(self, response=None):
        self.calls: list[tuple[str, dict, str, float]] = []
        self.response = response if response is not None else {"ok": True}

    def call(self, action: str, body: dict | None = None, *, actor: str, timeout_s: float = 10.0):
        self.calls.append((action, dict(body or {}), actor, timeout_s))
        return self.response


class FacadeRoutingV3Tests(TestCase):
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

    def test_provider_models_put_and_slashed_model_id_delete(self) -> None:
        fake = _RecordingControlClient()
        pricing_payload = {
            "model_id": "deepseek/deepseek-r1",
            "input_per_1m_usd": 0.55,
            "output_per_1m_usd": 2.19,
            "cache_hit_per_1m_usd": 0.14,
            "cache_miss_per_1m_usd": None,
            "cache_write_30m_per_1m_usd": 0.0,
            "cache_write_12h_per_1m_usd": 0.55,
        }
        with patch("dashboard.facade.get_control_client", return_value=fake):
            r_put = self.client.put(
                "/api/v1/providers/openrouter/models",
                data=json.dumps(pricing_payload),
                content_type="application/json",
                **self.auth,
            )
            r_del_qs = self.client.delete(
                "/api/v1/providers/openrouter/models?model_id=deepseek%2Fdeepseek-r1",
                **self.auth,
            )
            r_del_body = self.client.delete(
                "/api/v1/providers/openrouter/models",
                data=json.dumps({"model_id": "anthropic/claude-3.7-sonnet"}),
                content_type="application/json",
                **self.auth,
            )

        self.assertEqual(r_put.status_code, 200)
        self.assertEqual(r_del_qs.status_code, 200)
        self.assertEqual(r_del_body.status_code, 200)
        self.assertEqual(
            [(a, b) for a, b, _, _ in fake.calls],
            [
                ("providers.upsert_model", {"provider_id": "openrouter", **pricing_payload}),
                ("providers.delete_model", {"provider_id": "openrouter", "model_id": "deepseek/deepseek-r1"}),
                ("providers.delete_model", {"provider_id": "openrouter", "model_id": "anthropic/claude-3.7-sonnet"}),
            ],
        )

    def test_routing_providers_profiles_roles_github_and_task_pin_routes(self) -> None:
        fake = _RecordingControlClient()
        with patch("dashboard.facade.get_control_client", return_value=fake):
            # Routing
            self.assertEqual(self.client.get("/api/v1/routing/capabilities", **self.auth).status_code, 200)
            self.assertEqual(self.client.get("/api/v1/routing/revisions?limit=20&offset=5", **self.auth).status_code, 200)
            self.assertEqual(
                self.client.post("/api/v1/routing/export", data="{}", content_type="application/json", **self.auth).status_code,
                200,
            )
            self.assertEqual(
                self.client.post(
                    "/api/v1/routing/import",
                    data=json.dumps({"bundle": {"version": 3}, "overwrite": True}),
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                200,
            )

            # Providers
            self.assertEqual(self.client.get("/api/v1/providers", **self.auth).status_code, 200)
            self.assertEqual(
                self.client.post(
                    "/api/v1/providers",
                    data=json.dumps({"id": "openrouter", "display_name": "OpenRouter", "protocol": "openai_chat"}),
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                200,
            )
            self.assertEqual(
                self.client.put(
                    "/api/v1/providers/openrouter",
                    data=json.dumps({"enabled": False}),
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                200,
            )
            self.assertEqual(
                self.client.post(
                    "/api/v1/providers/openrouter/discover-models",
                    data=json.dumps({"save": True}),
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                200,
            )
            self.assertEqual(self.client.delete("/api/v1/providers/openrouter", **self.auth).status_code, 200)

            # Accounts update (replacing /limits)
            self.assertEqual(
                self.client.put(
                    "/api/v1/accounts/zai-plan-1",
                    data=json.dumps({"priority": 10, "max_concurrent": 4}),
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                200,
            )

            # Profiles
            self.assertEqual(self.client.get("/api/v1/profiles", **self.auth).status_code, 200)
            self.assertEqual(
                self.client.post(
                    "/api/v1/profiles",
                    data=json.dumps({"name": "ds-prover", "coding_agent": "opencode", "provider_id": "deepseek"}),
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                200,
            )
            self.assertEqual(
                self.client.put(
                    "/api/v1/profiles/ds-prover",
                    data=json.dumps({"thinking_effort": "max"}),
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                200,
            )
            self.assertEqual(self.client.delete("/api/v1/profiles/ds-prover", **self.auth).status_code, 200)

            # Roles
            self.assertEqual(self.client.get("/api/v1/roles", **self.auth).status_code, 200)
            self.assertEqual(
                self.client.put(
                    "/api/v1/roles/prover",
                    data=json.dumps({"steps": ["ds-prover"], "selection_policy": "most_headroom"}),
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                200,
            )

            # GitHub accounts
            self.assertEqual(self.client.get("/api/v1/github-accounts", **self.auth).status_code, 200)
            self.assertEqual(
                self.client.post(
                    "/api/v1/github-accounts",
                    data=json.dumps({"name": "gh-main", "github_id": "alice", "token": "tok-test"}),
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                200,
            )
            self.assertEqual(
                self.client.post(
                    "/api/v1/github-accounts/test",
                    data=json.dumps({"name": "gh-main"}),
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                200,
            )
            self.assertEqual(
                self.client.put(
                    "/api/v1/github-accounts/gh-main",
                    data=json.dumps({"can_submit": False}),
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                200,
            )
            self.assertEqual(
                self.client.post("/api/v1/github-accounts/gh-main/enable", data="{}", content_type="application/json", **self.auth).status_code,
                200,
            )
            self.assertEqual(
                self.client.post("/api/v1/github-accounts/gh-main/disable", data="{}", content_type="application/json", **self.auth).status_code,
                200,
            )
            self.assertEqual(self.client.delete("/api/v1/github-accounts/gh-main", **self.auth).status_code, 200)

            # Task pin / unpin
            self.assertEqual(
                self.client.post(
                    f"/api/v1/tasks/{self.tid}/pin",
                    data=json.dumps({"profile_name": "ds-prover", "account_name": "zai-plan-1"}),
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                200,
            )
            self.assertEqual(
                self.client.post(
                    f"/api/v1/tasks/{self.tid}/unpin",
                    data="{}",
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                200,
            )

        self.assertEqual(
            [(a, b) for a, b, _, _ in fake.calls],
            [
                ("routing.capabilities", {}),
                ("routing.revisions", {"limit": 20, "offset": 5}),
                ("routing.export", {}),
                ("routing.import", {"bundle": {"version": 3}, "overwrite": True}),
                ("providers.list", {}),
                ("providers.create", {"id": "openrouter", "display_name": "OpenRouter", "protocol": "openai_chat"}),
                ("providers.update", {"id": "openrouter", "enabled": False}),
                ("providers.discover_models", {"provider_id": "openrouter", "save": True}),
                ("providers.delete", {"id": "openrouter"}),
                ("accounts.update", {"name": "zai-plan-1", "priority": 10, "max_concurrent": 4}),
                ("profiles.list", {}),
                ("profiles.create", {"name": "ds-prover", "coding_agent": "opencode", "provider_id": "deepseek"}),
                ("profiles.update", {"name": "ds-prover", "thinking_effort": "max"}),
                ("profiles.delete", {"name": "ds-prover"}),
                ("roles.list", {}),
                ("roles.update", {"role": "prover", "steps": ["ds-prover"], "selection_policy": "most_headroom"}),
                ("github.list", {}),
                ("github.create", {"name": "gh-main", "github_id": "alice", "token": "tok-test"}),
                ("github.test", {"name": "gh-main"}),
                ("github.update", {"name": "gh-main", "can_submit": False}),
                ("github.enable", {"name": "gh-main"}),
                ("github.disable", {"name": "gh-main"}),
                ("github.remove", {"name": "gh-main"}),
                ("tasks.pin", {"task_id": self.tid, "profile_name": "ds-prover", "account_name": "zai-plan-1"}),
                ("tasks.unpin", {"task_id": self.tid}),
            ],
        )

    def test_retired_legacy_routes_and_invalid_params_return_404(self) -> None:
        fake = _RecordingControlClient()
        with patch("dashboard.facade.get_control_client", return_value=fake):
            self.assertEqual(
                self.client.post("/api/v1/tasks/sync-policy", data="{}", content_type="application/json", **self.auth).status_code,
                404,
            )
            self.assertEqual(
                self.client.post(
                    f"/api/v1/tasks/{self.tid}/rebind-account",
                    data=json.dumps({"account": "codex-1"}),
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                404,
            )
            self.assertEqual(
                self.client.put(
                    "/api/v1/accounts/glm-1/limits",
                    data=json.dumps({"priority": 5}),
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                404,
            )
            self.assertEqual(
                self.client.put(
                    "/api/v1/roles/unknown",
                    data=json.dumps({"steps": []}),
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                404,
            )
            self.assertEqual(
                self.client.put(
                    "/api/v1/providers/INVALID_UPPER",
                    data=json.dumps({"enabled": False}),
                    content_type="application/json",
                    **self.auth,
                ).status_code,
                404,
            )
        self.assertEqual(fake.calls, [])

    def test_audit_log_redacts_coding_plan_monitor_github_and_nested_secrets(self) -> None:
        fake = _RecordingControlClient()
        with patch("dashboard.facade.get_control_client", return_value=fake):
            r_acct = self.client.post(
                "/api/v1/accounts",
                data=json.dumps(
                    {
                        "name": "zai-plan-1",
                        "provider_id": "zai_sub",
                        "coding_plan_key": "zai-cp-secret-xyz",
                        "monitor_api_key": "zai-mon-secret-abc",
                    }
                ),
                content_type="application/json",
                **self.auth,
            )
            r_gh = self.client.post(
                "/api/v1/github-accounts",
                data=json.dumps(
                    {
                        "name": "gh-primary",
                        "github_id": "alice",
                        "token": "ghp_top_secret_pat",
                    }
                ),
                content_type="application/json",
                **self.auth,
            )
            r_nested = self.client.post(
                "/api/v1/routing/import",
                data=json.dumps(
                    {
                        "bundle": {
                            "nested": {"coding_plan_key": "nested-cp-secret"},
                            "items": [{"monitor_api_key": "nested-mon-secret", "token": "nested-gh-token"}],
                        }
                    }
                ),
                content_type="application/json",
                **self.auth,
            )

        self.assertEqual(r_acct.status_code, 200)
        self.assertEqual(r_gh.status_code, 200)
        self.assertEqual(r_nested.status_code, 200)

        acct_log = AuditLog.objects.filter(path="/api/v1/accounts", method="POST").latest("id")
        self.assertEqual(acct_log.detail["body"]["coding_plan_key"], "[REDACTED]")
        self.assertEqual(acct_log.detail["body"]["monitor_api_key"], "[REDACTED]")

        gh_log = AuditLog.objects.filter(path="/api/v1/github-accounts", method="POST").latest("id")
        self.assertEqual(gh_log.detail["body"]["token"], "[REDACTED]")

        nested_log = AuditLog.objects.filter(path="/api/v1/routing/import", method="POST").latest("id")
        self.assertEqual(nested_log.detail["body"]["bundle"]["nested"]["coding_plan_key"], "[REDACTED]")
        self.assertEqual(nested_log.detail["body"]["bundle"]["items"][0]["monitor_api_key"], "[REDACTED]")
        self.assertEqual(nested_log.detail["body"]["bundle"]["items"][0]["token"], "[REDACTED]")

        all_audit = json.dumps(list(AuditLog.objects.values_list("detail", flat=True)))
        for secret in (
            "zai-cp-secret-xyz",
            "zai-mon-secret-abc",
            "ghp_top_secret_pat",
            "nested-cp-secret",
            "nested-mon-secret",
            "nested-gh-token",
        ):
            self.assertNotIn(secret, all_audit)
