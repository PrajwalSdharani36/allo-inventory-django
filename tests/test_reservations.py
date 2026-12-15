from datetime import timedelta

import pytest
from django.utils import timezone

from inventory import services
from inventory.models import Reservation, Stock

pytestmark = pytest.mark.django_db
Status = Reservation.Status


# ---------------------------------------------------------------- create


def test_reserve_returns_201_with_reservation(reserve, stock):
    before = timezone.now()
    res = reserve(stock, quantity=2)

    assert res.status_code == 201
    body = res.json()
    assert body["status"] == "PENDING"
    assert body["quantity"] == 2
    assert body["productId"] == stock.product_id
    assert body["productSku"] == stock.product.sku
    assert body["warehouseName"] == stock.warehouse.name
    assert body["priceInCents"] == stock.product.price_in_cents
    reservation = Reservation.objects.get(pk=body["id"])
    ttl = (reservation.expires_at - before).total_seconds()
    assert 599 <= ttl <= 601
    assert "X-Idempotent-Replayed" not in res.headers


def test_reservation_ttl_is_configurable(reserve, stock, settings):
    settings.RESERVATION_TTL_SECONDS = 30
    body = reserve(stock).json()
    reservation = Reservation.objects.get(pk=body["id"])
    assert (reservation.expires_at - reservation.created_at).total_seconds() == pytest.approx(30, abs=1)


@pytest.mark.parametrize(
    ("payload", "field"),
    [
        ({"warehouseId": "w", "quantity": 1}, "productId"),
        ({"productId": "", "warehouseId": "w", "quantity": 1}, "productId"),
        ({"productId": 123, "warehouseId": "w", "quantity": 1}, "productId"),
        ({"productId": "p", "quantity": 1}, "warehouseId"),
        ({"productId": "p", "warehouseId": "w"}, "quantity"),
        ({"productId": "p", "warehouseId": "w", "quantity": 0}, "quantity"),
        ({"productId": "p", "warehouseId": "w", "quantity": 11}, "quantity"),
        ({"productId": "p", "warehouseId": "w", "quantity": "2"}, "quantity"),
        ({"productId": "p", "warehouseId": "w", "quantity": 1.5}, "quantity"),
        ({"productId": "p", "warehouseId": "w", "quantity": True}, "quantity"),
    ],
)
def test_reserve_invalid_body_returns_400(api, payload, field):
    res = api.post("/api/reservations", payload, format="json")
    assert res.status_code == 400
    body = res.json()
    assert body["error"] == "Invalid request"
    assert field in body["details"]["fieldErrors"]
    assert Reservation.objects.count() == 0


def test_reserve_malformed_json_returns_400(api):
    res = api.post("/api/reservations", "{not json", content_type="application/json")
    assert res.status_code == 400
    assert res.json()["details"]["formErrors"] == ["Malformed JSON body"]


def test_reserve_non_object_body_returns_400(api):
    res = api.post("/api/reservations", [1, 2], format="json")
    assert res.status_code == 400
    assert res.json()["details"]["formErrors"]


def test_reserve_unknown_product_returns_404(api, stock):
    res = api.post(
        "/api/reservations", {"productId": "nope", "warehouseId": stock.warehouse_id, "quantity": 1}, format="json"
    )
    assert res.status_code == 404
    assert res.json() == {"error": "Product not available in this warehouse"}


def test_reserve_unknown_warehouse_returns_404(api, stock):
    res = api.post(
        "/api/reservations", {"productId": stock.product_id, "warehouseId": "nope", "quantity": 1}, format="json"
    )
    assert res.status_code == 404


def test_reserve_insufficient_stock_returns_409(reserve, stock):
    assert reserve(stock, quantity=4).status_code == 201

    res = reserve(stock, quantity=2)

    assert res.status_code == 409
    assert res.json() == {"error": "Only 1 unit(s) available", "available": 1}
    assert Reservation.objects.count() == 1


