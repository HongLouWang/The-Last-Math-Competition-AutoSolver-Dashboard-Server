"""Root URL configuration for TLMC AutoResolver Dashboard Server."""

from __future__ import annotations

from django.urls import include, path

urlpatterns = [
    path("", include("dashboard.urls")),
]
