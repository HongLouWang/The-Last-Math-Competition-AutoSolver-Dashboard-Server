"""Complete 77-tool 1:1 flat MCP catalog for TLMC AutoSolver Dashboard Server."""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from django.db.models import Q, TextField
from django.db.models.functions import Cast

from dashboard.control_client import ControlCallError
from dashboard.facade import (
    READ_TIMEOUT_S,
    WRITE_TIMEOUT_S,
    PdfAssemblyError,
    assemble_task_pdf_bytes,
    build_audit_detail,
    get_control_client,
)
from dashboard.mcp.auth import McpAuthContext
from dashboard.mcp.schemas import (
    InvalidParamsError,
    arr_prop,
    bool_prop,
    dict_prop,
    int_prop,
    num_prop,
    obj_schema,
    str_prop,
    validate_arguments,
)
from dashboard.models import AuditLog, Session
from dashboard.views import _collect_status

_CODING_AGENTS = ("zcode", "opencode", "mcode", "agy", "claudecode", "codex")
_STEP_KINDS = ("thinking", "text", "tool_call", "tool_result")
_REGIONS = ("cn", "global")
_AUTH_METHODS = ("cli_oauth", "coding_plan_key", "api_key")
_ROLES = ("triage", "prover", "reviewer", "rework")


class McpDomainError(Exception):
    def __init__(self, status: int, code: str, detail: str):
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class McpToolSpec:
    name: str
    description: str
    kind: Literal["read", "write"]
    input_schema: dict[str, Any]
    annotations: dict[str, bool]
    rpc_action: str | None = None
    audit_action: str | None = None
    local_handler: Callable[[dict[str, Any], McpAuthContext], dict[str, Any]] | None = None


def _ann_read() -> dict[str, bool]:
    return {
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }


def _ann_write(*, destructive: bool = False, idempotent: bool = False, open_world: bool = False) -> dict[str, bool]:
    return {
        "readOnlyHint": False,
        "destructiveHint": destructive,
        "idempotentHint": idempotent,
        "openWorldHint": open_world,
    }


_MODEL_INPUT_SCHEMA = obj_schema(
    {
        "model_id": str_prop(description="Model identifier", min_length=1, max_length=256),
        "display_name": str_prop(description="Optional display label", max_length=256, nullable=True),
        "input_per_1m_usd": num_prop(description="USD per 1M input tokens (0 = free, null = fallback)", minimum=0.0, nullable=True),
        "output_per_1m_usd": num_prop(description="USD per 1M output tokens", minimum=0.0, nullable=True),
        "cache_hit_per_1m_usd": num_prop(description="USD per 1M cache-hit tokens", minimum=0.0, nullable=True),
        "cache_miss_per_1m_usd": num_prop(description="USD per 1M cache-miss tokens", minimum=0.0, nullable=True),
        "cache_write_30m_per_1m_usd": num_prop(description="USD per 1M 30m cache-write tokens", minimum=0.0, nullable=True),
        "cache_write_12h_per_1m_usd": num_prop(description="USD per 1M 12h cache-write tokens", minimum=0.0, nullable=True),
        "source": str_prop(description="Catalog entry origin (default 'manual')", max_length=32),
    },
    required=("model_id",),
)


# --- Dashboard-local handlers ---


def _handle_dashboard_healthz(_args: dict[str, Any], _auth: McpAuthContext) -> dict[str, Any]:
    return _collect_status()


def _handle_artifacts_read_pdf(args: dict[str, Any], auth: McpAuthContext) -> dict[str, Any]:
    client = get_control_client()
    if client is None:
        raise McpDomainError(503, "control_not_configured", "control channel not configured")
    task_id = str(args["task_id"])
    source = str(args.get("source") or "workspace")
    include_b64 = bool(args.get("include_base64", False))
    try:
        pdf_bytes = assemble_task_pdf_bytes(client, task_id=task_id, source=source, actor=auth.actor)
    except (ControlCallError, PdfAssemblyError) as exc:
        raise McpDomainError(exc.status, exc.code, exc.detail) from exc

    meta: dict[str, Any] = {
        "task_id": task_id,
        "source": source,
        "size_bytes": len(pdf_bytes),
        "sha256": hashlib.sha256(pdf_bytes).hexdigest(),
    }
    if include_b64:
        meta["_pdf_b64"] = base64.b64encode(pdf_bytes).decode("ascii")
    return meta


def _handle_audit_logs_list(args: dict[str, Any], _auth: McpAuthContext) -> dict[str, Any]:
    limit = int(args.get("limit", 50))
    offset = int(args.get("offset", 0))
    qs = AuditLog.objects.order_by("-ts", "-id")

    method = str(args.get("method") or "").strip()
    if method:
        qs = qs.filter(method=method.upper())
    if args.get("status") is not None:
        qs = qs.filter(status=int(args["status"]))
    if args.get("session_id") is not None:
        qs = qs.filter(session_id=int(args["session_id"]))
    q = str(args.get("q") or "").strip()
    if q:
        qs = qs.annotate(detail_text=Cast("detail", output_field=TextField())).filter(
            Q(path__icontains=q) | Q(detail_text__icontains=q)
        )

    total = qs.count()
    rows = list(qs[offset : offset + limit])
    items = [
        {
            "id": row.pk,
            "ts": row.ts.isoformat(),
            "session_id": row.session_id,
            "method": row.method,
            "path": row.path,
            "status": row.status,
            "detail": row.detail,
        }
        for row in rows
    ]
    return {"items": items, "total": total, "limit": limit, "offset": offset}


def _handle_auth_me(_args: dict[str, Any], auth: McpAuthContext) -> dict[str, Any]:
    return {
        "ok": True,
        "auth_mode": auth.mode,
        "actor": auth.actor,
        "session_id": auth.session.pk if auth.session is not None else None,
        "expires_at": auth.session.expires_at.isoformat() if auth.session is not None else None,
    }


def _handle_auth_sessions_list(_args: dict[str, Any], auth: McpAuthContext) -> dict[str, Any]:
    cur_pk = auth.session.pk if auth.session is not None else None
    rows = Session.objects.order_by("-created_at", "-id")
    items = [
        {
            "id": row.pk,
            "created_at": row.created_at.isoformat(),
            "last_seen_at": row.last_seen_at.isoformat(),
            "expires_at": row.expires_at.isoformat(),
            "ip": row.ip,
            "revoked": row.revoked,
            "is_current": (cur_pk is not None and row.pk == cur_pk),
        }
        for row in rows
    ]
    return {"items": items}


def _handle_auth_session_revoke(args: dict[str, Any], _auth: McpAuthContext) -> dict[str, Any]:
    session_id = int(args["session_id"])
    target = Session.objects.filter(pk=session_id).first()
    if target is None:
        raise McpDomainError(404, "not_found", "session not found")
    if not target.revoked:
        target.revoked = True
        target.save(update_fields=["revoked"])
    return {"id": target.pk, "revoked": True}


