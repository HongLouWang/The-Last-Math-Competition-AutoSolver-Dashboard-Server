"""URL routing for the dashboard app."""

from __future__ import annotations

from django.urls import path

from dashboard import facade, views, views_auth

app_name = "dashboard"

urlpatterns = [
    path("", views.index, name="index"),
    path("healthz", views.healthz, name="healthz"),
    path("api/auth/login", views_auth.login, name="auth-login"),
    path("api/auth/logout", views_auth.logout, name="auth-logout"),
    path("api/auth/me", views_auth.me, name="auth-me"),
    path("api/v1/<path:path>", facade.handle, name="api-v1"),
]
