"""End-to-end Streamable HTTP transport tests for /mcp and /mcp/."""

from __future__ import annotations

import json
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from dashboard.auth import hash_key, new_token, token_digest
from dashboard.mcp.auth import clear_verified_key_cache
from dashboard.models import Session

KEY = "streamable-http-mcp-key"
KEY_HASH = hash_key(KEY)


class _FakeTransportClient:
    def call(self, action: str, body: dict | None = None, *, actor: str, timeout_s: float = 10.0):
        return {"action": action, "body": dict(body or {}), "actor": actor}


@override_settings(ACCESS_KEY_HASH=KEY_HASH)
class McpStreamableHttpTransportTests(TestCase):
    def setUp(self) -> None:
        clear_verified_key_cache()
        self.tok = new_token()
        now = timezone.now()
        self.sess = Session.objects.create(
            token_digest=token_digest(self.tok),
            last_seen_at=now,
            expires_at=now + timedelta(days=7),
        )
        self.auth_session = {"HTTP_AUTHORIZATION": f"Bearer {self.tok}"}
        self.auth_key = {"HTTP_AUTHORIZATION": f"Bearer {KEY}"}

    def tearDown(self) -> None:
        clear_verified_key_cache()

    def _post(self, payload, *, path: str = "/mcp", auth: dict | None = None):
        raw = payload if isinstance(payload, (bytes, str)) else json.dumps(payload)
        headers = self.auth_key if auth is None else auth
        return self.client.post(path, data=raw, content_type="application/json", **headers)

    def test_auth_required_and_stateless_405_on_get_and_delete(self) -> None:
        self.assertEqual(self.client.post("/mcp", data="{}", content_type="application/json").status_code, 401)
        self.assertEqual(self.client.get("/mcp").status_code, 401)

        get_resp = self.client.get("/mcp", **self.auth_key)
        self.assertEqual(get_resp.status_code, 405)
        self.assertIn("POST", get_resp["Allow"])

        del_resp = self.client.delete("/mcp/", **self.auth_session)
        self.assertEqual(del_resp.status_code, 405)

    def test_body_size_limit_413(self) -> None:
        big = "x" * (1024 * 1024 + 5)
        resp = self._post(big)
        self.assertEqual(resp.status_code, 413)

    def test_initialize_version_negotiation_and_trailing_slash_parity(self) -> None:
        r1 = self._post(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}},
            },
            path="/mcp",
        )
        self.assertEqual(r1.status_code, 200)
        body1 = r1.json()
        self.assertEqual(body1["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(body1["result"]["serverInfo"]["name"], "tlmc-dashboard-mcp")

        r2 = self._post(
            {
                "jsonrpc": "2.0",
                "id": "init-2",
                "method": "initialize",
                "params": {"protocolVersion": "2099-01-01"},
            },
            path="/mcp/",
        )
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json()["result"]["protocolVersion"], "2025-06-18")

    def test_notifications_return_202_empty_body(self) -> None:
        resp = self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual(resp.status_code, 202)
        self.assertEqual(resp.content, b"")

    def test_tools_list_tools_call_resources_and_batch_execution(self) -> None:
        fake = _FakeTransportClient()
        with patch("dashboard.mcp.tools.get_control_client", return_value=fake), patch(
            "dashboard.mcp.resources.get_control_client", return_value=fake
        ):
            batch = [
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 10, "method": "ping"},
                {"jsonrpc": "2.0", "id": 11, "method": "tools/list"},
                {
                    "jsonrpc": "2.0",
                    "id": 12,
                    "method": "tools/call",
                    "params": {"name": "problems_get", "arguments": {"id": "20260300001"}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 13,
                    "method": "resources/read",
                    "params": {"uri": "tlmc://status"},
                },
            ]
            resp = self._post(batch, auth=self.auth_session)

        self.assertEqual(resp.status_code, 200)
        items = resp.json()
        self.assertEqual(len(items), 4)  # notification produces no response entry
        self.assertEqual(items[0], {"jsonrpc": "2.0", "id": 10, "result": {}})
        self.assertEqual(len(items[1]["result"]["tools"]), 76)
        self.assertFalse(items[2]["result"]["isError"])
        self.assertEqual(items[2]["result"]["structuredContent"]["actor"], f"mcp:session-{self.sess.pk}")
        self.assertIn('"action": "status"', items[3]["result"]["contents"][0]["text"])

    def test_jsonrpc_error_codes_parse_invalid_method_and_params(self) -> None:
        parse_err = self._post("{broken-json")
        self.assertEqual(parse_err.status_code, 200)
        self.assertEqual(parse_err.json()["error"]["code"], -32700)

        empty_batch = self._post([])
        self.assertEqual(empty_batch.json()["error"]["code"], -32600)

        bad_ver = self._post({"jsonrpc": "1.0", "id": 1, "method": "ping"})
        self.assertEqual(bad_ver.json()["error"]["code"], -32600)

        no_method = self._post({"jsonrpc": "2.0", "id": 2, "method": "unknown/method"})
        self.assertEqual(no_method.json()["error"]["code"], -32601)

        bad_params = self._post(
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "pause_set", "arguments": {"level": "invalid"}}}
        )
        self.assertEqual(bad_params.json()["error"]["code"], -32602)
