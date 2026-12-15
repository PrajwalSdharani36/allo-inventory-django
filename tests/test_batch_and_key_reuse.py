"""Cart (multi-item) reservations and Idempotency-Key misuse detection."""

import pytest

from inventory import services
from inventory.models import Reservation

pytestmark = pytest.mark.django_db
URL = "/api/reservations/batch"


def line(stock, quantity=1):
    return {"productId": stock.product_id, "warehouseId": stock.warehouse_id, "quantity": quantity}


def available(stock):
    return services.available_units(stock.product_id, stock.warehouse_id)


@pytest.fixture
def cart_post(api):
    def _post(items, key=None):
        headers = {"HTTP_IDEMPOTENCY_KEY": key} if key else {}
        return api.post(URL, {"items": items}, format="json", **headers)

    return _post


# ---------------------------------------------------------------- batch


def test_batch_reserves_every_line(cart_post, make_stock):
    a, b = make_stock(total_units=5), make_stock(total_units=3)

    res = cart_post([line(a, 2), line(b, 3)])

    assert res.status_code == 201
    body = res.json()["reservations"]
    assert [(r["productId"], r["quantity"], r["status"]) for r in body] == [
        (a.product_id, 2, "PENDING"),
        (b.product_id, 3, "PENDING"),
    ]
    assert (available(a), available(b)) == (3, 0)


def test_batch_is_all_or_nothing(cart_post, make_stock):
    a, b = make_stock(total_units=5), make_stock(total_units=1)

    res = cart_post([line(a, 2), line(b, 2)])

    assert res.status_code == 409
    assert res.json() == {
        "error": "Only 1 unit(s) available",
        "available": 1,
        "productId": b.product_id,
        "warehouseId": b.warehouse_id,
    }
    assert Reservation.objects.count() == 0
    assert available(a) == 5


def test_batch_unknown_pair_returns_404_naming_it(cart_post, make_stock):
    a = make_stock()
    res = cart_post([line(a), {"productId": "nope", "warehouseId": a.warehouse_id, "quantity": 1}])
    assert res.status_code == 404
    assert res.json()["productId"] == "nope"
    assert Reservation.objects.count() == 0


@pytest.mark.parametrize(
    ("items", "field"),
    [
        ([], "items"),
        ("not-a-list", "items"),
        ([{"productId": "p", "warehouseId": "w", "quantity": 1}] * 2, "items"),
        ([{"productId": "p", "warehouseId": "w", "quantity": 0}], "items.0.quantity"),
        ([{"productId": f"p{i}", "warehouseId": "w", "quantity": 1} for i in range(21)], "items"),
    ],
)
def test_batch_validation(cart_post, items, field):
    res = cart_post(items)
    assert res.status_code == 400
    assert field in res.json()["details"]["fieldErrors"], res.json()


def test_batch_lock_contention_releases_locks_it_took(cart_post, make_stock, redis_db):
    a, b = make_stock(), make_stock()
    names = sorted([f"lock:reserve:{s.product_id}:{s.warehouse_id}" for s in (a, b)])
    redis_db.set(names[1], "someone-else", px=5000)  # the second lock in sort order is busy

    res = cart_post([line(a), line(b)])

    assert res.status_code == 429
    assert res.headers["Retry-After"] == "1"
    assert redis_db.get(names[0]) is None  # the first lock was released again
    assert redis_db.get(names[1]) == "someone-else"
    assert Reservation.objects.count() == 0


def test_batch_idempotent_replay(cart_post, make_stock, redis_db):
    a, b = make_stock(total_units=5), make_stock(total_units=5)
    first = cart_post([line(a, 2), line(b, 1)], key="cart-1")
    second = cart_post([line(a, 2), line(b, 1)], key="cart-1")
    redis_db.flushdb()  # DB backstop path
    third = cart_post([line(a, 2), line(b, 1)], key="cart-1")

    assert first.status_code == second.status_code == third.status_code == 201
    assert second.headers["X-Idempotent-Replayed"] == third.headers["X-Idempotent-Replayed"] == "true"
    assert second.json() == first.json()
    assert [r["id"] for r in third.json()["reservations"]] == [r["id"] for r in first.json()["reservations"]]
    assert Reservation.objects.count() == 2


@pytest.mark.parametrize("flush_cache", [False, True])
def test_batch_key_reuse_with_different_cart_is_422(cart_post, make_stock, redis_db, flush_cache):
    a, b = make_stock(total_units=5), make_stock(total_units=5)
    assert cart_post([line(a, 1), line(b, 1)], key="cart-2").status_code == 201
    if flush_cache:
        redis_db.flushdb()

    assert cart_post([line(a, 2), line(b, 1)], key="cart-2").status_code == 422
    assert cart_post([line(a, 1)], key="cart-2").status_code == 422  # shorter cart
    assert Reservation.objects.count() == 2


# ---------------------------------------------------------------- key reuse (single endpoints)


@pytest.mark.parametrize("flush_cache", [False, True])
def test_reserve_key_reuse_with_different_body_is_422(reserve, make_stock, redis_db, flush_cache):
    stock = make_stock(total_units=5)
    assert reserve(stock, quantity=1, key="k-1").status_code == 201
    if flush_cache:
        redis_db.flushdb()

    res = reserve(stock, quantity=2, key="k-1")

    assert res.status_code == 422
    assert res.json() == {"error": "Idempotency-Key was already used with a different request"}
    assert Reservation.objects.count() == 1


def test_confirm_key_reuse_on_another_reservation_is_422(api, reserve, make_stock):
    stock = make_stock(total_units=5)
    r1, r2 = reserve(stock).json()["id"], reserve(stock).json()["id"]
    assert api.post(f"/api/reservations/{r1}/confirm", HTTP_IDEMPOTENCY_KEY="pay-9").status_code == 200

    res = api.post(f"/api/reservations/{r2}/confirm", HTTP_IDEMPOTENCY_KEY="pay-9")

    assert res.status_code == 422
    assert Reservation.objects.get(pk=r2).status == "PENDING"
