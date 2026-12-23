"""Dashboard app configuration."""

from django.apps import AppConfig


class DashboardConfig(AppConfig):
    """Configuration for the TLMC AutoResolver Dashboard app."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "dashboard"
