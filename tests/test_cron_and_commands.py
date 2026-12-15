from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import call_command

from inventory.models import Product, Reservation, Stock, Warehouse

pytestmark = pytest.mark.django_db
Status = Reservation.Status
AUTH = {"HTTP_AUTHORIZATION": "Bearer test-cron-secret"}


def test_cron_requires_bearer_secret(api):
    assert api.get("/api/cron/expire").status_code == 401
    res = api.get("/api/cron/expire", HTTP_AUTHORIZATION="Bearer wrong")
    assert res.status_code == 401
    assert res.json() == {"error": "Unauthorized"}


def test_cron_fails_closed_when_secret_not_configured(api, settings):
    settings.CRON_SECRET = ""
    assert api.get("/api/cron/expire", HTTP_AUTHORIZATION="Bearer ").status_code == 401


def test_cron_releases_only_expired_pending(api, stock, make_reservation):
    expired = make_reservation(stock, expires_in=timedelta(seconds=-5))
    active = make_reservation(stock)
    confirmed = make_reservation(stock, status=Status.CONFIRMED, expires_in=timedelta(seconds=-5))

    res = api.get("/api/cron/expire", **AUTH)

    assert res.status_code == 200
    body = res.json()
    assert body["releasedCount"] == 1
    assert body["ranAt"].endswith("Z")
    for r in (expired, active, confirmed):
        r.refresh_from_db()
    assert (expired.status, active.status, confirmed.status) == (Status.RELEASED, Status.PENDING, Status.CONFIRMED)


def test_expire_reservations_command(stock, make_reservation):
    make_reservation(stock, expires_in=timedelta(seconds=-5))
    out = StringIO()
    call_command("expire_reservations", stdout=out)
    assert "Released 1 expired reservation(s)" in out.getvalue()
    assert Reservation.objects.filter(status=Status.PENDING).count() == 0


def test_seed_command_matches_original_data(stock, make_reservation):
    make_reservation(stock)
    call_command("seed", stdout=StringIO())
    call_command("seed", stdout=StringIO())  # re-runnable

    assert Warehouse.objects.count() == 3
    assert Product.objects.count() == 5
    assert Stock.objects.count() == 15
    assert Reservation.objects.count() == 0
    mumbai_sony = Stock.objects.get(product__sku="SONY-WH-XM5", warehouse__name="Mumbai Central")
    assert mumbai_sony.total_units == 12
    assert Stock.objects.get(product__sku="APPLE-MBA-M3", warehouse__name="Bangalore South").total_units == 0


def test_schema_and_docs_are_served(api):
    assert api.get("/api/schema").status_code == 200
    assert api.get("/api/docs").status_code == 200


def test_seed_if_empty_never_wipes_existing_data(stock, make_reservation):
    make_reservation(stock)
    out = StringIO()
    call_command("seed", "--if-empty", stdout=out)
    assert "skipping" in out.getvalue()
    assert Reservation.objects.count() == 1
    assert Product.objects.count() == 1


def test_seed_if_empty_seeds_a_fresh_database(db):
    call_command("seed", "--if-empty", stdout=StringIO())
    assert Product.objects.count() == 5
