import pytest
from django.core.management import call_command
from django.core.management.base import SystemCheckError

from inventory.checks import redis_url_check


@pytest.mark.parametrize(
    ("url", "error_id"),
    [
        ("", "inventory.E001"),
        ("redis-cli --tls -u redis://default:pw@host.upstash.io:6379", "inventory.E002"),
        ("default:pw@host.upstash.io:6379", "inventory.E002"),
    ],
)
def test_bad_redis_url_is_a_system_check_error(settings, url, error_id):
    settings.REDIS_URL = url
    [error] = redis_url_check(None)
    assert error.id == error_id
    assert "pw" not in error.msg + (error.hint or "")  # never echo the secret


@pytest.mark.parametrize("url", ["redis://localhost:6379/0", "rediss://default:pw@host.upstash.io:6379"])
def test_valid_redis_urls_pass(settings, url):
    settings.REDIS_URL = url
    assert redis_url_check(None) == []


def test_bad_redis_url_fails_manage_py_check(settings):
    settings.REDIS_URL = "redis-cli --tls -u redis://x"
    with pytest.raises(SystemCheckError):
        call_command("check")