def _handle_auth_sessions_revoke_others(_args: dict[str, Any], auth: McpAuthContext) -> dict[str, Any]:
    qs = Session.objects.filter(revoked=False)
    if auth.session is not None:
        qs = qs.exclude(pk=auth.session.pk)
    revoked_count = qs.update(revoked=True)
    return {"revoked_count": revoked_count}


# --- Complete 77-Tool 1:1 Registry ---


TOOLS: tuple[McpToolSpec, ...] = (
    # 5.1 Global Status, System Health & Lifecycle (8: 7 Read, 1 Write)
    McpToolSpec(
        name="status",
        description="Get global AutoSolver pipeline status, pause levels, problem/task counts, and running workers.",
        kind="read",
        rpc_action="status",
        input_schema=obj_schema(),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="quota",
        description="Get managed inference account quota snapshots, active leases, and USD budget usage.",
        kind="read",
        rpc_action="quota",
        input_schema=obj_schema(),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="stats",
        description=(
            "Get problem outcome statistics (full snapshot: proved, disproved, unprovable, no conclusion, triage, "
            "review pass rates, PR funnel, prover success by model/agent) and AI usage for a time window "
            "(tokens, recorded cost, LLM calls, tool calls by model, agent, role, provider, account, profile)."
        ),
        kind="read",
        rpc_action="stats",
        input_schema=obj_schema(
            {
                "range": str_prop(description="Usage window", enum=("all", "24h", "7d", "30d", "custom")),
                "since": str_prop(description="ISO-8601 start; required when range=custom", max_length=64, nullable=True),
                "until": str_prop(description="ISO-8601 end (exclusive) for range=custom", max_length=64, nullable=True),
                "tz": str_prop(description="IANA time zone for daily buckets (default UTC)", min_length=1, max_length=64),
                "fresh": bool_prop(description="Bypass the 60 s cache and recompute"),
            }
        ),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="system_health",
        description="Get liveness status for all 7 AutoSolver daemons and Redis coordination watermarks.",
        kind="read",
        rpc_action="system.health",
        input_schema=obj_schema(),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="sync_runs_list",
        description="List upstream repository synchronization runs with pagination.",
        kind="read",
        rpc_action="sync_runs.list",
        input_schema=obj_schema(
            {
                "limit": int_prop(description="Page size (1..200, default 50)", minimum=1, maximum=200),
                "offset": int_prop(description="Row offset (>=0, default 0)", minimum=0),
            }
        ),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="events_list",
        description="List recent pipeline events from PostgreSQL after a cursor ID.",
        kind="read",
        rpc_action="events.list",
        input_schema=obj_schema(
            {
                "after_id": int_prop(description="Return events with id > after_id (>=0)", minimum=0),
                "limit": int_prop(description="Max events (1..200, default 100)", minimum=1, maximum=200),
            }
        ),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="dashboard_healthz",
        description="Probe Dashboard Server liveness plus PostgreSQL tlmc schema and Redis connectivity.",
        kind="read",
        local_handler=_handle_dashboard_healthz,
        input_schema=obj_schema(),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="pause_set",
        description="Set the Redis pipeline pause level ('none', 'drain', or 'stop').",
        kind="write",
        rpc_action="pause.set",
        input_schema=obj_schema(
            {"level": str_prop(description="Pause level", enum=("none", "drain", "stop"))},
            required=("level",),
        ),
        annotations=_ann_write(destructive=False, idempotent=True),
    ),
    # 5.2 Problems, Tasks, Pull Requests & Rework (15: 8 Read, 7 Write)
    McpToolSpec(
        name="problems_list",
        description="List competition conjectures with status, triage score, and keyword filtering.",
        kind="read",
        rpc_action="problems.list",
        input_schema=obj_schema(
            {
                "local_status": str_prop(description="Filter by local_status", nullable=True),
                "upstream_status": str_prop(description="Filter by upstream_status", nullable=True),
                "triaged": bool_prop(description="Filter by whether problem is triaged", nullable=True),
                "min_triage": num_prop(description="Minimum triage score (0..1)", minimum=0.0, maximum=1.0, nullable=True),
                "max_triage": num_prop(description="Maximum triage score (0..1)", minimum=0.0, maximum=1.0, nullable=True),
                "q": str_prop(description="Substring query on problem ID or statement", nullable=True),
                "limit": int_prop(description="Page size (1..200, default 50)", minimum=1, maximum=200),
                "offset": int_prop(description="Row offset (>=0, default 0)", minimum=0),
            }
        ),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="problems_get",
        description="Get full details, statement, tasks, and rework state for a conjecture ID.",
        kind="read",
        rpc_action="problems.get",
        input_schema=obj_schema(
            {"id": str_prop(description="11-digit conjecture ID", min_length=1, max_length=11)},
            required=("id",),
        ),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="problems_unprovable_report",
        description="Read the UNPROVABLE.md report for a conjecture marked unprovable.",
        kind="read",
        rpc_action="problems.unprovable_report",
        input_schema=obj_schema(
            {"id": str_prop(description="11-digit conjecture ID", min_length=1, max_length=11)},
            required=("id",),
        ),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="problems_reset",
        description="Reset a non-running problem back to open so it can be scheduled again.",
        kind="write",
        rpc_action="problems.reset",
        input_schema=obj_schema(
            {"id": str_prop(description="11-digit conjecture ID", min_length=1, max_length=11)},
            required=("id",),
        ),
        annotations=_ann_write(destructive=True, idempotent=False),
    ),
    McpToolSpec(
        name="tasks_list",
        description="List solver tasks filtered by task state or problem_id.",
        kind="read",
        rpc_action="tasks.list",
        input_schema=obj_schema(
            {
                "state": str_prop(description="Task state filter", nullable=True),
                "problem_id": str_prop(description="Conjecture ID filter", nullable=True),
                "limit": int_prop(description="Page size (1..200, default 50)", minimum=1, maximum=200),
                "offset": int_prop(description="Row offset (>=0, default 0)", minimum=0),
            }
        ),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="tasks_get",
        description="Get full task state, affinity/pin bindings, rounds, checks, reviews, and submission.",
        kind="read",
        rpc_action="tasks.get",
        input_schema=obj_schema(
            {"id": str_prop(description="Task UUID", min_length=1, max_length=64)},
            required=("id",),
        ),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="tasks_resume",
        description="Immediately spawn or resume a paused/crashed task worker.",
        kind="write",
        rpc_action="tasks.resume",
        input_schema=obj_schema(
            {"task_id": str_prop(description="Task UUID", min_length=1, max_length=64)},
            required=("task_id",),
        ),
        annotations=_ann_write(destructive=False, idempotent=False),
    ),
    McpToolSpec(
        name="tasks_pin",
        description="Pin a non-running task to a specific prover AgentProfile (and optional account) for debugging.",
        kind="write",
        rpc_action="tasks.pin",
        input_schema=obj_schema(
            {
                "task_id": str_prop(description="Task UUID", min_length=1, max_length=64),
                "profile_name": str_prop(description="Target AgentProfile name", min_length=1, max_length=64),
                "account_name": str_prop(description="Optional Account name", min_length=1, max_length=64, nullable=True),
            },
            required=("task_id", "profile_name"),
        ),
        annotations=_ann_write(destructive=False, idempotent=True),
    ),
    McpToolSpec(
        name="tasks_unpin",
        description="Clear debug profile/account pin on a non-running task to restore live RoleRoute resolution.",
        kind="write",
        rpc_action="tasks.unpin",
        input_schema=obj_schema(
            {"task_id": str_prop(description="Task UUID", min_length=1, max_length=64)},
            required=("task_id",),
        ),
        annotations=_ann_write(destructive=False, idempotent=True),
    ),
    McpToolSpec(
        name="prs_list",
        description="List submitted upstream pull requests and rejection statuses.",
        kind="read",
        rpc_action="prs.list",
        input_schema=obj_schema(
            {
                "state": str_prop(description="PR state filter (open/merged/closed)", nullable=True),
                "problem_id": str_prop(description="Conjecture ID filter", nullable=True),
                "has_rejection": bool_prop(description="Filter by whether PR has rejection records", nullable=True),
                "limit": int_prop(description="Page size (1..200, default 50)", minimum=1, maximum=200),
                "offset": int_prop(description="Row offset (>=0, default 0)", minimum=0),
            }
        ),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="prs_get",
        description="Get pull request details and rejection feedback summaries by PR number.",
        kind="read",
        rpc_action="prs.get",
        input_schema=obj_schema(
            {"id": int_prop(description="GitHub Pull Request number (>=1)", minimum=1)},
            required=("id",),
        ),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="rework_settings",
        description="Get global PR rework settings and per-problem rework attempt counters/locks.",
        kind="read",
        rpc_action="rework.settings",
        input_schema=obj_schema(),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="rework_unlock",
        description="Unlock a rework-exhausted or locked problem (optionally updating its rework limit).",
        kind="write",
        rpc_action="rework.unlock",
        input_schema=obj_schema(
            {
                "problem_id": str_prop(description="11-digit conjecture ID", min_length=1, max_length=11),
                "limit": int_prop(description="Optional new rework attempt cap (>=1)", minimum=1, nullable=True),
            },
            required=("problem_id",),
        ),
        annotations=_ann_write(destructive=False, idempotent=True),
    ),
    McpToolSpec(
        name="rework_set_limit",
        description="Set or clear the per-problem PR rework attempt limit.",
        kind="write",
        rpc_action="rework.set_limit",
        input_schema=obj_schema(
            {
                "problem_id": str_prop(description="11-digit conjecture ID", min_length=1, max_length=11),
                "limit": int_prop(description="Rework cap (>=1) or null to inherit global default", minimum=1, nullable=True),
            },
            required=("problem_id",),
        ),
        annotations=_ann_write(destructive=False, idempotent=True),
    ),
    McpToolSpec(
        name="submissions_approve",
        description="Approve a task awaiting manual PR submission (`submit.mode = 'manual'`).",
        kind="write",
        rpc_action="submissions.approve",
        input_schema=obj_schema(
            {"task_id": str_prop(description="Task UUID", min_length=1, max_length=64)},
            required=("task_id",),
        ),
        annotations=_ann_write(destructive=False, idempotent=False, open_world=True),
    ),
    # 5.3 Proof Artifacts & Agent Context Search (6: 6 Read, 0 Write)
    McpToolSpec(
        name="artifacts_list",
        description="List allow-listed proof, LaTeX, and review files in a task workspace or archived round.",
        kind="read",
        rpc_action="artifacts.list",
        input_schema=obj_schema(
            {
                "task_id": str_prop(description="Task UUID", min_length=1, max_length=64),
                "source": str_prop(description="'workspace' (default) or 'round-<n>'", max_length=32),
            },
            required=("task_id",),
        ),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="artifacts_read_text",
        description="Read a text artifact (such as submission/Main.lean or submission/report.tex) for a task.",
        kind="read",
        rpc_action="artifacts.read_text",
        input_schema=obj_schema(
            {
                "task_id": str_prop(description="Task UUID", min_length=1, max_length=64),
                "path": str_prop(description="Allow-listed relative path", min_length=1, max_length=1024),
                "source": str_prop(description="'workspace' (default) or 'round-<n>'", max_length=32),
            },
            required=("task_id", "path"),
        ),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="artifacts_read_pdf",
        description="Inspect size/SHA-256 of compiled submission/report.pdf, optionally returning base64 PDF resource.",
        kind="read",
        local_handler=_handle_artifacts_read_pdf,
        input_schema=obj_schema(
            {
                "task_id": str_prop(description="Task UUID", min_length=1, max_length=64),
                "source": str_prop(description="'workspace' (default) or 'round-<n>'", max_length=32),
                "include_base64": bool_prop(description="Attach embedded application/pdf base64 blob (default false)"),
            },
            required=("task_id",),
        ),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="ctx_runs",
        description="List archived and live AgentRun records with 6-bucket token counts and USD cost.",
        kind="read",
        rpc_action="ctx.runs",
        input_schema=obj_schema(
            {
                "task_id": str_prop(description="Filter by Task UUID", nullable=True),
                "problem_id": str_prop(description="Filter by Conjecture ID", nullable=True),
                "role": str_prop(description="Filter by role (triage/prover/reviewer/rework)", nullable=True),
                "agent": str_prop(description="Filter by coding agent", nullable=True),
                "limit": int_prop(description="Page size (1..200, default 50)", minimum=1, maximum=200),
                "offset": int_prop(description="Row offset (>=0, default 0)", minimum=0),
            }
        ),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="ctx_steps",
        description="Read chronological thinking, text, tool_call, and tool_result steps for an AgentRun.",
        kind="read",
        rpc_action="ctx.steps",
        input_schema=obj_schema(
            {
                "run_id": int_prop(description="AgentRun integer ID (>=1)", minimum=1),
                "kind": str_prop(description="Optional step kind filter", enum=_STEP_KINDS, nullable=True),
                "limit": int_prop(description="Page size (1..200, default 100)", minimum=1, maximum=200),
                "offset": int_prop(description="Step offset (>=0, default 0)", minimum=0),
            },
            required=("run_id",),
        ),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="ctx_search",
        description="Full-text search across archived agent execution traces (`tlmc.agent_steps`).",
        kind="read",
        rpc_action="ctx.search",
        input_schema=obj_schema(
            {
                "q": str_prop(description="Search keywords", min_length=1, max_length=500),
                "problem_id": str_prop(description="Optional Conjecture ID filter", nullable=True),
                "task_id": str_prop(description="Optional Task UUID filter", nullable=True),
                "agent": str_prop(description="Optional coding agent filter", enum=_CODING_AGENTS, nullable=True),
                "kind": str_prop(description="Optional step kind filter", enum=_STEP_KINDS, nullable=True),
                "limit": int_prop(description="Max hits (1..100, default 30)", minimum=1, maximum=100),
            },
            required=("q",),
        ),
        annotations=_ann_read(),
    ),
    # 5.4 Providers & 6-Rate Model Catalog (8: 2 Read, 6 Write)
    McpToolSpec(
        name="routing_capabilities",
        description="Get supported coding agents, provider protocols, presets, and thinking effort levels.",
        kind="read",
        rpc_action="routing.capabilities",
        input_schema=obj_schema(),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="providers_list",
        description="List built-in subscription and custom metered API providers with their model catalogs.",
        kind="read",
        rpc_action="providers.list",
        input_schema=obj_schema(
            {
                "kind": str_prop(description="Optional kind filter", enum=("subscription", "metered_api"), nullable=True),
                "enabled_only": bool_prop(description="Return only enabled providers (default false)"),
            }
        ),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="providers_create",
        description="Create a custom or preset metered API provider with optional initial models and 6-rate pricing.",
        kind="write",
        rpc_action="providers.create",
        input_schema=obj_schema(
            {
                "id": str_prop(description="Provider slug ID", min_length=1, max_length=64),
                "display_name": str_prop(description="Human-readable name", min_length=1, max_length=128),
                "protocol": str_prop(description="Wire protocol (openai_chat/openai_responses/anthropic_messages/gemini)", min_length=1, max_length=32),
                "base_url": str_prop(description="API base URL", min_length=1, max_length=512),
                "custom_headers": dict_prop(description="Non-secret custom HTTP headers", value_schema=str_prop()),
                "enabled": bool_prop(description="Whether provider is enabled (default true)"),
                "models": arr_prop(_MODEL_INPUT_SCHEMA, description="Initial model catalog entries"),
            },
            required=("id", "display_name", "protocol", "base_url"),
        ),
        annotations=_ann_write(destructive=False, idempotent=False),
    ),
    McpToolSpec(
        name="providers_update",
        description="Update display_name, protocol, base_url, custom_headers, or enabled flag on a provider.",
        kind="write",
        rpc_action="providers.update",
        input_schema=obj_schema(
            {
                "id": str_prop(description="Provider slug ID", min_length=1, max_length=64),
                "display_name": str_prop(description="Display name", max_length=128, nullable=True),
                "protocol": str_prop(description="Wire protocol", max_length=32, nullable=True),
                "base_url": str_prop(description="API base URL", max_length=512, nullable=True),
                "custom_headers": dict_prop(description="Non-secret custom HTTP headers", value_schema=str_prop(), nullable=True),
                "enabled": bool_prop(description="Enabled state", nullable=True),
            },
            required=("id",),
        ),
        annotations=_ann_write(destructive=False, idempotent=True),
    ),
    McpToolSpec(
        name="providers_delete",
        description="Delete a custom metered API provider (fails if referenced by accounts or profiles).",
        kind="write",
        rpc_action="providers.delete",
        input_schema=obj_schema(
            {"id": str_prop(description="Provider slug ID", min_length=1, max_length=64)},
            required=("id",),
        ),
        annotations=_ann_write(destructive=True, idempotent=False),
    ),
    McpToolSpec(
        name="providers_discover_models",
        description="Query a provider's remote /models endpoint using an account or API key and optionally save models.",
        kind="write",
        rpc_action="providers.discover_models",
        input_schema=obj_schema(
            {
                "provider_id": str_prop(description="Provider slug ID", min_length=1, max_length=64),
                "account_name": str_prop(description="Existing account to authenticate discovery", max_length=64, nullable=True),
                "api_key": str_prop(description="Ephemeral API key (redacted in audit log)", max_length=4096, nullable=True),
                "save": bool_prop(description="Persist discovered models into catalog (default true)"),
            },
            required=("provider_id",),
        ),
        annotations=_ann_write(destructive=False, idempotent=True, open_world=True),
    ),
    McpToolSpec(
        name="providers_upsert_model",
        description="Register or update a model and its 6 USD per-1M token rates in a provider's catalog.",
        kind="write",
        rpc_action="providers.upsert_model",
        input_schema=obj_schema(
            {
                "provider_id": str_prop(description="Provider slug ID", min_length=1, max_length=64),
                "model_id": str_prop(description="Model identifier", min_length=1, max_length=256),
                "display_name": str_prop(description="Optional display name", max_length=256, nullable=True),
                "input_per_1m_usd": num_prop(description="USD per 1M input tokens (0 = free, null = fallback)", minimum=0.0, nullable=True),
                "output_per_1m_usd": num_prop(description="USD per 1M output tokens", minimum=0.0, nullable=True),
                "cache_hit_per_1m_usd": num_prop(description="USD per 1M cache-hit tokens", minimum=0.0, nullable=True),
                "cache_miss_per_1m_usd": num_prop(description="USD per 1M cache-miss tokens", minimum=0.0, nullable=True),
                "cache_write_30m_per_1m_usd": num_prop(description="USD per 1M 30m cache-write tokens", minimum=0.0, nullable=True),
                "cache_write_12h_per_1m_usd": num_prop(description="USD per 1M 12h cache-write tokens", minimum=0.0, nullable=True),
                "source": str_prop(description="Catalog source label", max_length=32),
            },
            required=("provider_id", "model_id"),
        ),
        annotations=_ann_write(destructive=False, idempotent=True),
    ),
    McpToolSpec(
        name="providers_delete_model",
        description="Remove a model from a provider's catalog (fails if referenced by any AgentProfile).",
        kind="write",
        rpc_action="providers.delete_model",
        input_schema=obj_schema(
            {
                "provider_id": str_prop(description="Provider slug ID", min_length=1, max_length=64),
                "model_id": str_prop(description="Model identifier", min_length=1, max_length=256),
            },
            required=("provider_id", "model_id"),
        ),
        annotations=_ann_write(destructive=True, idempotent=False),
    ),
    # 5.5 Inference Account Pool & OAuth Onboarding (15: 3 Read, 12 Write)
    McpToolSpec(
        name="accounts_list",
        description="List managed inference accounts with health, cooldowns, quota snapshots, and USD spend.",
        kind="read",
        rpc_action="accounts.list",
        input_schema=obj_schema(
            {
                "provider_id": str_prop(description="Optional provider slug filter", nullable=True),
                "status": str_prop(description="Optional account status filter", nullable=True),
            }
        ),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="accounts_get",
        description="Get non-secret account details, quota snapshot history, and recent runs by account name.",
        kind="read",
        rpc_action="accounts.get",
        input_schema=obj_schema(
            {
                "name": str_prop(description="Account name", min_length=1, max_length=64),
                "snapshots_limit": int_prop(description="Max quota snapshots (1..200, default 48)", minimum=1, maximum=200),
            },
            required=("name",),
        ),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="accounts_create",
        description="Create or overwrite an encrypted inference account (API key, Coding Plan key, or OAuth token).",
        kind="write",
        rpc_action="accounts.create",
        input_schema=obj_schema(
            {
                "name": str_prop(description="Account name", min_length=1, max_length=64),
                "provider_id": str_prop(description="Provider slug ID", min_length=1, max_length=64),
                "auth_method": str_prop(description="Authentication method", enum=_AUTH_METHODS, nullable=True),
                "api_key": str_prop(description="Metered API key (encrypted at rest, redacted in audit)", max_length=4096, nullable=True),
                "coding_plan_key": str_prop(description="Subscription Coding Plan API key (redacted in audit)", max_length=4096, nullable=True),
                "monitor_api_key": str_prop(description="Optional quota monitor API key (redacted in audit)", max_length=4096, nullable=True),
                "oauth_token": str_prop(description="OAuth token payload (redacted in audit)", max_length=4096, nullable=True),
                "region": str_prop(description="Endpoint region ('cn' or 'global')", enum=_REGIONS, nullable=True),
                "priority": int_prop(description="Selection priority (>=0, default 100)", minimum=0),
                "max_concurrent": int_prop(description="Max concurrent leases (>=1, default 2)", minimum=1),
                "weekly_min": num_prop(description="Subscription weekly remaining floor (0..1)", minimum=0.0, maximum=1.0, nullable=True),
                "five_hour_min": num_prop(description="Subscription 5h remaining floor (0..1)", minimum=0.0, maximum=1.0, nullable=True),
                "daily_token_limit": int_prop(description="Daily token cap (>=0)", minimum=0, nullable=True),
                "weekly_token_limit": int_prop(description="Weekly token cap (>=0)", minimum=0, nullable=True),
                "daily_budget_usd": num_prop(description="Daily metered USD spend cap (>=0)", minimum=0.0, nullable=True),
                "weekly_budget_usd": num_prop(description="Weekly metered USD spend cap (>=0)", minimum=0.0, nullable=True),
                "daily_request_limit": int_prop(description="Daily request cap (>=0)", minimum=0, nullable=True),
                "overwrite": bool_prop(description="Overwrite existing account with same name (default false)"),
            },
            required=("name", "provider_id"),
        ),
        annotations=_ann_write(destructive=False, idempotent=False),
    ),
    McpToolSpec(
        name="accounts_update",
        description="Update concurrency, quota floors, USD budgets, region, or rotate API keys on an account.",
        kind="write",
        rpc_action="accounts.update",
        input_schema=obj_schema(
            {
                "name": str_prop(description="Account name", min_length=1, max_length=64),
                "priority": int_prop(description="Selection priority (>=0)", minimum=0, nullable=True),
                "max_concurrent": int_prop(description="Max concurrent leases (>=1)", minimum=1, nullable=True),
                "weekly_min": num_prop(description="Weekly quota floor (0..1)", minimum=0.0, maximum=1.0, nullable=True),
                "five_hour_min": num_prop(description="5h quota floor (0..1)", minimum=0.0, maximum=1.0, nullable=True),
                "daily_token_limit": int_prop(description="Daily token cap (>=0)", minimum=0, nullable=True),
                "weekly_token_limit": int_prop(description="Weekly token cap (>=0)", minimum=0, nullable=True),
                "daily_budget_usd": num_prop(description="Daily USD cap (>=0)", minimum=0.0, nullable=True),
                "weekly_budget_usd": num_prop(description="Weekly USD cap (>=0)", minimum=0.0, nullable=True),
                "daily_request_limit": int_prop(description="Daily request cap (>=0)", minimum=0, nullable=True),
                "region": str_prop(description="Region ('cn' or 'global')", enum=_REGIONS, nullable=True),
                "api_key": str_prop(description="Rotated API key (redacted in audit)", max_length=4096, nullable=True),
                "coding_plan_key": str_prop(description="Rotated Coding Plan key (redacted in audit)", max_length=4096, nullable=True),
                "monitor_api_key": str_prop(description="Rotated monitor key (redacted in audit)", max_length=4096, nullable=True),
            },
            required=("name",),
        ),
        annotations=_ann_write(destructive=False, idempotent=True),
    ),
    McpToolSpec(
        name="accounts_enable",
        description="Enable a disabled or cooldown inference account.",
        kind="write",
        rpc_action="accounts.enable",
        input_schema=obj_schema(
            {"name": str_prop(description="Account name", min_length=1, max_length=64)},
            required=("name",),
        ),
        annotations=_ann_write(destructive=False, idempotent=True),
    ),
    McpToolSpec(
        name="accounts_disable",
        description="Disable an inference account with an audit reason.",
        kind="write",
        rpc_action="accounts.disable",
        input_schema=obj_schema(
            {
                "name": str_prop(description="Account name", min_length=1, max_length=64),
                "reason": str_prop(description="Disable reason", max_length=500),
            },
            required=("name",),
        ),
        annotations=_ann_write(destructive=False, idempotent=True),
    ),
    McpToolSpec(
        name="accounts_refresh",
        description="Refresh OAuth credentials and quota snapshot for a single inference account.",
        kind="write",
        rpc_action="accounts.refresh",
        input_schema=obj_schema(
            {"name": str_prop(description="Account name", min_length=1, max_length=64)},
            required=("name",),
        ),
        annotations=_ann_write(destructive=False, idempotent=True, open_world=True),
    ),
    McpToolSpec(
        name="accounts_refresh_all",
        description="Refresh credentials and quota snapshots across all enabled inference accounts.",
        kind="write",
        rpc_action="accounts.refresh_all",
        input_schema=obj_schema(),
        annotations=_ann_write(destructive=False, idempotent=True, open_world=True),
    ),
    McpToolSpec(
        name="accounts_import_ambient",
        description="Import ambient local CLI logins on the solver host into the managed AccountPool.",
        kind="write",
        rpc_action="accounts.import_ambient",
        input_schema=obj_schema(
            {
                "prefix": str_prop(description="Account name prefix (default 'ambient')", min_length=1, max_length=32),
                "overwrite": bool_prop(description="Overwrite existing imported accounts (default true)"),
            }
        ),
        annotations=_ann_write(destructive=False, idempotent=True),
    ),
    McpToolSpec(
        name="accounts_test_connection",
        description="Test connectivity and authentication for a stored account or ad-hoc API/Coding Plan key.",
        kind="write",
        rpc_action="accounts.test_connection",
        input_schema=obj_schema(
            {
                "name": str_prop(description="Stored account name", min_length=1, max_length=64, nullable=True),
                "provider_id": str_prop(description="Provider slug for ad-hoc test", min_length=1, max_length=64, nullable=True),
                "api_key": str_prop(description="Ad-hoc API key (redacted in audit)", min_length=1, max_length=4096, nullable=True),
                "coding_plan_key": str_prop(description="Ad-hoc Coding Plan key (redacted in audit)", min_length=1, max_length=4096, nullable=True),
                "region": str_prop(description="Endpoint region", enum=_REGIONS, nullable=True),
            }
        ),
        annotations=_ann_write(destructive=False, idempotent=True, open_world=True),
    ),
    McpToolSpec(
        name="accounts_remove",
        description="Remove an inference account from the pool (optionally forcing lease release and sandbox purge).",
        kind="write",
        rpc_action="accounts.remove",
        input_schema=obj_schema(
            {
                "name": str_prop(description="Account name", min_length=1, max_length=64),
                "force": bool_prop(description="Force removal even if referenced/leased (default false)"),
                "purge_sandbox": bool_prop(description="Delete sandbox home directory (default false)"),
            },
            required=("name",),
        ),
        annotations=_ann_write(destructive=True, idempotent=False),
    ),
    McpToolSpec(
        name="accounts_login_start",
        description="Start an interactive sandboxed CLI OAuth login session for a subscription provider.",
        kind="write",
        rpc_action="accounts.login.start",
        input_schema=obj_schema(
            {
                "name": str_prop(description="Target account name", min_length=1, max_length=64),
                "provider_id": str_prop(description="Subscription provider ID", min_length=1, max_length=64),
                "priority": int_prop(description="Selection priority (>=0, default 100)", minimum=0),
                "max_concurrent": int_prop(description="Max concurrent runs (>=1, default 2)", minimum=1),
                "weekly_min": num_prop(description="Weekly quota floor (0..1)", minimum=0.0, maximum=1.0, nullable=True),
                "five_hour_min": num_prop(description="5h quota floor (0..1)", minimum=0.0, maximum=1.0, nullable=True),
                "daily_token_limit": int_prop(description="Daily token cap (>=0)", minimum=0, nullable=True),
                "weekly_token_limit": int_prop(description="Weekly token cap (>=0)", minimum=0, nullable=True),
                "daily_request_limit": int_prop(description="Daily request cap (>=0)", minimum=0, nullable=True),
                "overwrite": bool_prop(description="Overwrite existing account (default true)"),
                "monitor_api_key": str_prop(description="Optional monitor API key (redacted)", max_length=4096, nullable=True),
                "region": str_prop(description="Region ('cn' or 'global')", enum=_REGIONS, nullable=True),
                "target": str_prop(description="Optional CLI login target", max_length=64, nullable=True),
            },
            required=("name", "provider_id"),
        ),
        annotations=_ann_write(destructive=False, idempotent=False, open_world=True),
    ),
    McpToolSpec(
        name="accounts_login_status",
        description="Poll output, authorization URL, and completion state of an active CLI OAuth login session.",
        kind="read",
        rpc_action="accounts.login.status",
        input_schema=obj_schema(
            {"session_id": str_prop(description="Login session ID", min_length=8, max_length=64)},
            required=("session_id",),
        ),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="accounts_login_input",
        description="Submit an OAuth authorization code or callback URL to an active CLI login session.",
        kind="write",
        rpc_action="accounts.login.input",
        input_schema=obj_schema(
            {
                "session_id": str_prop(description="Login session ID", min_length=8, max_length=64),
                "text": str_prop(description="Authorization code/callback input (redacted in audit)", min_length=1, max_length=4096),
            },
            required=("session_id", "text"),
        ),
        annotations=_ann_write(destructive=False, idempotent=False, open_world=True),
    ),
    McpToolSpec(
        name="accounts_login_cancel",
        description="Cancel and clean up an in-progress CLI OAuth login session.",
        kind="write",
        rpc_action="accounts.login.cancel",
        input_schema=obj_schema(
            {"session_id": str_prop(description="Login session ID", min_length=8, max_length=64)},
            required=("session_id",),
        ),
        annotations=_ann_write(destructive=True, idempotent=True),
    ),
    # 5.6 Agent Profiles, Role Routing & Topology Bundles (9: 4 Read, 5 Write)
    McpToolSpec(
        name="profiles_list",
        description="List all AgentProfiles (`coding_agent`, `provider_id`, `model_id`, `thinking_effort`, account pins).",
        kind="read",
        rpc_action="profiles.list",
        input_schema=obj_schema(),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="profiles_create",
        description="Create a reusable AgentProfile binding a coding agent CLI to a provider, model, and effort.",
        kind="write",
        rpc_action="profiles.create",
        input_schema=obj_schema(
            {
                "name": str_prop(description="Profile name", min_length=1, max_length=64),
                "coding_agent": str_prop(description="Coding agent CLI", enum=_CODING_AGENTS),
                "provider_id": str_prop(description="Provider slug ID", min_length=1, max_length=64),
                "model_id": str_prop(description="Registered catalog model_id", min_length=1, max_length=256),
                "thinking_effort": str_prop(description="Optional native thinking effort", max_length=32, nullable=True),
                "description": str_prop(description="Optional notes", max_length=512, nullable=True),
                "allowed_accounts": arr_prop(str_prop(min_length=1, max_length=64), description="Optional subset of allowed account names"),
            },
            required=("name", "coding_agent", "provider_id", "model_id"),
        ),
        annotations=_ann_write(destructive=False, idempotent=False),
    ),
    McpToolSpec(
        name="profiles_update",
        description="Update or rename an existing AgentProfile.",
        kind="write",
        rpc_action="profiles.update",
        input_schema=obj_schema(
            {
                "name": str_prop(description="Current profile name", min_length=1, max_length=64),
                "new_name": str_prop(description="Optional new profile name", min_length=1, max_length=64, nullable=True),
                "coding_agent": str_prop(description="Coding agent CLI", enum=_CODING_AGENTS, nullable=True),
                "provider_id": str_prop(description="Provider slug ID", min_length=1, max_length=64, nullable=True),
                "model_id": str_prop(description="Model identifier", min_length=1, max_length=256, nullable=True),
                "thinking_effort": str_prop(description="Thinking effort (null clears)", max_length=32, nullable=True),
                "description": str_prop(description="Profile description", max_length=512, nullable=True),
                "allowed_accounts": arr_prop(str_prop(min_length=1, max_length=64), description="Replacement account subset", nullable=True),
            },
            required=("name",),
        ),
        annotations=_ann_write(destructive=False, idempotent=True),
    ),
    McpToolSpec(
        name="profiles_delete",
        description="Delete an AgentProfile (fails if referenced by any RoleRoute step).",
        kind="write",
        rpc_action="profiles.delete",
        input_schema=obj_schema(
            {"name": str_prop(description="Profile name", min_length=1, max_length=64)},
            required=("name",),
        ),
        annotations=_ann_write(destructive=True, idempotent=False),
    ),
    McpToolSpec(
        name="roles_list",
        description="List RoleRoute chains, quota floors, timeouts, and available slots for triage/prover/reviewer/rework.",
        kind="read",
        rpc_action="roles.list",
        input_schema=obj_schema(),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="roles_update",
        description="Update primary/fallback profile steps, follow_role, quota floors, or timeout for a pipeline role.",
        kind="write",
        rpc_action="roles.update",
        input_schema=obj_schema(
            {
                "role": str_prop(description="Pipeline role", enum=_ROLES),
                "enabled": bool_prop(description="Whether role is enabled", nullable=True),
                "follow_role": str_prop(description="Optional role to inherit chain from", max_length=32, nullable=True),
                "steps": arr_prop(str_prop(min_length=1, max_length=64), description="Ordered primary + fallback profile names", nullable=True),
                "selection_policy": str_prop(description="Account selection policy", max_length=32, nullable=True),
                "weekly_min": num_prop(description="Subscription weekly floor (0..1)", minimum=0.0, maximum=1.0, nullable=True),
                "five_hour_min": num_prop(description="Subscription 5h floor (0..1)", minimum=0.0, maximum=1.0, nullable=True),
                "timeout_hours": num_prop(description="Per-run timeout in hours (>0)", minimum=0.001, nullable=True),
                "extra_options": dict_prop(description="Role-specific extra options", nullable=True),
            },
            required=("role",),
        ),
        annotations=_ann_write(destructive=False, idempotent=True),
    ),
    McpToolSpec(
        name="routing_revisions",
        description="List historical routing topology revision snapshots and actors.",
        kind="read",
        rpc_action="routing.revisions",
        input_schema=obj_schema(
            {
                "limit": int_prop(description="Page size (1..200, default 50)", minimum=1, maximum=200),
                "offset": int_prop(description="Row offset (>=0, default 0)", minimum=0),
            }
        ),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="routing_export",
        description="Export the active 4-layer AI routing topology as a secret-redacted JSON bundle.",
        kind="read",
        rpc_action="routing.export",
        input_schema=obj_schema(),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="routing_import",
        description="Import a routing topology bundle into PostgreSQL and hot-reload daemons.",
        kind="write",
        rpc_action="routing.import",
        input_schema=obj_schema(
            {
                "bundle": dict_prop(description="Routing bundle JSON object"),
                "overwrite": bool_prop(description="Overwrite existing providers/profiles/routes (default false)"),
            },
            required=("bundle",),
        ),
        annotations=_ann_write(destructive=True, idempotent=True),
    ),
    # 5.7 Dedicated GitHub Credential Pool (7: 1 Read, 6 Write)
    McpToolSpec(
        name="github_list",
        description="List dedicated GitHub PAT accounts (`tlmc.github_accounts`), sync/submit capabilities, and rate limits.",
        kind="read",
        rpc_action="github.list",
        input_schema=obj_schema(),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="github_create",
        description="Add a GitHub account and encrypted PAT for upstream sync and/or fork PR submission.",
        kind="write",
        rpc_action="github.create",
        input_schema=obj_schema(
            {
                "name": str_prop(description="GitHub pool entry name", min_length=1, max_length=64),
                "github_id": str_prop(description="GitHub username/login", min_length=1, max_length=128),
                "token": str_prop(description="GitHub Personal Access Token (encrypted at rest, redacted in audit)", min_length=1, max_length=4096),
                "fork_repo": str_prop(description="Fork repository 'owner/repo' (required when can_submit=true)", max_length=200, nullable=True),
                "can_sync": bool_prop(description="Allow upstream mirror/PR polling (default true)"),
                "can_submit": bool_prop(description="Allow fork push & PR submission (default false)"),
                "priority": int_prop(description="Selection priority (>=0, default 100)", minimum=0),
                "max_concurrent": int_prop(description="Max concurrent leases (>=1, default 8)", minimum=1),
                "min_remaining_ratio": num_prop(description="Rate-limit reserve floor (0..1, default 0.05)", minimum=0.0, maximum=1.0),
                "overwrite": bool_prop(description="Overwrite existing entry (default false)"),
            },
            required=("name", "github_id", "token"),
        ),
        annotations=_ann_write(destructive=False, idempotent=False),
    ),
    McpToolSpec(
        name="github_update",
        description="Update capabilities, fork_repo, rate-limit floor, or rotate PAT on a GitHub account.",
        kind="write",
        rpc_action="github.update",
        input_schema=obj_schema(
            {
                "name": str_prop(description="GitHub pool entry name", min_length=1, max_length=64),
                "github_id": str_prop(description="GitHub username/login", min_length=1, max_length=128, nullable=True),
                "fork_repo": str_prop(description="Fork repository 'owner/repo'", max_length=200, nullable=True),
                "token": str_prop(description="Rotated GitHub PAT (redacted in audit)", min_length=1, max_length=4096, nullable=True),
                "can_sync": bool_prop(description="Allow sync", nullable=True),
                "can_submit": bool_prop(description="Allow PR submission", nullable=True),
                "priority": int_prop(description="Selection priority (>=0)", minimum=0, nullable=True),
                "max_concurrent": int_prop(description="Max concurrent leases (>=1)", minimum=1, nullable=True),
                "min_remaining_ratio": num_prop(description="Rate-limit floor (0..1)", minimum=0.0, maximum=1.0, nullable=True),
            },
            required=("name",),
        ),
        annotations=_ann_write(destructive=False, idempotent=True),
    ),
    McpToolSpec(
        name="github_enable",
        description="Enable a disabled GitHub account.",
        kind="write",
        rpc_action="github.enable",
        input_schema=obj_schema(
            {"name": str_prop(description="GitHub pool entry name", min_length=1, max_length=64)},
            required=("name",),
        ),
        annotations=_ann_write(destructive=False, idempotent=True),
    ),
    McpToolSpec(
        name="github_disable",
        description="Disable a GitHub account with an optional reason.",
        kind="write",
        rpc_action="github.disable",
        input_schema=obj_schema(
            {
                "name": str_prop(description="GitHub pool entry name", min_length=1, max_length=64),
                "reason": str_prop(description="Disable reason", max_length=500),
            },
            required=("name",),
        ),
        annotations=_ann_write(destructive=False, idempotent=True),
    ),
    McpToolSpec(
        name="github_test",
        description="Probe GitHub API authentication, rate-limit quota, and fork permissions for a stored or ad-hoc PAT.",
        kind="write",
        rpc_action="github.test",
        input_schema=obj_schema(
            {
                "name": str_prop(description="Stored GitHub account name", min_length=1, max_length=64, nullable=True),
                "token": str_prop(description="Ad-hoc PAT to test (redacted in audit)", min_length=1, max_length=4096, nullable=True),
                "github_id": str_prop(description="Expected GitHub login", max_length=128, nullable=True),
                "fork_repo": str_prop(description="Optional fork 'owner/repo' to verify push permission", max_length=200, nullable=True),
            }
        ),
        annotations=_ann_write(destructive=False, idempotent=True, open_world=True),
    ),
    McpToolSpec(
        name="github_remove",
        description="Remove a GitHub account from the pool.",
        kind="write",
        rpc_action="github.remove",
        input_schema=obj_schema(
            {
                "name": str_prop(description="GitHub pool entry name", min_length=1, max_length=64),
                "force": bool_prop(description="Force removal even if active leases exist (default false)"),
            },
            required=("name",),
        ),
        annotations=_ann_write(destructive=True, idempotent=False),
    ),
    # 5.8 Static System Configuration (4: 3 Read, 1 Write)
    McpToolSpec(
        name="config_get",
        description="Get active static system configuration (`config.json`).",
        kind="read",
        rpc_action="config.get",
        input_schema=obj_schema(),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="config_schema",
        description="Get editable and protected static configuration schema metadata.",
        kind="read",
        rpc_action="config.schema",
        input_schema=obj_schema(),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="config_revisions",
        description="List static configuration change revisions.",
        kind="read",
        rpc_action="config.revisions",
        input_schema=obj_schema(
            {"limit": int_prop(description="Max revisions (1..200, default 50)", minimum=1, maximum=200)}
        ),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="config_patch",
        description="Patch static system configuration (protected keys require confirm=true and non-empty reason).",
        kind="write",
        rpc_action="config.patch",
        input_schema=obj_schema(
            {
                "patch": dict_prop(description="Key-value configuration patch object"),
                "confirm": bool_prop(description="Explicit confirmation required for protected keys"),
                "reason": str_prop(description="Audit reason (required for protected keys)", max_length=500),
            },
            required=("patch",),
        ),
        annotations=_ann_write(destructive=False, idempotent=True),
    ),
    # 5.9 Local Audit Logs & Session Governance (5: 3 Read, 2 Write)
    McpToolSpec(
        name="audit_logs_list",
        description="Query Dashboard Server local SQLite AuditLog entries (filterable by method='MCP', status, session_id, q).",
        kind="read",
        local_handler=_handle_audit_logs_list,
        input_schema=obj_schema(
            {
                "limit": int_prop(description="Page size (1..200, default 50)", minimum=1, maximum=200),
                "offset": int_prop(description="Row offset (>=0, default 0)", minimum=0),
                "method": str_prop(description="HTTP/MCP method filter (e.g. 'MCP', 'POST', 'PUT')", max_length=8, nullable=True),
                "status": int_prop(description="Status code filter (e.g. 200, 401, 409)", nullable=True),
                "session_id": int_prop(description="Dashboard Session ID filter", minimum=1, nullable=True),
                "q": str_prop(description="Substring filter over path and JSON detail", max_length=200, nullable=True),
            }
        ),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="auth_me",
        description="Inspect current MCP authentication mode ('session' or 'access_key'), actor label, and session expiry.",
        kind="read",
        local_handler=_handle_auth_me,
        input_schema=obj_schema(),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="auth_sessions_list",
        description="List Dashboard browser/TUI sessions without exposing token digests.",
        kind="read",
        local_handler=_handle_auth_sessions_list,
        input_schema=obj_schema(),
        annotations=_ann_read(),
    ),
    McpToolSpec(
        name="auth_session_revoke",
        description="Revoke a specific Dashboard Session by integer ID.",
        kind="write",
        audit_action="session.revoke",
        local_handler=_handle_auth_session_revoke,
        input_schema=obj_schema(
            {"session_id": int_prop(description="Target Session primary key (>=1)", minimum=1)},
            required=("session_id",),
        ),
        annotations=_ann_write(destructive=True, idempotent=True),
    ),
    McpToolSpec(
        name="auth_sessions_revoke_others",
        description="Revoke all active Dashboard sessions except the current session (or all sessions when using Access Key).",
        kind="write",
        audit_action="sessions.revoke_others",
        local_handler=_handle_auth_sessions_revoke_others,
        input_schema=obj_schema(),
        annotations=_ann_write(destructive=True, idempotent=True),
    ),
)

