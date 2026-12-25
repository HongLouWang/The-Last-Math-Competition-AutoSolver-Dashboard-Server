"""Dynamic secrets and host-configuration loader for SK/sk.json."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def in_docker() -> bool:
    """Return True when running inside Docker or explicitly profiled as docker."""
    return Path("/.dockerenv").exists() or os.environ.get("DJANGO_DB_PROFILE") == "docker"


def resolve_sk_path(base_dir: Path) -> Path:
    """Return the path to sk.json, honoring DJANGO_SK_FILE when set."""
    override = os.environ.get("DJANGO_SK_FILE", "").strip()
    if override:
        return Path(override)
    return base_dir / "SK" / "sk.json"


def load_sk(path: Path) -> dict[str, Any]:
    """Load JSON secrets from sk.json; return an empty dict if the file does not exist."""
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        return {}
    return data


def is_placeholder(value: str) -> bool:
    """Return True if value is empty or still uses a CHANGE_ME placeholder."""
    stripped = value.strip()
    return not stripped or "CHANGE_ME" in stripped


def resolve_secret_key(sk: dict[str, Any], debug: bool) -> str:
    """Resolve Django SECRET_KEY from environment or SK/sk.json.

    Priority:
      1. DJANGO_SECRET_KEY environment variable
      2. sk["Django_Secret_Key"] or sk["django_secret_key"]

    Placeholder values ("CHANGE_ME...") are rejected. In DEBUG mode an ephemeral
    key is generated if none is configured; in non-DEBUG mode an empty string is
    returned so settings.py raises ImproperlyConfigured.
    """
    raw = (
        os.environ.get("DJANGO_SECRET_KEY")
        or sk.get("Django_Secret_Key")
        or sk.get("django_secret_key")
        or ""
    )
    key = raw.strip() if isinstance(raw, str) else ""
    if is_placeholder(key):
        key = ""
    if not key and debug:
        from django.core.management.utils import get_random_secret_key

        return get_random_secret_key()
    return key


def _parse_list_setting(raw: Any) -> list[str]:
    """Normalize a list or comma-separated string into unique stripped entries."""
    if isinstance(raw, str):
        items = [part.strip() for part in raw.split(",")]
    elif isinstance(raw, list):
        items = [str(part).strip() for part in raw]
    else:
        items = []
    return [item for item in items if item]


def resolve_allowed_hosts(sk: dict[str, Any]) -> list[str]:
    """Resolve ALLOWED_HOSTS from DJANGO_ALLOWED_HOSTS or sk['allowed_hosts'].

    Always retains 127.0.0.1 and localhost for local container healthchecks.
    """
    env_raw = os.environ.get("DJANGO_ALLOWED_HOSTS", "").strip()
    configured = _parse_list_setting(env_raw) if env_raw else _parse_list_setting(
        sk.get("allowed_hosts")
    )
    hosts: list[str] = []
    for candidate in [*configured, "127.0.0.1", "localhost"]:
        if candidate and candidate not in hosts:
            hosts.append(candidate)
    return hosts


def resolve_csrf_trusted_origins(sk: dict[str, Any]) -> list[str]:
    """Resolve CSRF_TRUSTED_ORIGINS from DJANGO_CSRF_TRUSTED_ORIGINS or sk.json."""
    env_raw = os.environ.get("DJANGO_CSRF_TRUSTED_ORIGINS", "").strip()
    configured = _parse_list_setting(env_raw) if env_raw else _parse_list_setting(
        sk.get("csrf_trusted_origins")
    )
    origins: list[str] = []
    for origin in configured:
        if origin not in origins:
            origins.append(origin)
    return origins


def resolve_service_url(sk: dict[str, Any], direct_key: str, section_key: str | None = None) -> str:
    """Resolve a PostgreSQL or Redis connection URL from env or SK/sk.json."""
    env_name = f"TLMC_{direct_key.upper()}"
    env_val = os.environ.get(env_name, "").strip()
    if env_val and not is_placeholder(env_val):
        return env_val

    direct_val = sk.get(direct_key)
    if isinstance(direct_val, str) and not is_placeholder(direct_val):
        return direct_val.strip()

    section = sk.get(section_key) if section_key else None
    if isinstance(section, dict):
        preferred_key = "docker_url" if in_docker() else "host_url"
        fallback_key = "host_url" if preferred_key == "docker_url" else "docker_url"
        for key in (preferred_key, fallback_key):
            candidate = section.get(key)
            if isinstance(candidate, str) and not is_placeholder(candidate):
                return candidate.strip()

    return ""


def resolve_access_key_hash(sk: dict[str, Any]) -> str:
    """Resolve the scrypt access-key hash from env or SK/sk.json."""
    raw = os.environ.get("DASHBOARD_ACCESS_KEY_HASH") or sk.get("access_key_hash") or ""
    val = raw.strip() if isinstance(raw, str) else ""
    return "" if is_placeholder(val) else val


def resolve_control_key(sk: dict[str, Any]) -> bytes:
    """Resolve the 32+ byte hex HMAC key for the Redis control channel."""
    raw = os.environ.get("TLMC_CONTROL_HMAC_KEY") or sk.get("control_hmac_key") or ""
    val = raw.strip() if isinstance(raw, str) else ""
    if is_placeholder(val):
        return b""
    try:
        key = bytes.fromhex(val)
    except ValueError:
        return b""
    return key if len(key) >= 32 else b""


def resolve_cors_origins(sk: dict[str, Any]) -> list[str]:
    """Resolve CORS_ALLOWED_ORIGINS from env or SK/sk.json."""
    env_raw = os.environ.get("DJANGO_CORS_ALLOWED_ORIGINS", "").strip()
    configured = _parse_list_setting(env_raw) if env_raw else _parse_list_setting(sk.get("cors_allowed_origins"))
    origins: list[str] = []
    for origin in configured:
        if origin != "*" and origin not in origins:
            origins.append(origin)
    return origins
