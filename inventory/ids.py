"""cuid-style string primary keys, so IDs look like the original Prisma ones."""

import secrets
import string
import time

_ALPHABET = string.digits + string.ascii_lowercase


def _base36(n: int) -> str:
    out = []
    while n:
        n, r = divmod(n, 36)
        out.append(_ALPHABET[r])
    return "".join(reversed(out)) or "0"


def new_id() -> str:
    """Return a 25-char id: 'c' + base36 timestamp + random base36 tail."""
    ts = _base36(int(time.time() * 1000))
    tail = "".join(secrets.choice(_ALPHABET) for _ in range(24 - len(ts)))
    return f"c{ts}{tail}"
