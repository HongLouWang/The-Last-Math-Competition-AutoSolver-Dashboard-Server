"""Set or rotate the dashboard access key in SK/sk.json and revoke all active sessions."""

from __future__ import annotations

import json
import os
import secrets
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from config.secrets import resolve_sk_path
from dashboard.auth import hash_key
from dashboard.models import Session


class Command(BaseCommand):
    help = "Set or rotate the dashboard access key (stores scrypt hash in SK/sk.json and revokes all sessions)."

    def add_arguments(self, parser) -> None:
        parser.add_argument("--key", type=str, default="", help="Explicit access key (>= 12 chars); generated if omitted.")
        parser.add_argument("--sk-file", type=str, default="", help="Path to SK/sk.json (defaults to resolved SK path).")

    def handle(self, *args, **options) -> None:
        raw_key: str = options["key"] or ""
        if raw_key:
            if len(raw_key) < 12:
                raise CommandError("Access key must be at least 12 characters.")
        else:
            raw_key = secrets.token_urlsafe(24)

        sk_path = Path(options["sk_file"]) if options["sk_file"] else resolve_sk_path(Path(settings.BASE_DIR))
        sk_path.parent.mkdir(parents=True, exist_ok=True)
        mode = sk_path.stat().st_mode & 0o777 if sk_path.exists() else 0o640

        data: dict = {}
        if sk_path.exists():
            try:
                loaded = json.loads(sk_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except json.JSONDecodeError as exc:
                raise CommandError(f"Could not parse {sk_path}: {exc}") from exc

        data["access_key_hash"] = hash_key(raw_key)
        tmp = sk_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        os.chmod(tmp, mode)
        os.replace(tmp, sk_path)

        revoked = Session.objects.filter(revoked=False).update(revoked=True)
        self.stdout.write(f"Access key updated in {sk_path} (revoked {revoked} active sessions).")
        self.stdout.write(f"Key (shown once): {raw_key}")
