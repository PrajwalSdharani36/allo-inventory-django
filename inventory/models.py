from django.db import models
from django.db.models import Q

from .ids import new_id


class TimestampedModel(models.Model):
    id = models.CharField(primary_key=True, max_length=30, default=new_id, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class Product(TimestampedModel):
    name = models.CharField(max_length=255)
    sku = models.CharField(max_length=64, unique=True)
    # Nullable (not "") on purpose: the API returns null here, exactly like the
    # original Prisma schema, so clients see the same JSON.
    description = models.TextField(null=True, blank=True)  # noqa: DJ001
    image_url = models.URLField(max_length=500, null=True, blank=True)  # noqa: DJ001
    price_in_cents = models.IntegerField()

    class Meta:
        ordering = ["name"]
        constraints = [
            models.CheckConstraint(condition=Q(price_in_cents__gte=0), name="product_price_non_negative"),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.sku})"


class Warehouse(TimestampedModel):
    name = models.CharField(max_length=255)
    location = models.CharField(max_length=255)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class Stock(TimestampedModel):
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="stocks")
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="stocks")
    total_units = models.IntegerField(default=0)
    # Kept for schema parity with the original. Like the original, the API
    # never trusts this column: reserved units are computed live from
    # PENDING, non-expired reservations (lazy expiry).
    reserved_units = models.IntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["product", "warehouse"], name="stock_product_warehouse_unique"),
            models.CheckConstraint(condition=Q(total_units__gte=0), name="stock_total_units_non_negative"),
            models.CheckConstraint(condition=Q(reserved_units__gte=0), name="stock_reserved_units_non_negative"),
        ]

    def __str__(self) -> str:
        return f"{self.product.sku} @ {self.warehouse.name}: {self.total_units}"


class Reservation(TimestampedModel):
    class Status(models.TextChoices):
        PENDING = "PENDING"
        CONFIRMED = "CONFIRMED"
        RELEASED = "RELEASED"

    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="reservations")
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="reservations")
    quantity = models.IntegerField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    expires_at = models.DateTimeField()
    idempotency_key = models.CharField(max_length=255, null=True, blank=True, unique=True)

    class Meta:
        indexes = [models.Index(fields=["status", "expires_at"], name="reservation_status_expiry_idx")]
        constraints = [
            models.CheckConstraint(condition=Q(quantity__gt=0), name="reservation_quantity_positive"),
        ]

    def __str__(self) -> str:
        return f"{self.id} {self.status} x{self.quantity}"