def test_lock_contention_returns_429_with_retry_after(reserve, stock, redis_db):
    lock_key = f"lock:reserve:{stock.product_id}:{stock.warehouse_id}"
    redis_db.set(lock_key, "someone-else", px=5000)

    res = reserve(stock)

    assert res.status_code == 429
    assert res.headers["Retry-After"] == "1"
    assert res.json() == {"error": "Too many concurrent requests, please retry"}
    # We must never delete a lock we don't own.
    assert redis_db.get(lock_key) == "someone-else"
    assert Reservation.objects.count() == 0


def test_lock_is_released_after_request(reserve, stock, redis_db):
    reserve(stock)
    reserve(stock, quantity=100)  # 400 path never touches the lock
    reserve(stock, quantity=10)  # 409 path: lock released in finally
    assert redis_db.keys("lock:*") == []


def test_expired_reservation_does_not_count_against_stock(reserve, stock, make_reservation):
    make_reservation(stock, quantity=5, expires_in=timedelta(seconds=-1))
    assert services.available_units(stock.product_id, stock.warehouse_id) == 5

    res = reserve(stock, quantity=5)

    assert res.status_code == 201


def test_reserve_still_correct_when_redis_is_down(reserve, stock, settings):
    """Layer 2 (row lock) keeps us correct even with no Redis at all."""
    from inventory import redis_client

    settings.REDIS_URL = "redis://localhost:1/0"  # nothing listens here
    redis_client._client = None

    assert reserve(stock, quantity=5).status_code == 201
    assert reserve(stock, quantity=1).status_code == 409


# ---------------------------------------------------------------- idempotency


def test_reserve_idempotency_key_replays_without_side_effects(reserve, stock):
    first = reserve(stock, quantity=2, key="order-123")
    second = reserve(stock, quantity=2, key="order-123")

    assert first.status_code == second.status_code == 201
    assert second.headers["X-Idempotent-Replayed"] == "true"
    assert "X-Idempotent-Replayed" not in first.headers
    assert second.json() == first.json()
    assert Reservation.objects.count() == 1
    assert services.available_units(stock.product_id, stock.warehouse_id) == 3


def test_reserve_replay_falls_back_to_db_when_cache_is_gone(reserve, stock, redis_db):
    first = reserve(stock, key="order-456")
    redis_db.flushdb()

    second = reserve(stock, key="order-456")

    assert second.status_code == 201
    assert second.headers["X-Idempotent-Replayed"] == "true"
    assert second.json()["id"] == first.json()["id"]
    assert Reservation.objects.count() == 1


def test_failed_reserve_is_not_cached(reserve, make_stock, redis_db):
    stock = make_stock(total_units=0)
    assert reserve(stock, key="k").status_code == 409
    Stock.objects.filter(pk=stock.pk).update(total_units=1)
    assert reserve(stock, key="k").status_code == 201


def test_idempotency_key_too_long_is_400(reserve, stock):
    assert reserve(stock, key="x" * 256).status_code == 400


# ---------------------------------------------------------------- get


def test_get_reservation(api, reserve, stock):
    created = reserve(stock).json()
    res = api.get(f"/api/reservations/{created['id']}")
    assert res.status_code == 200
    assert res.json() == created


def test_get_unknown_reservation_returns_404(api):
    res = api.get("/api/reservations/does-not-exist")
    assert res.status_code == 404
    assert res.json() == {"error": "Not found"}


# ---------------------------------------------------------------- confirm


def test_confirm_deducts_stock_permanently(api, reserve, stock):
    rid = reserve(stock, quantity=2).json()["id"]

    res = api.post(f"/api/reservations/{rid}/confirm")

    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "CONFIRMED"
    assert body["quantity"] == 2
    assert body["productName"] == stock.product.name
    assert body["confirmedAt"].endswith("Z")
    stock.refresh_from_db()
    assert stock.total_units == 3
    # Units moved from "held" to "sold": availability is unchanged.
    assert services.available_units(stock.product_id, stock.warehouse_id) == 3


