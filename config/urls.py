from django.contrib import admin
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

from inventory.pages import ProductsPage, ReservationPage

urlpatterns = [
    # Storefront (same paths as the original Next.js app)
    path("", ProductsPage.as_view(), name="products-page"),
    path("reservation/<str:reservation_id>", ReservationPage.as_view(), name="reservation-page"),
    path("admin/", admin.site.urls),
    path("api/schema", SpectacularAPIView.as_view(), name="schema"),
    path("api/docs", SpectacularSwaggerView.as_view(url_name="schema"), name="swagger-ui"),
    path("api/", include("inventory.urls")),
]
