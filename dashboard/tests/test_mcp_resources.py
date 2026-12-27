"""Tests for read-only tlmc://* MCP resources and URI templates."""

from __future__ import annotations

import base64
import json
from unittest.mock import patch

from django.test import TestCase

from dashboard.control_client import ControlCallError
from dashboard.mcp.auth import McpAuthContext
from dashboard.mcp.resources import (
    list_resource_templates_payload,
    list_resources_payload,
    read_resource_payload,
)
from dashboard.mcp.schemas import InvalidParamsError
from dashboard.mcp.tools import McpDomainError


class _FakeResourceClient:
    def __init__(self, *, exc: Exception | None = None, pdf_reply: dict | None = None):
        self.calls: list[tuple[str, dict, str]] = []
        self.exc = exc
        self.pdf_reply = pdf_reply

    def call(self, action: str, body: dict | None = None, *, actor: str, timeout_s: float = 10.0):
        b = dict(body or {})
        self.calls.append((action, b, actor))
        if self.exc is not None:
            raise self.exc
        if action == "artifacts.read_text":
            return {"path": b["path"], "content": "theorem main : True := trivial\n"}
        if action == "artifacts.read_pdf_chunk":
            if self.pdf_reply is not None:
                return self.pdf_reply
            return {"b64": base64.b64encode(b"%PDF-1.5\n%%EOF").decode("ascii"), "eof": True}
        return {"action": action, "body": b}


class McpResourcesTests(TestCase):
    def setUp(self) -> None:
        self.auth = McpAuthContext(mode="access_key", session=None, actor="mcp:access-key", ip="127.0.0.1")

    def test_list_static_resources_and_templates(self) -> None:
        resources = list_resources_payload()
        templates = list_resource_templates_payload()
        self.assertEqual(
            [r["uri"] for r in resources],
            ["tlmc://status", "tlmc://quota", "tlmc://system/health", "tlmc://config"],
        )
        for item in resources:
            self.assertEqual(item["mimeType"], "application/json")
            self.assertTrue(item["name"])
            self.assertTrue(item["description"])

        self.assertEqual(
            [t["uriTemplate"] for t in templates],
            [
                "tlmc://problems/{id}",
                "tlmc://tasks/{id}",
                "tlmc://prs/{id}",
                "tlmc://tasks/{task_id}/artifacts/{path}",
                "tlmc://tasks/{task_id}/report.pdf",
            ],
        )

    def test_read_static_and_templated_resources(self) -> None:
        fake = _FakeResourceClient()
        tid = "00000000-0000-0000-0000-000000000042"
        with patch("dashboard.mcp.resources.get_control_client", return_value=fake):
            st = read_resource_payload("tlmc://status", auth=self.auth)
            quota = read_resource_payload("tlmc://quota", auth=self.auth)
            health = read_resource_payload("tlmc://system/health", auth=self.auth)
            cfg = read_resource_payload("tlmc://config", auth=self.auth)
            prob = read_resource_payload("tlmc://problems/20260300001", auth=self.auth)
            task = read_resource_payload(f"tlmc://tasks/{tid}", auth=self.auth)
            pr = read_resource_payload("tlmc://prs/18", auth=self.auth)
            lean = read_resource_payload(f"tlmc://tasks/{tid}/artifacts/submission/Main.lean", auth=self.auth)
            encoded_art = read_resource_payload(f"tlmc://tasks/{tid}/artifacts/submission%2Freport.tex", auth=self.auth)
            pdf = read_resource_payload(f"tlmc://tasks/{tid}/report.pdf", auth=self.auth)

        self.assertEqual(json.loads(st["contents"][0]["text"])["action"], "status")
        self.assertEqual(json.loads(quota["contents"][0]["text"])["action"], "quota")
        self.assertEqual(json.loads(health["contents"][0]["text"])["action"], "system.health")
        self.assertEqual(json.loads(cfg["contents"][0]["text"])["action"], "config.get")
        self.assertEqual(json.loads(prob["contents"][0]["text"])["body"], {"id": "20260300001"})
        self.assertEqual(json.loads(task["contents"][0]["text"])["body"], {"id": tid})
        self.assertEqual(json.loads(pr["contents"][0]["text"])["body"], {"id": 18})
        self.assertEqual(lean["contents"][0]["mimeType"], "text/plain")
        self.assertIn("theorem main", lean["contents"][0]["text"])
        self.assertEqual(encoded_art["contents"][0]["mimeType"], "text/plain")
        self.assertEqual(fake.calls[-2][1]["path"], "submission/report.tex")
        self.assertEqual(pdf["contents"][0]["mimeType"], "application/pdf")
        self.assertEqual(base64.b64decode(pdf["contents"][0]["blob"]), b"%PDF-1.5\n%%EOF")

    def test_invalid_resource_uri_raises_invalid_params(self) -> None:
        fake = _FakeResourceClient()
        with patch("dashboard.mcp.resources.get_control_client", return_value=fake):
            for bad_uri in (
                "http://example.com",
                "tlmc://unknown",
                "tlmc://prs/not-an-int",
                "tlmc://prs/0",
                "tlmc://tasks/not-a-uuid",
            ):
                with self.assertRaises(InvalidParamsError):
                    read_resource_payload(bad_uri, auth=self.auth)

    def test_control_unconfigured_and_domain_errors_raise_mcp_domain_error(self) -> None:
        tid = "00000000-0000-0000-0000-000000000042"
        with patch("dashboard.mcp.resources.get_control_client", return_value=None):
            with self.assertRaises(McpDomainError) as ctx:
                read_resource_payload("tlmc://status", auth=self.auth)
            self.assertEqual(ctx.exception.status, 503)
            self.assertEqual(ctx.exception.code, "control_not_configured")

            with self.assertRaises(McpDomainError) as pdf_ctx:
                read_resource_payload(f"tlmc://tasks/{tid}/report.pdf", auth=self.auth)
            self.assertEqual(pdf_ctx.exception.status, 503)

        failing = _FakeResourceClient(exc=ControlCallError(404, "not_found", "problem not found"))
        with patch("dashboard.mcp.resources.get_control_client", return_value=failing):
            with self.assertRaises(McpDomainError) as not_found:
                read_resource_payload("tlmc://problems/20260399999", auth=self.auth)
            self.assertEqual(not_found.exception.status, 404)
            self.assertEqual(not_found.exception.code, "not_found")

        bad_pdf = _FakeResourceClient(pdf_reply={"b64": "!!!not-base64!!!", "eof": True})
        with patch("dashboard.mcp.resources.get_control_client", return_value=bad_pdf):
            with self.assertRaises(McpDomainError) as bad_pdf_exc:
                read_resource_payload(f"tlmc://tasks/{tid}/report.pdf", auth=self.auth)
            self.assertEqual(bad_pdf_exc.exception.status, 502)
