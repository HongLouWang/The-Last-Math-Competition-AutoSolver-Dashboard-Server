"""Local SQLite AuditLog query endpoint."""

from __future__ import annotations

from django.db.models import Q, TextField
from django.db.models.functions import Cast
from django.http import HttpRequest, JsonResponse
from django.views.decorators.http import require_GET

from dashboard.models import AuditLog

DEFAULT_LIMIT = 50
MAX_LIMIT = 200


def _parse_int_param(raw: str | None, name: str) -> int | None:
    if raw is None or raw == "":
        return None
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc


@require_GET
def audit_logs_list(request: HttpRequest) -> JsonResponse:
    """List local AuditLog records with pagination and filtering."""
    try:
        limit_val = _parse_int_param(request.GET.get("limit"), "limit")
        limit = DEFAULT_LIMIT if limit_val is None else limit_val
        if limit < 1 or limit > MAX_LIMIT:
            raise ValueError(f"limit must be between 1 and {MAX_LIMIT}")

        offset_val = _parse_int_param(request.GET.get("offset"), "offset")
        offset = 0 if offset_val is None else offset_val
        if offset < 0:
            raise ValueError("offset must be >= 0")

        status_filter = _parse_int_param(request.GET.get("status"), "status")
        session_id_filter = _parse_int_param(request.GET.get("session_id"), "session_id")
    except ValueError as exc:
        return JsonResponse({"error": "bad_request", "detail": str(exc)}, status=400)

    qs = AuditLog.objects.order_by("-ts", "-id")

    method = request.GET.get("method", "").strip()
    if method:
        qs = qs.filter(method=method.upper())

    if status_filter is not None:
        qs = qs.filter(status=status_filter)

    if session_id_filter is not None:
        qs = qs.filter(session_id=session_id_filter)

    q = request.GET.get("q", "").strip()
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
    return JsonResponse(
        {"items": items, "total": total, "limit": limit, "offset": offset},
        status=200,
    )
