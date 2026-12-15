"""Concurrency tests against real PostgreSQL and Redis.

These run with transaction=True (TransactionTestCase semantics): each thread
gets its own database connection and really commits, so row locks and the
Redis lock are exercised exactly as in production.
"""

import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
from django.db import connection
from django.test import Client

from inventory import services
from inventory.models import Reservation

pytestmark = pytest.mark.django_db(transaction=True)

THREADS = 50


def _fire_reservations(stock, n_requests, quantity=1, max_attempts=200):
    """n_requests parallel reserve calls, each retrying on 429. Returns final status codes."""
    barrier = threading.Barrier(n_requests)
    payload = {"productId": stock.product_id, "warehouseId": stock.warehouse_id, "quantity": quantity}

    def worker(_):
        client = Client()
        try:
            barrier.wait()
            for _attempt in range(max_attempts):
                res = client.post("/api/reservations", payload, content_type="application/json")
                if res.status_code != 429:
                    return res.status_code
                time.sleep(0.005)
            return 429
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=n_requests) as pool:
        return Counter(pool.map(worker, range(n_requests)))


def test_fifty_parallel_reserves_never_oversell(make_stock):
    stock = make_stock(total_units=10)

    results = _fire_reservations(stock, THREADS)

    assert results == Counter({201: 10, 409: 40}), results
    assert Reservation.objects.filter(status=Reservation.Status.PENDING).count() == 10
    assert sum(r.quantity for r in Reservation.objects.all()) == 10
    assert services.available_units(stock.product_id, stock.warehouse_id) == 0


def test_row_lock_alone_prevents_oversell(make_stock, monkeypatch):
    """Disable the Redis layer entirely: SELECT FOR UPDATE must still hold the line."""

    @contextmanager
    def no_lock(name, ttl_ms):
        yield False

    monkeypatch.setattr(services, "redis_lock", no_lock)
    stock = make_stock(total_units=10)

    results = _fire_reservations(stock, THREADS)

    assert results == Counter({201: 10, 409: 40}), results
    assert services.available_units(stock.product_id, stock.warehouse_id) == 0


@pytest.mark.parametrize("redis_layer", [True, False], ids=["redis+rowlock", "rowlock-only"])
def test_overlapping_carts_never_deadlock_or_oversell(make_stock, monkeypatch, redis_layer):
    """Half the carts are [A, B], half [B, A]. Taking locks in request order
    would deadlock; global lock ordering must give exactly 5 full carts."""
    if not redis_layer:

        @contextmanager
        def no_locks(names, ttl_ms):
            yield

        monkeypatch.setattr(services, "redis_locks", no_locks)

    a, b = make_stock(total_units=5), make_stock(total_units=5)
    line_a = {"productId": a.product_id, "warehouseId": a.warehouse_id, "quantity": 1}
    line_b = {"productId": b.product_id, "warehouseId": b.warehouse_id, "quantity": 1}
    n = 30
    barrier = threading.Barrier(n)

    def worker(i):
        client = Client()
        items = [line_a, line_b] if i % 2 else [line_b, line_a]
        try:
            barrier.wait()
            for _ in range(300):
                res = client.post("/api/reservations/batch", {"items": items}, content_type="application/json")
                if res.status_code != 429:
                    return res.status_code
                time.sleep(0.005)
            return 429
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=n) as pool:
        results = Counter(pool.map(worker, range(n)))

    assert results == Counter({201: 5, 409: 25}), results
    assert services.available_units(a.product_id, a.warehouse_id) == 0
    assert services.available_units(b.product_id, b.warehouse_id) == 0
    assert Reservation.objects.count() == 10


def test_confirm_waits_for_row_lock_and_sees_committed_status(make_stock):
    """Deterministic version of the double-confirm race.

    The main thread confirms inside an open transaction (so it keeps the
    reservation row lock). A second confirm starts meanwhile. It must block
    on SELECT ... FOR UPDATE, then see CONFIRMED and fail with 409, instead
    of reading the stale PENDING status and deducting stock a second time.
    """
    from django.db import transaction

    from inventory.exceptions import Conflict

    stock = make_stock(total_units=10)
    reservation = services.create_reservation(stock.product_id, stock.warehouse_id, 3).reservation
    outcome = {}

    def second_confirm():
        try:
            services.confirm_reservation(reservation.id)
            outcome["result"] = "confirmed"
        except Conflict as exc:
            outcome["result"] = exc.message
        finally:
            connection.close()

    worker = threading.Thread(target=second_confirm)
    with transaction.atomic():
        services.confirm_reservation(reservation.id)
        worker.start()
        time.sleep(0.5)
        assert worker.is_alive(), "second confirm should be blocked on the row lock"
    worker.join(timeout=10)

    assert outcome["result"] == "Reservation already confirmed"
    stock.refresh_from_db()
    assert stock.total_units == 7


def test_parallel_confirms_deduct_stock_once(make_stock):
    stock = make_stock(total_units=5)
    reservation = services.create_reservation(stock.product_id, stock.warehouse_id, 3).reservation
    barrier = threading.Barrier(20)

    def worker(_):
        client = Client()
        try:
            barrier.wait()
            return client.post(f"/api/reservations/{reservation.id}/confirm").status_code
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=20) as pool:
        results = Counter(pool.map(worker, range(20)))

    assert results == Counter({200: 1, 409: 19}), results
    stock.refresh_from_db()
    assert stock.total_units == 2
