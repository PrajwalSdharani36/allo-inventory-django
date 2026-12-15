"""Fail fast on misconfiguration.

A bad REDIS_URL would otherwise only show up as HTTP 500s on the first
reservation in production. Django runs system checks before `migrate`, so a
bad URL fails the deploy build instead, with a message saying what's wrong.
The URL itself is never printed: it contains a password.
"""

from django.conf import settings
from django.core.checks import Error, register

VALID_REDIS_SCHEMES = ("redis://", "rediss://", "unix://")


@register()
def redis_url_check(app_configs, **kwargs):
    url = (settings.REDIS_URL or "").strip()
    if not url:
        return [
            Error(
                "REDIS_URL is empty.",
                hint="Set it to redis://... locally or rediss://default:<password>@<host>:6379 for Upstash.",
                id="inventory.E001",
            )
        ]
    if not url.startswith(VALID_REDIS_SCHEMES):
        return [
            Error(
                "REDIS_URL must start with redis://, rediss:// or unix://.",
                hint=(
                    "For Upstash use rediss://default:<password>@<host>:6379. If you copied the "
                    "'redis-cli --tls -u ...' command, remove the 'redis-cli --tls -u ' prefix and use rediss://."
                ),
                id="inventory.E002",
            )
        ]
    return []
