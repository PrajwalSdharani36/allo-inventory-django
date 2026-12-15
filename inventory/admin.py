from django.contrib import admin

from .models import Product, Reservation, Stock, Warehouse


class StockInline(admin.TabularInline):
    model = Stock
    extra = 0


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ("name", "sku", "price_in_cents", "created_at")
    search_fields = ("name", "sku")
    inlines = [StockInline]


@admin.register(Warehouse)
class WarehouseAdmin(admin.ModelAdmin):
    list_display = ("name", "location", "created_at")
    search_fields = ("name", "location")


@admin.register(Stock)
class StockAdmin(admin.ModelAdmin):
    list_display = ("product", "warehouse", "total_units", "reserved_units", "updated_at")
    list_filter = ("warehouse",)
    list_select_related = ("product", "warehouse")


@admin.register(Reservation)
class ReservationAdmin(admin.ModelAdmin):
    list_display = ("id", "product", "warehouse", "quantity", "status", "expires_at", "created_at")
    list_filter = ("status", "warehouse")
    search_fields = ("id", "idempotency_key")
    list_select_related = ("product", "warehouse")
    readonly_fields = ("created_at", "updated_at")
