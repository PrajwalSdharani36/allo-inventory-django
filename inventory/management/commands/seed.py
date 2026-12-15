"""Same products, warehouses and stock levels as the original prisma/seed.ts."""

from django.core.management.base import BaseCommand
from django.db import transaction

from inventory.models import Product, Reservation, Stock, Warehouse

WAREHOUSES = [
    ("Mumbai Central", "Mumbai, MH"),
    ("Delhi North", "New Delhi, DL"),
    ("Bangalore South", "Bangalore, KA"),
]

PRODUCTS = [
    {
        "name": "Sony WH-1000XM5 Headphones",
        "sku": "SONY-WH-XM5",
        "description": "Industry-leading noise canceling with Auto NC Optimizer",
        "price_in_cents": 2999900,
        "image_url": "https://images.unsplash.com/photo-1618366712010-f4ae9c647dcb?w=400",
    },
    {
        "name": "Apple AirPods Pro (2nd Gen)",
        "sku": "APPLE-APP-2G",
        "description": "Active Noise Cancellation, Adaptive Transparency, Personalized Spatial Audio",
        "price_in_cents": 2490000,
        "image_url": "https://images.unsplash.com/photo-1600294037681-c80b4cb5b434?w=400",
    },
    {
        "name": "Samsung Galaxy S24 Ultra",
        "sku": "SAMSUNG-S24U",
        "description": "200MP camera, S Pen, Titanium frame",
        "price_in_cents": 12999900,
        "image_url": "https://images.unsplash.com/photo-1610945265064-0e34e5519bbf?w=400",
    },
    {
        "name": "MacBook Air M3",
        "sku": "APPLE-MBA-M3",
        "description": "Apple M3 chip, 15.3-inch Liquid Retina display",
        "price_in_cents": 13499900,
        "image_url": "https://images.unsplash.com/photo-1517336714731-489689fd1ca8?w=400",
    },
    {
        "name": "Logitech MX Master 3S",
        "sku": "LOGI-MXM3S",
        "description": "8K DPI sensor, quiet clicks, ergonomic design",
        "price_in_cents": 999900,
        "image_url": "https://images.unsplash.com/photo-1527864550417-7fd91fc51a46?w=400",
    },
]

# total units per product, per warehouse (Mumbai, Delhi, Bangalore)
STOCK = {
    "SONY-WH-XM5": (12, 3, 1),
    "APPLE-APP-2G": (8, 0, 5),
    "SAMSUNG-S24U": (2, 7, 4),
    "APPLE-MBA-M3": (1, 3, 0),
    "LOGI-MXM3S": (20, 15, 9),
}


class Command(BaseCommand):
    help = "Wipe all inventory data and load the demo catalogue (same data as the original seed)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--if-empty",
            action="store_true",
            help="Only seed when there are no products yet (safe to run on every deploy).",
        )

    @transaction.atomic
    def handle(self, *args, **options):
        if options["if_empty"] and Product.objects.exists():
            self.stdout.write("Products already exist; skipping seed.")
            return
        self.stdout.write("Seeding database...")
        Reservation.objects.all().delete()
        Stock.objects.all().delete()
        Product.objects.all().delete()
        Warehouse.objects.all().delete()

        warehouses = [Warehouse.objects.create(name=n, location=loc) for n, loc in WAREHOUSES]
        products = {p["sku"]: Product.objects.create(**p) for p in PRODUCTS}

        Stock.objects.bulk_create(
            Stock(product=products[sku], warehouse=wh, total_units=units, reserved_units=0)
            for sku, per_wh in STOCK.items()
            for wh, units in zip(warehouses, per_wh, strict=True)
        )
        self.stdout.write(
            self.style.SUCCESS(
                f"Created {len(products)} products across {len(warehouses)} warehouses "
                f"({Stock.objects.count()} stock rows)"
            )
        )
