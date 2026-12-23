"""Unit tests for secrets loading, health endpoint, and dashboard landing page."""

from __future__ import annotations

import os
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings

from config.secrets import (
    resolve_allowed_hosts,
    resolve_csrf_trusted_origins,
    resolve_secret_key,
    resolve_service_url,
)


class SecretsResolutionTests(SimpleTestCase):
    """Tests for SK/sk.json resolution helpers."""

    def test_rejects_missing_or_placeholder_secret_in_production(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(resolve_secret_key({}, debug=False), "")
            self.assertEqual(
                resolve_secret_key(
                    {"Django_Secret_Key": "CHANGE_ME_GENERATE_WITH_PYTHON_SECRETS"},
                    debug=False,
                ),
                "",
            )

    def test_generates_ephemeral_secret_in_debug_mode(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            key = resolve_secret_key({}, debug=True)
            self.assertTrue(len(key) >= 20)

    def test_reads_secret_key_from_sk_dict(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            key = resolve_secret_key(
                {"Django_Secret_Key": "unit-test-secret-value-not-real"},
                debug=False,
            )
            self.assertEqual(key, "unit-test-secret-value-not-real")

    def test_env_overrides_sk_secret_key(self) -> None:
        with patch.dict(os.environ, {"DJANGO_SECRET_KEY": "env-secret-override"}, clear=True):
            key = resolve_secret_key({"Django_Secret_Key": "sk-secret"}, debug=False)
            self.assertEqual(key, "env-secret-override")

    def test_resolves_allowed_hosts_and_keeps_loopback(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            hosts = resolve_allowed_hosts({"allowed_hosts": ["dashboard.example.test"]})
            self.assertEqual(hosts, ["dashboard.example.test", "127.0.0.1", "localhost"])

    def test_resolves_csrf_trusted_origins(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            origins = resolve_csrf_trusted_origins(
                {"csrf_trusted_origins": ["https://dashboard.example.test"]}
            )
            self.assertEqual(origins, ["https://dashboard.example.test"])

    def test_resolves_service_url_and_ignores_placeholders(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(
                resolve_service_url(
                    {"pg_url": "postgresql://tlmc:CHANGE_ME@127.0.0.1:5432/tlmc"},
                    "pg_url",
                    "rsi_the_last_math_competition_postgres",
                ),
                "",
            )
            self.assertEqual(
                resolve_service_url(
                    {"pg_url": "postgresql://tlmc:tlmc@127.0.0.1:5432/tlmc"},
                    "pg_url",
                    "rsi_the_last_math_competition_postgres",
                ),
                "postgresql://tlmc:tlmc@127.0.0.1:5432/tlmc",
            )


class DashboardViewsTests(SimpleTestCase):
    """Tests for /healthz and / endpoints without external DB dependencies."""

    @override_settings(TLMC_PG_URL="", TLMC_REDIS_URL="")
    def test_healthz_returns_200_with_unconfigured_backends(self) -> None:
        response = self.client.get("/healthz")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["service"], "tlmc-autoresolver-dashboard-server")
        self.assertFalse(payload["postgres"]["configured"])
        self.assertFalse(payload["redis"]["configured"])

    @override_settings(
        TLMC_PG_URL="postgresql://tlmc:tlmc@127.0.0.1:5432/tlmc",
        TLMC_REDIS_URL="redis://127.0.0.1:6379/0",
    )
    def test_healthz_require_backends_returns_503_when_backend_down(self) -> None:
        with (
            patch(
                "dashboard.views.probe_postgres",
                return_value={
                    "configured": True,
                    "ok": False,
                    "schema_present": False,
                    "error_type": "OperationalError",
                },
            ),
            patch(
                "dashboard.views.probe_redis",
                return_value={"configured": True, "ok": True},
            ),
        ):
            res_default = self.client.get("/healthz")
            self.assertEqual(res_default.status_code, 200)

            res_strict = self.client.get("/healthz?require_backends=1")
            self.assertEqual(res_strict.status_code, 503)
            self.assertEqual(res_strict.json()["status"], "degraded")

    @override_settings(TLMC_PG_URL="", TLMC_REDIS_URL="")
    def test_index_renders_status_page(self) -> None:
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "TLMC AutoResolver Dashboard Server")
        self.assertContains(response, "/healthz")
        self.assertNotContains(response, "/admin/")

    def test_admin_endpoint_is_disabled(self) -> None:
        response = self.client.get("/admin/")
        self.assertEqual(response.status_code, 404)
