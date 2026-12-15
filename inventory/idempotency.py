"""Idempotency-Key support: cache a successful response and replay it.

Keys are namespaced per endpoint (``idem:reserve:<key>``, ``idem:confirm:<key>``,
``idem:reserve-batch:<key>``), so the same client key can safely be used on
different endpoints.

Each cached entry also stores a fingerprint of the request it answered. Reusing
a key with a *different* request (another product, quantity or reservation) is
a client bug, so it gets 422 instead of silently replaying an unrelated
response. That is the same contract Stripe's API uses.

Only 2xx responses are cached, as in the original: a 409/429 is not a result
the client wants frozen, and retrying it with the same key should be allowed
to succeed later.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from typing import Any

import redis
from django.conf import settings

from .redis_client import get_redis

logger = logging.getLogger(__name__)

HEADER = "Idempotency-Key"
REPLAY_HEADER = "X-Idempotent-Replayed"
# Leaves room for the per-item suffix used by batch reservations in the
# 255-char idempotency_key column.
MAX_KEY_LENGTH = 200


@dataclass(frozen=True)
class CachedResponse:
    status: int
    body: Any
    fingerprint: str | None


def fingerprint(payload: Any) -> str:
    """Stable hash of the request that an idempotency key is bound to."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _key(scope: str, idempotency_key: str) -> str:
    return f"idem:{scope}:{idempotency_key}"


def get_cached(scope: str, idempotency_key: str) -> CachedResponse | None:
    try:
        raw = get_redis().get(_key(scope, idempotency_key))
    except redis.RedisError:
        logger.warning("Redis unavailable; skipping idempotency cache lookup", exc_info=True)
        return None
    if raw is None:
        return None
    data = json.loads(raw)
    return CachedResponse(status=data["status"], body=data["body"], fingerprint=data.get("fingerprint"))


def store(scope: str, idempotency_key: str, status: int, body: Any, request_fingerprint: str) -> None:
    if not 200 <= status < 300:
        return
    payload = json.dumps({"status": status, "body": body, "fingerprint": request_fingerprint})
    try:
        get_redis().set(_key(scope, idempotency_key), payload, ex=settings.IDEMPOTENCY_TTL_SECONDS)
    except redis.RedisError:
        logger.warning("Redis unavailable; response not cached for replay", exc_info=True)
