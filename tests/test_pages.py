import pytest

pytestmark = pytest.mark.django_db


def test_products_page_renders(client):
    res = client.get("/")
    assert res.status_code == 200
    html = res.content.decode()
    assert "<h1>Products</h1>" in html
    assert "Try to oversell it" in html
    assert "inventory/products.js" in html
    assert "10 minutes" in html


def test_reservation_page_renders_and_escapes_the_id(client):
    res = client.get('/reservation/abc"><img src=x onerror=alert(1)>')
    assert res.status_code == 200
    html = res.content.decode()
    assert "<img src=x onerror=alert(1)>" not in html
    assert 'data-reservation-id="abc&quot;&gt;&lt;img src=x onerror=alert(1)&gt;"' in html


def test_storefront_links_to_api_docs(client):
    assert 'href="/api/docs"' in client.get("/").content.decode()
