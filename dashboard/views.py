"""Views for TLMC AutoResolver Dashboard Server."""

from __future__ import annotations

from datetime import UTC, datetime

from django.conf import settings
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render

from dashboard.backends import probe_postgres, probe_redis

SERVICE_NAME = "tlmc-autoresolver-dashboard-server"


def _collect_status() -> dict:
    """Gather safe service and backend probe status."""
    pg_status = probe_postgres(getattr(settings, "TLMC_PG_URL", ""))
    redis_status = probe_redis(getattr(settings, "TLMC_REDIS_URL", ""))
    return {
        "status": "ok",
        "service": SERVICE_NAME,
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "postgres": pg_status,
        "redis": redis_status,
    }


def healthz(request: HttpRequest) -> JsonResponse:
    """Return service health and read-only backend status as JSON.

    By default returns HTTP 200 when Django is healthy so container healthchecks
    remain stable during transient backend restarts. Pass ?require_backends=1
    to return HTTP 503 if any configured backend fails its probe.
    """
    payload = _collect_status()
    require_backends = request.GET.get("require_backends") == "1"
    if require_backends:
        pg_bad = payload["postgres"]["configured"] and not payload["postgres"]["ok"]
        redis_bad = payload["redis"]["configured"] and not payload["redis"]["ok"]
        if pg_bad or redis_bad:
            payload["status"] = "degraded"
            return JsonResponse(payload, status=503)
    return JsonResponse(payload, status=200)


def index(request: HttpRequest) -> HttpResponse:
    """Render the dashboard status landing page."""
    context = _collect_status()
    return render(request, "dashboard/index.html", context)
