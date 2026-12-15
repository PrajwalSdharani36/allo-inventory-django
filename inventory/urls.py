from django.urls import path

from . import views

urlpatterns = [
    path("products", views.ProductListView.as_view(), name="products"),
    path("warehouses", views.WarehouseListView.as_view(), name="warehouses"),
    path("reservations", views.ReservationCreateView.as_view(), name="reservation-create"),
    path("reservations/batch", views.ReservationBatchView.as_view(), name="reservation-batch"),
    path("reservations/<str:reservation_id>", views.ReservationDetailView.as_view(), name="reservation-detail"),
    path(
        "reservations/<str:reservation_id>/confirm",
        views.ReservationConfirmView.as_view(),
        name="reservation-confirm",
    ),
    path(
        "reservations/<str:reservation_id>/release",
        views.ReservationReleaseView.as_view(),
        name="reservation-release",
    ),
    path("cron/expire", views.CronExpireView.as_view(), name="cron-expire"),
    path("health", views.HealthView.as_view(), name="health"),
]