TOOLS_BY_NAME: dict[str, McpToolSpec] = {spec.name: spec for spec in TOOLS}


def list_tools_payload() -> list[dict[str, Any]]:
    """Serialize all 77 MCP tools for `tools/list`."""
    return [
        {
            "name": spec.name,
            "description": spec.description,
            "inputSchema": spec.input_schema,
            "annotations": spec.annotations,
        }
        for spec in TOOLS
    ]


def call_tool(name: str, arguments: Any, *, auth: McpAuthContext) -> dict[str, Any]:
    """Validate arguments, invoke RPC or local handler, record redacted AuditLog for writes, and wrap MCP result."""
    spec = TOOLS_BY_NAME.get(name)
    if spec is None:
        raise InvalidParamsError(f"unknown tool: {name!r}")

    clean_args = validate_arguments(spec.input_schema, arguments)
    audit_action_name = spec.audit_action or spec.rpc_action or spec.name

    try:
        if spec.local_handler is not None:
            data = spec.local_handler(clean_args, auth)
        else:
            assert spec.rpc_action is not None
            client = get_control_client()
            if client is None:
                raise McpDomainError(503, "control_not_configured", "control channel not configured")
            timeout_s = READ_TIMEOUT_S if spec.kind == "read" else WRITE_TIMEOUT_S
            try:
                data = client.call(spec.rpc_action, clean_args, actor=auth.actor, timeout_s=timeout_s)
            except ControlCallError as exc:
                raise McpDomainError(exc.status, exc.code, exc.detail) from exc
        status = 200
        is_error = False
    except McpDomainError as exc:
        status = exc.status
        is_error = True
        err_payload = {"error": exc.code, "status": exc.status, "detail": exc.detail}
        data = err_payload

    if spec.kind == "write":
        detail = build_audit_detail(audit_action_name, clean_args, auth_mode=auth.mode)
        if spec.name == "auth_sessions_revoke_others" and not is_error and isinstance(data, dict):
            detail["revoked_count"] = data.get("revoked_count", 0)
        AuditLog.objects.create(
            session=auth.session,
            method="MCP",
            path=f"/mcp/{spec.name}",
            status=status,
            detail=detail,
        )

    if is_error:
        return {
            "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
            "isError": True,
        }

    # Extract optional embedded PDF blob attached by artifacts_read_pdf(include_base64=True)
    pdf_b64: str | None = None
    if isinstance(data, dict) and "_pdf_b64" in data:
        data = dict(data)
        pdf_b64 = data.pop("_pdf_b64")

    content: list[dict[str, Any]] = [
        {"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}
    ]
    if pdf_b64 is not None:
        tid = data.get("task_id", "")
        content.append(
            {
                "type": "resource",
                "resource": {
                    "uri": f"tlmc://tasks/{tid}/report.pdf",
                    "mimeType": "application/pdf",
                    "blob": pdf_b64,
                },
            }
        )

    structured = data if isinstance(data, dict) else {"result": data}
    return {
        "content": content,
        "structuredContent": structured,
        "isError": False,
    }
