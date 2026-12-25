"""Root URL configuration for TLMC AutoSolver Dashboard Server."""

from __future__ import annotations

from django.urls import include, path

urlpatterns = [
    path("", include("dashboard.urls")),
]
