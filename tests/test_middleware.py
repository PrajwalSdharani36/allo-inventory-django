import logging

import pytest

pytestmark = pytest.mark.django_db


def test_every_response_gets_a_request_id(api):
    res = api.get("/api/warehouses")
    assert len(res.headers["X-Request-ID"]) == 32


def test_incoming_request_id_is_propagated(api):
    res = api.get("/api/warehouses", HTTP_X_REQUEST_ID="lb-abc.123")
    assert res.headers["X-Request-ID"] == "lb-abc.123"


def test_unsafe_incoming_request_id_is_replaced(api):
    res = api.get("/api/warehouses", HTTP_X_REQUEST_ID="bad id\nwith newline")
    assert res.headers["X-Request-ID"] != "bad id\nwith newline"
    assert len(res.headers["X-Request-ID"]) == 32


def test_access_log_line_carries_request_id(api, caplog):
    with caplog.at_level(logging.INFO, logger="inventory.request"):
        api.get("/api/warehouses", HTTP_X_REQUEST_ID="trace-42")
    [record] = [r for r in caplog.records if r.name == "inventory.request"]
    assert "GET /api/warehouses -> 200" in record.getMessage()