def test_confirm_unknown_returns_404(api):
    assert api.post("/api/reservations/nope/confirm").status_code == 404


def test_confirm_twice_returns_409(api, reserve, stock):
    rid = reserve(stock).json()["id"]
    api.post(f"/api/reservations/{rid}/confirm")

    res = api.post(f"/api/reservations/{rid}/confirm")

    assert res.status_code == 409
    assert res.json() == {"error": "Reservation already confirmed"}
    stock.refresh_from_db()
    assert stock.total_units == 4


def test_confirm_released_returns_409(api, reserve, stock):
    rid = reserve(stock).json()["id"]
    api.post(f"/api/reservations/{rid}/release")

    res = api.post(f"/api/reservations/{rid}/confirm")

    assert res.status_code == 409
    assert res.json() == {"error": "Reservation was released or cancelled"}


def test_confirm_expired_returns_410_and_marks_released(api, stock, make_reservation):
    reservation = make_reservation(stock, quantity=2, expires_in=timedelta(seconds=-1))

    res = api.post(f"/api/reservations/{reservation.id}/confirm")

    assert res.status_code == 410
    assert res.json() == {"error": "Reservation has expired"}
    reservation.refresh_from_db()
    assert reservation.status == Status.RELEASED  # committed, not rolled back
    stock.refresh_from_db()
    assert stock.total_units == 5


def test_confirm_idempotency_key_replays(api, reserve, stock):
    rid = reserve(stock, quantity=2).json()["id"]

    first = api.post(f"/api/reservations/{rid}/confirm", HTTP_IDEMPOTENCY_KEY="pay-1")
    second = api.post(f"/api/reservations/{rid}/confirm", HTTP_IDEMPOTENCY_KEY="pay-1")

    assert first.status_code == second.status_code == 200
    assert second.headers["X-Idempotent-Replayed"] == "true"
    assert second.json() == first.json()
    stock.refresh_from_db()
    assert stock.total_units == 3  # deducted once


def test_idempotency_keys_are_scoped_per_endpoint(api, reserve, stock):
    rid = reserve(stock, key="same-key").json()["id"]
    res = api.post(f"/api/reservations/{rid}/confirm", HTTP_IDEMPOTENCY_KEY="same-key")
    assert res.status_code == 200
    assert "X-Idempotent-Replayed" not in res.headers
    assert res.json()["status"] == "CONFIRMED"


# ---------------------------------------------------------------- release


def test_release_frees_stock(api, reserve, stock):
    rid = reserve(stock, quantity=5).json()["id"]
    assert services.available_units(stock.product_id, stock.warehouse_id) == 0

    res = api.post(f"/api/reservations/{rid}/release")

    assert res.status_code == 200
    body = res.json()
    assert body["id"] == rid
    assert body["status"] == "RELEASED"
    assert body["releasedAt"].endswith("Z")
    assert services.available_units(stock.product_id, stock.warehouse_id) == 5


def test_release_is_idempotent(api, reserve, stock):
    rid = reserve(stock).json()["id"]
    api.post(f"/api/reservations/{rid}/release")
    res = api.post(f"/api/reservations/{rid}/release")
    assert res.status_code == 200
    assert res.json()["status"] == "RELEASED"


def test_release_confirmed_returns_409(api, reserve, stock):
    rid = reserve(stock).json()["id"]
    api.post(f"/api/reservations/{rid}/confirm")

    res = api.post(f"/api/reservations/{rid}/release")

    assert res.status_code == 409
    assert res.json() == {"error": "Cannot release a confirmed reservation"}


def test_release_unknown_returns_404(api):
    res = api.post("/api/reservations/nope/release")
    assert res.status_code == 404
    assert res.json() == {"error": "Reservation not found"}


# ---------------------------------------------------------------- misc


def test_wrong_method_returns_json_405(api):
    res = api.delete("/api/products")
    assert res.status_code == 405
    assert "error" in res.json()
