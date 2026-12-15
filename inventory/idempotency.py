"""Idempotency-Key support: cache a successful response and replay it.

Keys are namespaced per endpoint (``idem:reserve:<key>``, ``idem:confirm:<key>``),
so the same client key can safely be used on both endpoints. Only 2xx responses
are cached, as in the original: a 409/429 is not a result the client wants
frozen, and retrying it with the same key should be allowed to succeed later.
"""

from __future__ import annotations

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
MAX_KEY_LENGTH = 255


@dataclass(frozen=True)
class CachedResponse:
    status: int
    body: Any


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
    return CachedResponse(status=data["status"], body=data["body"])


def store(scope: str, idempotency_key: str, status: int, body: Any) -> None:
    if not 200 <= status < 300:
        return
    payload = json.dumps({"status": status, "body": body})
    try:
        get_redis().set(_key(scope, idempotency_key), payload, ex=settings.IDEMPOTENCY_TTL_SECONDS)
    except redis.RedisError:
        logger.warning("Redis unavailable; response not cached for replay", exc_info=True)
