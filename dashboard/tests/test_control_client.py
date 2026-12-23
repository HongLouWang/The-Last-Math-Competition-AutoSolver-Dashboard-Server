"""Tests for the Dashboard's Redis Streams RPC client and cross-repo test vectors."""

from __future__ import annotations

import json
import pathlib
import threading
import time

import fakeredis
from django.test import SimpleTestCase

from dashboard import control_client as C

KEY = bytes.fromhex("55" * 32)


def _decode(raw: dict) -> dict[str, str]:
    return {
        (k.decode() if isinstance(k, bytes) else str(k)): (v.decode() if isinstance(v, bytes) else str(v))
        for k, v in raw.items()
    }


class ControlClientTests(SimpleTestCase):
    def test_shared_vectors_match_resolver(self) -> None:
        vec_path = pathlib.Path(__file__).parent / "fixtures" / "control_vectors.json"
        vec = json.loads(vec_path.read_text(encoding="utf-8"))
        key = bytes.fromhex(vec["key_hex"])
        for item in vec["requests"]:
            self.assertEqual(C.sign_request(key, **item["fields"]), item["sig"])
        for item in vec["replies"]:
            self.assertEqual(C.sign_reply(key, **item["fields"]), item["sig"])

    def test_roundtrip_bad_reply_sig_error_and_timeout(self) -> None:
        r = fakeredis.FakeRedis()
        client = C.ControlClient(r, KEY)
        seen_nonces: list[str] = []

        def fake_server(reply_key: bytes, status: int = 200, payload: dict | None = None):
            entries = r.xread({C.STREAM_KEY: "0-0"}, count=1, block=2000)
            if not entries:
                return
            _stream, msgs = entries[0]
            eid, raw = msgs[-1]
            fields = _decode(raw)
            seen_nonces.append(fields["nonce"])
            ts = int(time.time() * 1000)
            pl = payload if payload is not None else {"data": {"ok": True, "actor": fields["actor"]}}
            sig = C.sign_reply(reply_key, id=fields["id"], status=status, ts=ts, payload=pl)
            r.rpush(C.REPLY_PREFIX + fields["id"], C.canonical_json({"id": fields["id"], "status": status, "ts": ts, "sig": sig, **pl}))
            r.xdel(C.STREAM_KEY, eid)

        t1 = threading.Thread(target=fake_server, args=(KEY,), daemon=True)
        t1.start()
        out = client.call("status", {}, actor="session-1", timeout_s=2)
        t1.join(timeout=2)
        self.assertEqual(out, {"ok": True, "actor": "session-1"})

        t2 = threading.Thread(target=fake_server, args=(bytes.fromhex("66" * 32),), daemon=True)
        t2.start()
        with self.assertRaises(C.ControlCallError) as ctx2:
            client.call("status", {}, actor="session-1", timeout_s=2)
        t2.join(timeout=2)
        self.assertEqual(ctx2.exception.status, 502)
        self.assertEqual(ctx2.exception.code, "bad_reply_signature")

        t3 = threading.Thread(target=fake_server, args=(KEY, 409, {"error": {"code": "illegal_state", "detail": "bad"}}), daemon=True)
        t3.start()
        with self.assertRaises(C.ControlCallError) as ctx3:
            client.call("submissions.approve", {"task_id": "x"}, actor="session-1", timeout_s=2)
        t3.join(timeout=2)
        self.assertEqual(ctx3.exception.status, 409)
        self.assertEqual(ctx3.exception.code, "illegal_state")

        self.assertEqual(len(set(seen_nonces)), 3)

        with self.assertRaises(C.ControlCallError) as ctx4:
            client.call("status", {}, actor="session-1", timeout_s=0.15)
        self.assertEqual(ctx4.exception.status, 504)
        self.assertEqual(ctx4.exception.code, "timeout")
