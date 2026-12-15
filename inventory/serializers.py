"""Request validation and response shapes (camelCase, as in the original)."""

from __future__ import annotations

from datetime import datetime, timezone as dt_timezone

from rest_framework import serializers


def js_iso(value: datetime) -> str:
    """Format like JavaScript's Date.toISOString(): 2026-01-01T12:00:00.000Z."""
    value = value.astimezone(dt_timezone.utc)
    return value.strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}Z"


class JsDateTimeField(serializers.DateTimeField):
    def to_representation(self, value):
        return js_iso(value) if value is not None else None


# --------------------------------------------------------------------------
# Input
# --------------------------------------------------------------------------

class StrictStringField(serializers.CharField):
    """Accept JSON strings only (DRF's CharField would coerce 123 -> "123")."""

    default_error_messages = {"invalid": "Expected string"}

    def to_internal_value(self, data):
        if not isinstance(data, str):
            self.fail("invalid")
        return super().to_internal_value(data)


class StrictIntegerField(serializers.IntegerField):
    """Accept JSON numbers that are whole only. Rejects "2", true and 1.5."""

    default_error_messages = {"invalid": "Expected integer"}

    def to_internal_value(self, data):
        if isinstance(data, bool) or not isinstance(data, (int, float)):
            self.fail("invalid")
        if isinstance(data, float):
            if not data.is_integer():
                self.fail("invalid")
            data = int(data)
        return super().to_internal_value(data)


class CreateReservationSerializer(serializers.Serializer):
    productId = StrictStringField(
        trim_whitespace=False, error_messages={"blank": "Product ID required", "required": "Product ID required"}
    )
    warehouseId = StrictStringField(
        trim_whitespace=False,
        error_messages={"blank": "Warehouse ID required", "required": "Warehouse ID required"},
    )
    quantity = StrictIntegerField(
        min_value=1,
        max_value=10,
        error_messages={
            "min_value": "Quantity must be at least 1",
            "max_value": "Max 10 units per reservation",
            "required": "Required",
        },
    )


class BatchReservationSerializer(serializers.Serializer):
    items = CreateReservationSerializer(many=True, allow_empty=False, max_length=20)

    def validate_items(self, items):
        pairs = [(i["productId"], i["warehouseId"]) for i in items]
        if len(pairs) != len(set(pairs)):
            raise serializers.ValidationError("Each product/warehouse pair may appear only once")
        return items


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

class WarehouseSerializer(serializers.Serializer):
    id = serializers.CharField()
    name = serializers.CharField()
    location = serializers.CharField()
    createdAt = JsDateTimeField(source="created_at")
    updatedAt = JsDateTimeField(source="updated_at")


class StockAvailabilitySerializer(serializers.Serializer):
    warehouseId = serializers.CharField(source="warehouse.id")
    warehouseName = serializers.CharField(source="warehouse.name")
    warehouseLocation = serializers.CharField(source="warehouse.location")
    totalUnits = serializers.IntegerField(source="total_units")
    reservedUnits = serializers.IntegerField(
        source="reserved_units", help_text="Units held by PENDING, non-expired reservations"
    )
    availableUnits = serializers.IntegerField(source="available_units")


class ProductAvailabilitySerializer(serializers.Serializer):
    id = serializers.CharField(source="product.id")
    name = serializers.CharField(source="product.name")
    sku = serializers.CharField(source="product.sku")
    description = serializers.CharField(source="product.description", allow_null=True)
    imageUrl = serializers.CharField(source="product.image_url", allow_null=True)
    priceInCents = serializers.IntegerField(source="product.price_in_cents")
    stocks = StockAvailabilitySerializer(many=True)


class ReservationSerializer(serializers.Serializer):
    id = serializers.CharField()
    productId = serializers.CharField(source="product_id")
    productName = serializers.CharField(source="product.name")
    productSku = serializers.CharField(source="product.sku")
    priceInCents = serializers.IntegerField(source="product.price_in_cents")
    warehouseId = serializers.CharField(source="warehouse_id")
    warehouseName = serializers.CharField(source="warehouse.name")
    quantity = serializers.IntegerField()
    status = serializers.ChoiceField(choices=["PENDING", "CONFIRMED", "RELEASED"])
    expiresAt = JsDateTimeField(source="expires_at")
    createdAt = JsDateTimeField(source="created_at")


class BatchReservationResponseSerializer(serializers.Serializer):
    reservations = ReservationSerializer(many=True)


class ConfirmResponseSerializer(serializers.Serializer):
    id = serializers.CharField()
    status = serializers.CharField()
    productName = serializers.CharField()
    warehouseName = serializers.CharField()
    quantity = serializers.IntegerField()
    confirmedAt = serializers.CharField()


class ReleaseResponseSerializer(serializers.Serializer):
    id = serializers.CharField()
    status = serializers.CharField()
    releasedAt = serializers.CharField()


class CronExpireResponseSerializer(serializers.Serializer):
    releasedCount = serializers.IntegerField()
    ranAt = serializers.CharField()


class ErrorSerializer(serializers.Serializer):
    error = serializers.CharField()


class InsufficientStockSerializer(ErrorSerializer):
    available = serializers.IntegerField()
