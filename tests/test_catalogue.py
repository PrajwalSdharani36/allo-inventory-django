from datetime import timedelta

import pytest

from inventory.models import Reservation

pytestmark = pytest.mark.django_db


def test_products_report_live_availability_per_warehouse(api, make_stock, make_reservation):
    stock = make_stock(total_units=10, product_name="Widget")
    make_reservation(stock, quantity=3)  # active: counts
    make_reservation(stock, quantity=2, expires_in=timedelta(seconds=-1))  # expired: ignored
    make_reservation(stock, quantity=4, status=Reservation.Status.RELEASED)  # ignored

    res = api.get("/api/products")

    assert res.status_code == 200
    [product] = res.json()
    assert product["name"] == "Widget"
    assert set(product) == {"id", "name", "sku", "description", "imageUrl", "priceInCents", "stocks"}
    [s] = product["stocks"]
    assert s == {
        "warehouseId": stock.warehouse_id,
        "warehouseName": stock.warehouse.name,
        "warehouseLocation": "Test City",
        "totalUnits": 10,
        "reservedUnits": 3,
        "availableUnits": 7,
    }


def test_products_sorted_by_name(api, make_stock):
    make_stock(product_name="Zebra")
    make_stock(product_name="Apple")
    names = [p["name"] for p in api.get("/api/products").json()]
    assert names == ["Apple", "Zebra"]


def test_available_never_negative(api, make_stock, make_reservation):
    stock = make_stock(total_units=1)
    make_reservation(stock, quantity=3)
    [product] = api.get("/api/products").json()
    assert product["stocks"][0]["availableUnits"] == 0


def test_warehouses_list(api, make_stock):
    make_stock(warehouse_name="Delhi North")
    make_stock(warehouse_name="Bangalore South")

    res = api.get("/api/warehouses")

    assert res.status_code == 200
    body = res.json()
    assert [w["name"] for w in body] == ["Bangalore South", "Delhi North"]
    assert set(body[0]) == {"id", "name", "location", "createdAt", "updatedAt"}
    assert body[0]["createdAt"].endswith("Z")
