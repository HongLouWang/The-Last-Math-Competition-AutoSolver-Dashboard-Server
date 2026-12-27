"""URL routing for the dashboard app."""

from __future__ import annotations

from django.urls import path

from dashboard import facade, mcp, views, views_audit, views_auth

app_name = "dashboard"

urlpatterns = [
    path("", views.index, name="index"),
    path("healthz", views.healthz, name="healthz"),
    path("mcp", mcp.mcp_endpoint, name="mcp"),
    path("mcp/", mcp.mcp_endpoint, name="mcp-slash"),
    path("api/auth/login", views_auth.login, name="auth-login"),
    path("api/auth/logout", views_auth.logout, name="auth-logout"),
    path("api/auth/me", views_auth.me, name="auth-me"),
    path("api/auth/sessions", views_auth.sessions_list, name="auth-sessions"),
    path("api/auth/sessions/<int:session_id>/revoke", views_auth.session_revoke, name="auth-session-revoke"),
    path("api/auth/sessions/revoke-others", views_auth.sessions_revoke_others, name="auth-sessions-revoke-others"),
    path("api/v1/audit-logs", views_audit.audit_logs_list, name="audit-logs"),
    path("api/v1/tasks/<uuid:task_id>/artifacts/pdf", facade.handle_task_artifact_pdf, name="api-v1-artifact-pdf"),
    path("api/v1/<path:path>", facade.handle, name="api-v1"),
]
