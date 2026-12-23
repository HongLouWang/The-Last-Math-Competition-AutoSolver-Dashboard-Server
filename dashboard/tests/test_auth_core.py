"""Unit tests for key hashing, token digests, and new SK/sk.json resolvers."""

from __future__ import annotations

import os
from unittest.mock import patch

from django.test import SimpleTestCase

from config.secrets import resolve_access_key_hash, resolve_control_key, resolve_cors_origins
from dashboard import auth


class KeyHashTests(SimpleTestCase):
    def test_roundtrip_and_wrong_key(self) -> None:
        hashed = auth.hash_key("correct horse battery")
        self.assertTrue(hashed.startswith("scrypt$"))
        self.assertTrue(auth.verify_key("correct horse battery", hashed))
        self.assertFalse(auth.verify_key("wrong", hashed))

    def test_malformed_hash_returns_false(self) -> None:
        for bad in ("", "x", "scrypt$1$2", "md5$1$2$3$aa$bb", "scrypt$16384$8$1$zz$zz"):
            self.assertFalse(auth.verify_key("k", bad))

    def test_tokens_are_unique_and_digested(self) -> None:
        a, b = auth.new_token(), auth.new_token()
        self.assertNotEqual(a, b)
        self.assertEqual(len(auth.token_digest(a)), 64)


class NewSecretsResolverTests(SimpleTestCase):
    def test_rejects_placeholders_and_malformed_control_key(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(resolve_access_key_hash({"access_key_hash": "CHANGE_ME"}), "")
            self.assertEqual(resolve_control_key({"control_hmac_key": "not-hex"}), b"")
            self.assertEqual(resolve_control_key({"control_hmac_key": "aa" * 10}), b"")
            self.assertEqual(resolve_control_key({"control_hmac_key": "aa" * 32}), b"\xaa" * 32)

    def test_cors_origins_ignores_wildcard(self) -> None:
        with patch.dict(os.environ, {"DJANGO_CORS_ALLOWED_ORIGINS": "https://a.example, *, https://b.example"}, clear=True):
            self.assertEqual(resolve_cors_origins({}), ["https://a.example", "https://b.example"])
