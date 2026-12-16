from io import StringIO

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError

from inventory.models import Product, Reservation, Stock

pytestmark = pytest.mark.django_db
STRONG = "Correct-Horse-Battery-42"


def _env(monkeypatch, username="paddu", password=STRONG):
    monkeypatch.setenv("DJANGO_SUPERUSER_USERNAME", username)
    monkeypatch.setenv("DJANGO_SUPERUSER_PASSWORD", password)
    monkeypatch.setenv("DJANGO_SUPERUSER_EMAIL", "paddu@example.com")


def test_ensure_superuser_creates_admin_once(monkeypatch):
    _env(monkeypatch)
    out = StringIO()
    call_command("ensure_superuser", stdout=out)
    call_command("ensure_superuser", stdout=out)
    user = get_user_model().objects.get(username="paddu")
    assert user.is_superuser
    assert user.check_password(STRONG)
    assert "already exists" in out.getvalue()
    assert STRONG not in out.getvalue()


def test_ensure_superuser_never_overwrites_a_changed_password(monkeypatch):
    _env(monkeypatch)
    call_command("ensure_superuser", stdout=StringIO())
    user = get_user_model().objects.get(username="paddu")
    user.set_password("Changed-In-Admin-99")
    user.save()
    call_command("ensure_superuser", stdout=StringIO())
    user.refresh_from_db()
    assert user.check_password("Changed-In-Admin-99")


def test_ensure_superuser_skips_without_env(monkeypatch):
    monkeypatch.delenv("DJANGO_SUPERUSER_USERNAME", raising=False)
    monkeypatch.delenv("DJANGO_SUPERUSER_PASSWORD", raising=False)
    out = StringIO()
    call_command("ensure_superuser", stdout=out)
    assert "skipping" in out.getvalue()
    assert not get_user_model().objects.exists()


def test_ensure_superuser_rejects_weak_password(monkeypatch):
    _env(monkeypatch, password="qwerty123")
    with pytest.raises(CommandError, match="too weak") as exc:
        call_command("ensure_superuser", stdout=StringIO())
    assert "qwerty123" not in str(exc.value)  # the value itself is never echoed
    assert not get_user_model().objects.exists()


@pytest.fixture
def admin_client(client):
    get_user_model().objects.create_superuser("admin", "a@example.com", STRONG)
    client.login(username="admin", password=STRONG)
    return client


@pytest.mark.parametrize(
    "url",
    [
        "/admin/",
        "/admin/inventory/product/",
        "/admin/inventory/product/add/",
        "/admin/inventory/stock/",
        "/admin/inventory/warehouse/",
        "/admin/inventory/reservation/",
    ],
)
def test_admin_pages_load(admin_client, stock, url):
    assert admin_client.get(url).status_code == 200


def test_admin_product_change_page_shows_live_availability(admin_client, stock, make_reservation):
    make_reservation(stock, quantity=2)
    html = admin_client.get(f"/admin/inventory/product/{stock.product_id}/change/").content.decode()
    assert "Stock per warehouse" in html
    assert "Available now" in html


def test_admin_can_add_a_product_with_stock(admin_client, stock):
    warehouse = stock.warehouse
    res = admin_client.post(
        "/admin/inventory/product/add/",
        {
            "name": "Boat Rockerz 450",
            "sku": "BOAT-RKZ-450",
            "price_in_cents": 149900,
            "description": "Wireless headphones",
            "image_url": "",
            "stocks-TOTAL_FORMS": "1",
            "stocks-INITIAL_FORMS": "0",
            "stocks-MIN_NUM_FORMS": "0",
            "stocks-MAX_NUM_FORMS": "1000",
            "stocks-0-warehouse": warehouse.id,
            "stocks-0-total_units": "7",
        },
    )
    assert res.status_code == 302, res.content.decode()[:2000]
    product = Product.objects.get(sku="BOAT-RKZ-450")
    assert Stock.objects.get(product=product).total_units == 7


def test_admin_release_action(admin_client, stock, make_reservation):
    reservation = make_reservation(stock)
    admin_client.post(
        "/admin/inventory/reservation/",
        {"action": "release_selected", "_selected_action": [reservation.id]},
    )
    reservation.refresh_from_db()
    assert reservation.status == Reservation.Status.RELEASED
