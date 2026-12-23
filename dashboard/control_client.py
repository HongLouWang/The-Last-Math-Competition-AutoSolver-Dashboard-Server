"""Signed Redis Streams RPC client matching AutoResolver design §10."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
import uuid
from collections.abc import Callable
from typing import Any

import redis

STREAM_KEY = "tlmc:ctl:req"
REPLY_PREFIX = "tlmc:ctl:rep:"


class ControlCallError(Exception):
    def __init__(self, status: int, code: str, detail: str):
        super().__init__(f"{status} {code}: {detail}")
        self.status = status
        self.code = code
        self.detail = detail


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _hmac_hex(key: bytes, message: str) -> str:
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).hexdigest()


def sign_request(
    key: bytes,
    *,
    id: str,
    action: str,
    ts: int | str,
    nonce: str,
    actor: str,
    body: str,
    v: str = "1",
) -> str:
    msg = "\n".join([str(v), str(id), str(action), str(ts), str(nonce), str(actor), str(body)])
    return _hmac_hex(key, msg)


def sign_reply(key: bytes, *, id: str, status: int, ts: int | str, payload: dict[str, Any]) -> str:
    msg = "\n".join([str(id), str(int(status)), str(ts), canonical_json(payload)])
    return _hmac_hex(key, msg)


def verify_reply(key: bytes, reply: dict[str, Any]) -> bool:
    try:
        sig = str(reply["sig"])
        if "data" in reply and "error" not in reply:
            payload = {"data": reply["data"]}
        elif "error" in reply and "data" not in reply:
            payload = {"error": reply["error"]}
        else:
            return False
        expected = sign_reply(key, id=str(reply["id"]), status=int(reply["status"]), ts=reply["ts"], payload=payload)
    except (KeyError, TypeError, ValueError):
        return False
    return hmac.compare_digest(sig, expected)


class ControlClient:
    def __init__(
        self,
        redis_client: redis.Redis,
        key: bytes,
        *,
        stream_maxlen: int = 10000,
        clock: Callable[[], float] = time.time,
    ):
        if len(key) < 16:
            raise ValueError("control HMAC key must be at least 16 bytes")
        self.r = redis_client
        self.key = key
        self.stream_maxlen = stream_maxlen
        self._clock = clock

    def call(
        self,
        action: str,
        body: dict[str, Any] | None = None,
        *,
        actor: str,
        timeout_s: float = 10.0,
    ) -> dict[str, Any]:
        req_id = str(uuid.uuid4())
        ts_ms = int(self._clock() * 1000)
        nonce = secrets.token_hex(16)
        body_str = canonical_json(body or {})
        sig = sign_request(
            self.key,
            v="1",
            id=req_id,
            action=action,
            ts=ts_ms,
            nonce=nonce,
            actor=actor,
            body=body_str,
        )
        fields = {
            "v": "1",
            "id": req_id,
            "action": action,
            "ts": str(ts_ms),
            "nonce": nonce,
            "actor": actor,
            "body": body_str,
            "sig": sig,
        }
        try:
            self.r.xadd(STREAM_KEY, fields, maxlen=self.stream_maxlen, approximate=True)
            item = self.r.blpop(REPLY_PREFIX + req_id, timeout=timeout_s)
        except redis.RedisError as exc:
            raise ControlCallError(503, "redis_unavailable", "control channel unavailable") from exc

        if item is None:
            raise ControlCallError(504, "timeout", f"control action {action} timed out")

        _, raw_reply = item
        if isinstance(raw_reply, bytes):
            raw_reply = raw_reply.decode("utf-8", errors="replace")
        try:
            reply = json.loads(raw_reply)
        except json.JSONDecodeError as exc:
            raise ControlCallError(502, "bad_reply", "malformed reply JSON") from exc

        if not isinstance(reply, dict) or reply.get("id") != req_id or not verify_reply(self.key, reply):
            raise ControlCallError(502, "bad_reply_signature", "reply signature verification failed")

        status = int(reply.get("status", 500))
        if status != 200:
            err = reply.get("error") or {}
            raise ControlCallError(status, str(err.get("code", "error")), str(err.get("detail", "")))
        return reply["data"]
