import itertools
import os
from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from inventory import redis_client
from inventory.models import Product, Reservation, Stock, Warehouse

# Tests use their own Redis logical DB so they never wipe dev data.
TEST_REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://localhost:6379/15")

_seq = itertools.count()


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    # The manifest storage needs `collectstatic` first; tests don't run it.
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


@pytest.fixture(autouse=True)
def redis_db(settings):
    settings.REDIS_URL = TEST_REDIS_URL
    settings.CRON_SECRET = "test-cron-secret"
    redis_client._client = None
    client = redis_client.get_redis()
    client.flushdb()
    yield client
    client.flushdb()
    redis_client._client = None


@pytest.fixture
def api():
    return APIClient()


@pytest.fixture
def make_stock(db):
    def _make(total_units=10, product_name=None, warehouse_name=None):
        n = next(_seq)
        product = Product.objects.create(
            name=product_name or f"Product {n}", sku=f"SKU-{n}", price_in_cents=1000 + n
        )
        warehouse = Warehouse.objects.create(name=warehouse_name or f"Warehouse {n}", location="Test City")
        return Stock.objects.create(product=product, warehouse=warehouse, total_units=total_units)

    return _make


@pytest.fixture
def stock(make_stock):
    return make_stock(total_units=5)


@pytest.fixture
def reserve(api):
    def _reserve(stock, quantity=1, key=None):
        headers = {"HTTP_IDEMPOTENCY_KEY": key} if key else {}
        return api.post(
            "/api/reservations",
            {"productId": stock.product_id, "warehouseId": stock.warehouse_id, "quantity": quantity},
            format="json",
            **headers,
        )

    return _reserve


@pytest.fixture
def make_reservation(db):
    def _make(stock, quantity=1, status=Reservation.Status.PENDING, expires_in=timedelta(minutes=10)):
        return Reservation.objects.create(
            product_id=stock.product_id,
            warehouse_id=stock.warehouse_id,
            quantity=quantity,
            status=status,
            expires_at=timezone.now() + expires_in,
        )

    return _make
