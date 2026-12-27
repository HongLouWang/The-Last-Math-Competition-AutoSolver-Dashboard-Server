"""Read-only MCP resources and URI templates (`tlmc://*`) for Dashboard Server."""

from __future__ import annotations

import base64
import json
import re
from typing import Any
from urllib.parse import unquote

from dashboard.control_client import ControlCallError
from dashboard.facade import (
    READ_TIMEOUT_S,
    PdfAssemblyError,
    assemble_task_pdf_bytes,
    get_control_client,
)
from dashboard.mcp.auth import McpAuthContext
from dashboard.mcp.schemas import InvalidParamsError
from dashboard.mcp.tools import McpDomainError

_STATIC_RESOURCES: tuple[tuple[str, str, str, str], ...] = (
    ("tlmc://status", "Pipeline Status Overview", "Global pause levels, problem/task counts, and active workers.", "status"),
    ("tlmc://quota", "Managed Inference Quota & Spend Pool", "Account quota floors, active leases, and USD budgets.", "quota"),
    ("tlmc://system/health", "System Daemons & Redis Watermarks", "Liveness of all 7 daemons and Redis watermarks.", "system.health"),
    ("tlmc://config", "Active Static Configuration", "Current static config.json parameters.", "config.get"),
)

_STATIC_MAP: dict[str, str] = {uri: action for uri, _name, _desc, action in _STATIC_RESOURCES}

_RESOURCE_TEMPLATES: tuple[dict[str, str], ...] = (
    {
        "uriTemplate": "tlmc://problems/{id}",
        "name": "Conjecture Details & History",
        "description": "Statement, triage score, tasks, and rework state for an 11-digit conjecture ID.",
        "mimeType": "application/json",
    },
    {
        "uriTemplate": "tlmc://tasks/{id}",
        "name": "Task State, Rounds & Submissions",
        "description": "Full task lifecycle, rounds, deterministic checks, reviews, and PR status.",
        "mimeType": "application/json",
    },
    {
        "uriTemplate": "tlmc://prs/{id}",
        "name": "Pull Request & Rejection Feedback",
        "description": "Pull request details and rejection summaries by PR number.",
        "mimeType": "application/json",
    },
    {
        "uriTemplate": "tlmc://tasks/{task_id}/artifacts/{path}",
        "name": "Task Text Artifact",
        "description": "Text content of Main.lean, report.tex, result.json, or review JSON in task workspace.",
        "mimeType": "text/plain",
    },
    {
        "uriTemplate": "tlmc://tasks/{task_id}/report.pdf",
        "name": "Compiled Task LaTeX Report (report.pdf)",
        "description": "Binary application/pdf report assembled from the task workspace.",
        "mimeType": "application/pdf",
    },
)

_PROBLEM_RE = re.compile(r"^tlmc://problems/(?P<id>[A-Za-z0-9_-]{1,11})$")
_TASK_RE = re.compile(r"^tlmc://tasks/(?P<id>[0-9a-fA-F-]{36})$")
_PR_RE = re.compile(r"^tlmc://prs/(?P<id>[1-9]\d*)$")
_TASK_PDF_RE = re.compile(r"^tlmc://tasks/(?P<task_id>[0-9a-fA-F-]{36})/report\.pdf$")
_TASK_ARTIFACT_RE = re.compile(r"^tlmc://tasks/(?P<task_id>[0-9a-fA-F-]{36})/artifacts/(?P<path>.+)$")


def list_resources_payload() -> list[dict[str, Any]]:
    return [
        {
            "uri": uri,
            "name": name,
            "description": desc,
            "mimeType": "application/json",
        }
        for uri, name, desc, _action in _STATIC_RESOURCES
    ]


def list_resource_templates_payload() -> list[dict[str, Any]]:
    return [dict(item) for item in _RESOURCE_TEMPLATES]


def _rpc_read(action: str, body: dict[str, Any], actor: str) -> Any:
    client = get_control_client()
    if client is None:
        raise McpDomainError(503, "control_not_configured", "control channel not configured")
    try:
        return client.call(action, body, actor=actor, timeout_s=READ_TIMEOUT_S)
    except ControlCallError as exc:
        raise McpDomainError(exc.status, exc.code, exc.detail) from exc


def read_resource_payload(uri: str, *, auth: McpAuthContext) -> dict[str, Any]:
    if not isinstance(uri, str) or not uri.startswith("tlmc://"):
        raise InvalidParamsError(f"unsupported resource URI: {uri!r}")

    if uri in _STATIC_MAP:
        data = _rpc_read(_STATIC_MAP[uri], {}, auth.actor)
        return {
            "contents": [
                {
                    "uri": uri,
                    "mimeType": "application/json",
                    "text": json.dumps(data, ensure_ascii=False, indent=2),
                }
            ]
        }

    if m := _PROBLEM_RE.match(uri):
        data = _rpc_read("problems.get", {"id": m.group("id")}, auth.actor)
        return {
            "contents": [
                {"uri": uri, "mimeType": "application/json", "text": json.dumps(data, ensure_ascii=False, indent=2)}
            ]
        }

    if m := _TASK_RE.match(uri):
        data = _rpc_read("tasks.get", {"id": m.group("id")}, auth.actor)
        return {
            "contents": [
                {"uri": uri, "mimeType": "application/json", "text": json.dumps(data, ensure_ascii=False, indent=2)}
            ]
        }

    if m := _PR_RE.match(uri):
        data = _rpc_read("prs.get", {"id": int(m.group("id"))}, auth.actor)
        return {
            "contents": [
                {"uri": uri, "mimeType": "application/json", "text": json.dumps(data, ensure_ascii=False, indent=2)}
            ]
        }

    if m := _TASK_PDF_RE.match(uri):
        client = get_control_client()
        if client is None:
            raise McpDomainError(503, "control_not_configured", "control channel not configured")
        try:
            pdf_bytes = assemble_task_pdf_bytes(
                client,
                task_id=m.group("task_id"),
                source="workspace",
                actor=auth.actor,
            )
        except (ControlCallError, PdfAssemblyError) as exc:
            raise McpDomainError(exc.status, exc.code, exc.detail) from exc
        return {
            "contents": [
                {
                    "uri": uri,
                    "mimeType": "application/pdf",
                    "blob": base64.b64encode(pdf_bytes).decode("ascii"),
                }
            ]
        }

    if m := _TASK_ARTIFACT_RE.match(uri):
        rel_path = unquote(m.group("path"))
        data = _rpc_read(
            "artifacts.read_text",
            {"task_id": m.group("task_id"), "path": rel_path, "source": "workspace"},
            auth.actor,
        )
        text = data.get("content", "") if isinstance(data, dict) else json.dumps(data, ensure_ascii=False)
        return {
            "contents": [
                {
                    "uri": uri,
                    "mimeType": "text/plain",
                    "text": text,
                }
            ]
        }

    raise InvalidParamsError(f"unknown resource URI: {uri!r}")
