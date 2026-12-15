"""Business logic for stock availability and the reservation lifecycle.

Views stay thin: they validate input, call one function here and serialize
the result. Every rule below mirrors the original Next.js API.

Availability (lazy expiry):
    available = Stock.total_units
                - SUM(quantity) of PENDING reservations with expires_at > now

So an expired reservation stops counting against stock the instant it
expires, whether or not the cleanup cron has run.

Concurrency for POST /api/reservations, two layers:
    1. Redis lock per (product, warehouse): SET NX PX with a random token,
       released with a Lua compare-and-delete. Busy -> 429. This keeps a
       thundering herd away from the database.
    2. transaction.atomic() + SELECT ... FOR UPDATE on the Stock row, then
       recompute availability and insert. This is the correctness guarantee,
       and it holds even if Redis is down or the lock TTL elapses.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F, Prefetch, Q, Sum
from django.utils import timezone

from .exceptions import (
    Conflict,
    Expired,
    IdempotencyKeyReused,
    InsufficientStock,
    LockContention,
    NotFound,
)
from .models import Product, Reservation, Stock, Warehouse
from .redis_client import LockNotAcquired, redis_lock, redis_locks

logger = logging.getLogger(__name__)

Status = Reservation.Status


# --------------------------------------------------------------------------
# Availability
# --------------------------------------------------------------------------

def _active_reservations(now: datetime):
    return Reservation.objects.filter(status=Status.PENDING, expires_at__gt=now)


def actively_reserved_units(product_id: str, warehouse_id: str, now: datetime | None = None) -> int:
    now = now or timezone.now()
    total = (
        _active_reservations(now)
        .filter(product_id=product_id, warehouse_id=warehouse_id)
        .aggregate(total=Sum("quantity"))["total"]
    )
    return total or 0


def available_units(product_id: str, warehouse_id: str, now: datetime | None = None) -> int:
    """Live available units for one (product, warehouse) pair (floored at 0)."""
    now = now or timezone.now()
    stock = Stock.objects.filter(product_id=product_id, warehouse_id=warehouse_id).first()
    if stock is None:
        return 0
    return max(0, stock.total_units - actively_reserved_units(product_id, warehouse_id, now))


@dataclass(frozen=True)
class StockAvailability:
    warehouse: Warehouse
    total_units: int
    reserved_units: int
    available_units: int


@dataclass(frozen=True)
class ProductAvailability:
    product: Product
    stocks: list[StockAvailability]


def list_products_with_availability() -> list[ProductAvailability]:
    """All products (by name) with live availability per warehouse.

    Three queries in total regardless of catalogue size (the original ran
    one aggregate per stock row).
    """
    now = timezone.now()
    products = Product.objects.order_by("name").prefetch_related(
        Prefetch("stocks", queryset=Stock.objects.select_related("warehouse").order_by("warehouse__name"))
    )
    reserved = {
        (row["product_id"], row["warehouse_id"]): row["total"]
        for row in _active_reservations(now)
        .values("product_id", "warehouse_id")
        .annotate(total=Sum("quantity"))
    }

    result = []
    for product in products:
        stocks = []
        for stock in product.stocks.all():
            held = reserved.get((product.id, stock.warehouse_id), 0)
            stocks.append(
                StockAvailability(
                    warehouse=stock.warehouse,
                    total_units=stock.total_units,
                    reserved_units=held,
                    available_units=max(0, stock.total_units - held),
                )
            )
        result.append(ProductAvailability(product=product, stocks=stocks))
    return result


def list_warehouses():
    return Warehouse.objects.order_by("name")


# --------------------------------------------------------------------------
# Reservations
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class ReserveResult:
    reservation: Reservation
    replayed: bool


def get_reservation(reservation_id: str) -> Reservation:
    reservation = (
        Reservation.objects.select_related("product", "warehouse").filter(pk=reservation_id).first()
    )
    if reservation is None:
        raise NotFound("Not found")
    return reservation


def _find_by_idempotency_key(key: str | None) -> Reservation | None:
    if not key:
        return None
    return Reservation.objects.select_related("product", "warehouse").filter(idempotency_key=key).first()


def _replay(existing: Reservation, product_id: str, warehouse_id: str, quantity: int) -> ReserveResult:
    """Replay a stored reservation, but only for the same request."""
    if (existing.product_id, existing.warehouse_id, existing.quantity) != (product_id, warehouse_id, quantity):
        raise IdempotencyKeyReused()
    return ReserveResult(existing, replayed=True)


def create_reservation(
    product_id: str,
    warehouse_id: str,
    quantity: int,
    idempotency_key: str | None = None,
) -> ReserveResult:
    """Hold ``quantity`` units for RESERVATION_TTL_SECONDS.

    Raises NotFound (no stock row for the pair), InsufficientStock (409) or
    LockContention (429).

    The Redis response cache handles most idempotent replays before we get
    here. The DB unique constraint on idempotency_key is the backstop for
    when the cache entry is gone or two requests with the same key race.
    """
    existing = _find_by_idempotency_key(idempotency_key)
    if existing is not None:
        return _replay(existing, product_id, warehouse_id, quantity)

    try:
        with redis_lock(_lock_name(product_id, warehouse_id), settings.LOCK_TTL_MS):
            return _create_reservation_locked(product_id, warehouse_id, quantity, idempotency_key)
    except LockNotAcquired:
        raise LockContention(retry_after_seconds=1) from None
    except IntegrityError:
        # Same Idempotency-Key raced in on a different (product, warehouse)
        # lock and won. Replay its result instead of failing.
        existing = _find_by_idempotency_key(idempotency_key)
        if existing is not None:
            return _replay(existing, product_id, warehouse_id, quantity)
        raise


def _lock_name(product_id: str, warehouse_id: str) -> str:
    return f"reserve:{product_id}:{warehouse_id}"


def _create_reservation_locked(
    product_id: str,
    warehouse_id: str,
    quantity: int,
    idempotency_key: str | None,
) -> ReserveResult:
    now = timezone.now()
    with transaction.atomic():
        # Row lock on the Stock row only (of=("self",)), not on the joined
        # product/warehouse rows.
        stock = (
            Stock.objects.select_for_update(of=("self",))
            .select_related("product", "warehouse")
            .filter(product_id=product_id, warehouse_id=warehouse_id)
            .first()
        )
        if stock is None:
            raise NotFound("Product not available in this warehouse")

        existing = _find_by_idempotency_key(idempotency_key)
        if existing is not None:
            return _replay(existing, product_id, warehouse_id, quantity)

        available = stock.total_units - actively_reserved_units(product_id, warehouse_id, now)
        if available < quantity:
            raise InsufficientStock(available)

        reservation = Reservation.objects.create(
            product=stock.product,
            warehouse=stock.warehouse,
            quantity=quantity,
            status=Status.PENDING,
            expires_at=now + timedelta(seconds=settings.RESERVATION_TTL_SECONDS),
            idempotency_key=idempotency_key or None,
        )
    logger.info("Reserved %s x%s at %s -> %s", product_id, quantity, warehouse_id, reservation.id)
    return ReserveResult(reservation, replayed=False)


# --------------------------------------------------------------------------
# Multi-item (cart) reservations
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class CartItem:
    product_id: str
    warehouse_id: str
    quantity: int


@dataclass(frozen=True)
class BatchReserveResult:
    reservations: list[Reservation]
    replayed: bool


def _batch_key(idempotency_key: str, index: int) -> str:
    return f"batch:{idempotency_key}:{index}"


def _find_batch(idempotency_key: str | None, items: list[CartItem]) -> BatchReserveResult | None:
    if not idempotency_key:
        return None
    keys = [_batch_key(idempotency_key, i) for i in range(len(items))]
    # One extra key: if it exists, the key was first used for a longer cart.
    probe = [*keys, _batch_key(idempotency_key, len(items))]
    found = {
        r.idempotency_key: r
        for r in Reservation.objects.select_related("product", "warehouse").filter(idempotency_key__in=probe)
    }
    if not found:
        return None
    ordered = [found.get(k) for k in keys]
    if len(found) != len(items) or any(
        r is None or (r.product_id, r.warehouse_id, r.quantity) != (i.product_id, i.warehouse_id, i.quantity)
        for r, i in zip(ordered, items)
    ):
        raise IdempotencyKeyReused()
    return BatchReserveResult(ordered, replayed=True)


def create_batch_reservation(items: list[CartItem], idempotency_key: str | None = None) -> BatchReserveResult:
    """Reserve every line of a cart, or nothing at all.

    A quick-commerce order usually has several items, so a partial hold is
    worse than none: the customer can't check out, and the held units are
    blocked for everyone else until they expire.

    Deadlock safety: two carts that share items, say [A, B] and [B, A],
    must never wait on each other. Both layers therefore take their locks in
    one global order, sorted by (product_id, warehouse_id) for Redis and by
    Stock.id for the row locks.
    """
    existing = _find_batch(idempotency_key, items)
    if existing is not None:
        return existing

    names = sorted({_lock_name(i.product_id, i.warehouse_id) for i in items})
    try:
        with redis_locks(names, settings.LOCK_TTL_MS):
            return _create_batch_locked(items, idempotency_key)
    except LockNotAcquired:
        raise LockContention(retry_after_seconds=1) from None
    except IntegrityError:
        existing = _find_batch(idempotency_key, items)
        if existing is not None:
            return existing
        raise


def _create_batch_locked(items: list[CartItem], idempotency_key: str | None) -> BatchReserveResult:
    now = timezone.now()
    pairs = {(i.product_id, i.warehouse_id) for i in items}
    pair_filter = Q()
    for product_id, warehouse_id in pairs:
        pair_filter |= Q(product_id=product_id, warehouse_id=warehouse_id)

    with transaction.atomic():
        # One statement, rows locked in Stock.id order: a consistent global
        # order across all transactions, so overlapping carts can't deadlock.
        stocks = {
            (s.product_id, s.warehouse_id): s
            for s in Stock.objects.select_for_update(of=("self",))
            .select_related("product", "warehouse")
            .filter(pair_filter)
            .order_by("id")
        }
        missing = [i for i in items if (i.product_id, i.warehouse_id) not in stocks]
        if missing:
            raise NotFound(
                "Product not available in this warehouse",
                extra={"productId": missing[0].product_id, "warehouseId": missing[0].warehouse_id},
            )

        existing = _find_batch(idempotency_key, items)
        if existing is not None:
            return existing

        held = {
            (row["product_id"], row["warehouse_id"]): row["total"]
            for row in _active_reservations(now)
            .filter(pair_filter)
            .values("product_id", "warehouse_id")
            .annotate(total=Sum("quantity"))
        }
        for item in items:
            pair = (item.product_id, item.warehouse_id)
            available = stocks[pair].total_units - held.get(pair, 0)
            if available < item.quantity:
                error = InsufficientStock(available)
                error.extra.update({"productId": item.product_id, "warehouseId": item.warehouse_id})
                raise error

        expires_at = now + timedelta(seconds=settings.RESERVATION_TTL_SECONDS)
        reservations = Reservation.objects.bulk_create(
            Reservation(
                product=stocks[(i.product_id, i.warehouse_id)].product,
                warehouse=stocks[(i.product_id, i.warehouse_id)].warehouse,
                quantity=i.quantity,
                status=Status.PENDING,
                expires_at=expires_at,
                idempotency_key=_batch_key(idempotency_key, n) if idempotency_key else None,
            )
            for n, i in enumerate(items)
        )
    logger.info("Reserved cart of %s line(s): %s", len(reservations), [r.id for r in reservations])
    return BatchReserveResult(reservations, replayed=False)


def confirm_reservation(reservation_id: str) -> Reservation:
    """PENDING -> CONFIRMED and permanently deduct the units from Stock.

    404 if missing, 409 if not PENDING, 410 if expired (and the reservation
    is marked RELEASED, and that change is committed).
    """
    now = timezone.now()
    expired = False
    with transaction.atomic():
        # Row lock so two concurrent confirms can't both deduct stock.
        reservation = (
            Reservation.objects.select_for_update(of=("self",))
            .select_related("product", "warehouse")
            .filter(pk=reservation_id)
            .first()
        )
        if reservation is None:
            raise NotFound("Reservation not found")
        if reservation.status == Status.CONFIRMED:
            raise Conflict("Reservation already confirmed")
        if reservation.status == Status.RELEASED:
            raise Conflict("Reservation was released or cancelled")

        if reservation.expires_at <= now:
            reservation.status = Status.RELEASED
            reservation.save(update_fields=["status", "updated_at"])
            expired = True
        else:
            try:
                with transaction.atomic():
                    Stock.objects.filter(
                        product_id=reservation.product_id, warehouse_id=reservation.warehouse_id
                    ).update(total_units=F("total_units") - reservation.quantity, updated_at=now)
            except IntegrityError:
                # total_units would go negative (stock was lowered by hand
                # below what is reserved). The CheckConstraint refuses it.
                raise Conflict("Insufficient stock to confirm this reservation") from None
            reservation.status = Status.CONFIRMED
            reservation.save(update_fields=["status", "updated_at"])

    # Raised outside the atomic block so the RELEASED update is committed.
    # (The original threw inside its transaction and rolled that back.)
    if expired:
        raise Expired("Reservation has expired")
    logger.info("Confirmed %s", reservation.id)
    return reservation


def release_reservation(reservation_id: str) -> Reservation:
    """PENDING -> RELEASED. Idempotent for RELEASED, 409 for CONFIRMED."""
    with transaction.atomic():
        reservation = Reservation.objects.select_for_update().filter(pk=reservation_id).first()
        if reservation is None:
            raise NotFound("Reservation not found")
        if reservation.status == Status.CONFIRMED:
            raise Conflict("Cannot release a confirmed reservation")
        if reservation.status == Status.PENDING:
            reservation.status = Status.RELEASED
            reservation.save(update_fields=["status", "updated_at"])
    return reservation


def expire_reservations(now: datetime | None = None) -> int:
    """Mark PENDING reservations past expires_at as RELEASED. Returns the count.

    Pure housekeeping: availability already ignores expired reservations.
    """
    now = now or timezone.now()
    count = Reservation.objects.filter(status=Status.PENDING, expires_at__lt=now).update(
        status=Status.RELEASED, updated_at=now
    )
    if count:
        logger.info("Released %s expired reservation(s)", count)
    return count
