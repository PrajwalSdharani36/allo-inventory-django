from django.contrib import admin, messages
from django.utils import timezone

from . import services
from .exceptions import ServiceError
from .models import Product, Reservation, Stock, Warehouse

admin.site.site_header = "Allo Inventory admin"
admin.site.site_title = "Allo Inventory admin"
admin.site.index_title = "Products, warehouses, stock and reservations"


def rupees(cents: int) -> str:
    return f"₹{cents / 100:,.2f}".replace(".00", "")


class StockInline(admin.TabularInline):
    model = Stock
    extra = 1
    fields = ("warehouse", "total_units", "available_now")
    readonly_fields = ("available_now",)
    autocomplete_fields = ("warehouse",)
    verbose_name = "stock in a warehouse"
    verbose_name_plural = "Stock per warehouse (one row per warehouse)"

    @admin.display(description="Available now")
    def available_now(self, stock):
        if stock._state.adding:  # unsaved row (ids are generated before save)
            return "-"
        return services.available_units(stock.product_id, stock.warehouse_id)


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ("name", "sku", "price", "total_available", "created_at")
    search_fields = ("name", "sku")
    fields = ("name", "sku", "price_in_cents", "description", "image_url")
    inlines = [StockInline]

    @admin.display(description="Price", ordering="price_in_cents")
    def price(self, product):
        return rupees(product.price_in_cents)

    @admin.display(description="Available (all warehouses)")
    def total_available(self, product):
        return sum(services.available_units(product.id, s.warehouse_id) for s in product.stocks.all())

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("stocks")

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        field = super().formfield_for_dbfield(db_field, request, **kwargs)
        if db_field.name == "price_in_cents":
            field.label = "Price (in paise)"
            field.help_text = "Price in paise, so ₹24,900 is 2490000."
        return field


@admin.register(Warehouse)
class WarehouseAdmin(admin.ModelAdmin):
    list_display = ("name", "location", "created_at")
    search_fields = ("name", "location")


@admin.register(Stock)
class StockAdmin(admin.ModelAdmin):
    list_display = ("product", "warehouse", "total_units", "available_now", "updated_at")
    list_filter = ("warehouse",)
    list_select_related = ("product", "warehouse")
    search_fields = ("product__name", "product__sku", "warehouse__name")
    fields = ("product", "warehouse", "total_units")
    autocomplete_fields = ("product", "warehouse")

    @admin.display(description="Available now")
    def available_now(self, stock):
        return services.available_units(stock.product_id, stock.warehouse_id)


@admin.register(Reservation)
class ReservationAdmin(admin.ModelAdmin):
    list_display = ("id", "product", "warehouse", "quantity", "status", "expires_at", "created_at")
    list_filter = ("status", "warehouse")
    search_fields = ("id", "idempotency_key", "product__name")
    list_select_related = ("product", "warehouse")
    readonly_fields = ("created_at", "updated_at")
    actions = ["release_selected"]

    @admin.action(description="Release selected PENDING reservations")
    def release_selected(self, request, queryset):
        released = skipped = 0
        for reservation in queryset.filter(status=Reservation.Status.PENDING, expires_at__gt=timezone.now()):
            try:
                services.release_reservation(reservation.id)
                released += 1
            except ServiceError:
                skipped += 1
        self.message_user(request, f"Released {released} reservation(s); skipped {skipped}.", messages.SUCCESS)

    def has_add_permission(self, request):
        # Reservations are created through the API so the locking rules apply.
        return False
