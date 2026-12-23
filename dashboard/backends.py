"""Read-only connectivity probes for TLMC PostgreSQL and Redis backends."""

from __future__ import annotations

from typing import Any


def probe_postgres(pg_url: str, timeout_sec: int = 2) -> dict[str, Any]:
    """Check PostgreSQL reachability and whether schema 'tlmc' exists.

    Never returns raw exception messages, hostnames, IPs, or credentials.
    """
    if not pg_url:
        return {"configured": False, "ok": False, "schema_present": False}

    try:
        import psycopg

        with psycopg.connect(pg_url, connect_timeout=timeout_sec) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT EXISTS (SELECT 1 FROM information_schema.schemata "
                    "WHERE schema_name = 'tlmc')"
                )
                row = cur.fetchone()
                schema_present = bool(row[0]) if row else False
        return {"configured": True, "ok": True, "schema_present": schema_present}
    except Exception as exc:
        return {
            "configured": True,
            "ok": False,
            "schema_present": False,
            "error_type": type(exc).__name__,
        }


def probe_redis(redis_url: str, timeout_sec: float = 2.0) -> dict[str, Any]:
    """Check Redis reachability via PING.

    Never returns raw exception messages, hostnames, IPs, or credentials.
    """
    if not redis_url:
        return {"configured": False, "ok": False}

    try:
        import redis

        client = redis.Redis.from_url(
            redis_url,
            socket_connect_timeout=timeout_sec,
            socket_timeout=timeout_sec,
        )
        ok = bool(client.ping())
        return {"configured": True, "ok": ok}
    except Exception as exc:
        return {
            "configured": True,
            "ok": False,
            "error_type": type(exc).__name__,
        }
