"""Tests for the set_access_key management command."""

from __future__ import annotations

import io
import json
import tempfile
from datetime import timedelta
from pathlib import Path

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone

from dashboard.auth import token_digest, verify_key
from dashboard.models import Session


class SetAccessKeyCommandTests(TestCase):
    def test_writes_hash_preserves_other_keys_and_revokes_sessions(self) -> None:
        now = timezone.now()
        sess = Session.objects.create(
            token_digest=token_digest("old-tok"),
            last_seen_at=now,
            expires_at=now + timedelta(days=10),
        )
        with tempfile.TemporaryDirectory() as td:
            sk_file = Path(td) / "sk.json"
            sk_file.write_text(json.dumps({"Django_Secret_Key": "keep-me"}), encoding="utf-8")
            buf = io.StringIO()
            call_command("set_access_key", key="my-new-key-1234", sk_file=str(sk_file), stdout=buf)
            data = json.loads(sk_file.read_text(encoding="utf-8"))
            self.assertEqual(data["Django_Secret_Key"], "keep-me")
            self.assertTrue(verify_key("my-new-key-1234", data["access_key_hash"]))
            self.assertNotIn("my-new-key-1234", sk_file.read_text(encoding="utf-8"))
            self.assertIn("my-new-key-1234", buf.getvalue())

        sess.refresh_from_db()
        self.assertTrue(sess.revoked)

    def test_rejects_short_key(self) -> None:
        with self.assertRaises(CommandError):
            call_command("set_access_key", key="short")
