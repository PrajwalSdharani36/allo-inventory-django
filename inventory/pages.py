"""Server-rendered storefront pages.

They only render templates: the pages call the JSON API from the browser,
exactly like the original Next.js client components did, so the API stays
the single source of truth.
"""

from django.conf import settings
from django.views.generic import TemplateView


class ProductsPage(TemplateView):
    template_name = "inventory/products.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["ttl_minutes"] = max(1, settings.RESERVATION_TTL_SECONDS // 60)
        context["skeleton"] = range(6)
        return context


class ReservationPage(TemplateView):
    template_name = "inventory/reservation.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["reservation_id"] = kwargs["reservation_id"]  # autoescaped in the template
        return context
