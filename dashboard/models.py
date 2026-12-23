"""Database models for Dashboard sessions, login rate limiting, and audit logs."""

from __future__ import annotations

from django.db import models


class Session(models.Model):
    token_digest = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    ip = models.GenericIPAddressField(null=True, blank=True)
    revoked = models.BooleanField(default=False)

    def __str__(self) -> str:
        return f"session-{self.pk}"


class LoginAttempt(models.Model):
    ip = models.GenericIPAddressField(db_index=True)
    ts = models.DateTimeField(auto_now_add=True, db_index=True)
    ok = models.BooleanField()


class AuditLog(models.Model):
    ts = models.DateTimeField(auto_now_add=True, db_index=True)
    session = models.ForeignKey(Session, null=True, blank=True, on_delete=models.SET_NULL)
    method = models.CharField(max_length=8)
    path = models.CharField(max_length=200)
    status = models.IntegerField()
    detail = models.JSONField(default=dict)
