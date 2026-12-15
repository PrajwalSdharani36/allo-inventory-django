"""Shared Redis client and the per-(product, warehouse) distributed lock.

Works with a local ``redis://`` URL and with Upstash's ``rediss://`` (TLS) URL.
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager

import redis
from django.conf import settings

logger = logging.getLogger(__name__)

_client: redis.Redis | None = None

# Compare-and-delete: only delete the lock if we still own it. Without the
# token check, a request whose lock already expired could delete the lock
# that a *different* request now holds.
_RELEASE_LOCK_LUA = """
if redis.call("GET", KEYS[1]) == ARGV[1] then
    return redis.call("DEL", KEYS[1])
end
return 0
"""


def get_redis() -> redis.Redis:
    global _client
    if _client is None:
        _client = redis.Redis.from_url(
            settings.REDIS_URL,
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=2,
            health_check_interval=30,
        )
    return _client


class LockNotAcquired(Exception):
    """Another request currently holds the lock."""


@contextmanager
def redis_lock(name: str, ttl_ms: int) -> Iterator[bool]:
    """Hold ``lock:<name>`` for the duration of the block.

    Raises :class:`LockNotAcquired` if someone else holds it.

    If Redis itself is unreachable the block still runs, without the Redis
    lock: correctness is guaranteed by the row lock (SELECT ... FOR UPDATE)
    inside the database transaction; Redis only sheds load before it reaches
    the database. The context value is True when the Redis lock is held.
    """
    client = get_redis()
    key = f"lock:{name}"
    token = secrets.token_hex(16)
    try:
        acquired = client.set(key, token, nx=True, px=ttl_ms)
    except redis.RedisError:
        logger.warning("Redis unavailable; continuing with the database row lock only", exc_info=True)
        yield False
        return

    if not acquired:
        raise LockNotAcquired(key)

    try:
        yield True
    finally:
        try:
            client.eval(_RELEASE_LOCK_LUA, 1, key, token)
        except redis.RedisError:
            # The lock expires on its own after ttl_ms.
            logger.warning("Failed to release %s; it will expire on its own", key, exc_info=True)


@contextmanager
def redis_locks(names: list[str], ttl_ms: int) -> Iterator[None]:
    """Hold several locks at once, acquired in sorted order.

    A global acquisition order means two requests that need overlapping
    locks can't each hold one and wait for the other. If any lock is busy,
    the ones already taken are released (in reverse order) and
    LockNotAcquired propagates.
    """
    with ExitStack() as stack:
        for name in sorted(names):
            stack.enter_context(redis_lock(name, ttl_ms))
        yield
