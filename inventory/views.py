"""Thin HTTP layer: validate, call the service, serialize."""

from __future__ import annotations

from django.conf import settings
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from . import idempotency, services
from .exceptions import InvalidRequest
from .serializers import (
    ConfirmResponseSerializer,
    CreateReservationSerializer,
    CronExpireResponseSerializer,
    ErrorSerializer,
    InsufficientStockSerializer,
    ProductAvailabilitySerializer,
    ReleaseResponseSerializer,
    ReservationSerializer,
    WarehouseSerializer,
    js_iso,
)

IDEMPOTENCY_PARAM = OpenApiParameter(
    name=idempotency.HEADER,
    type=OpenApiTypes.STR,
    location=OpenApiParameter.HEADER,
    required=False,
    description="Optional. Repeating a request with the same key replays the first successful "
    "response (with `X-Idempotent-Replayed: true`) and performs no side effects.",
)
ERR = OpenApiResponse(ErrorSerializer)


def _idempotency_key(request) -> str | None:
    key = request.headers.get(idempotency.HEADER)
    if key is None:
        return None
    if not key or len(key) > idempotency.MAX_KEY_LENGTH:
        raise InvalidRequest(form_errors=[f"{idempotency.HEADER} must be 1-{idempotency.MAX_KEY_LENGTH} characters"])
    return key


def _replay(cached: idempotency.CachedResponse) -> Response:
    return Response(cached.body, status=cached.status, headers={idempotency.REPLAY_HEADER: "true"})


def _flatten_errors(errors) -> InvalidRequest:
    if isinstance(errors, list):
        return InvalidRequest(form_errors=[str(e) for e in errors])
    form = [str(e) for e in errors.get("non_field_errors", [])]
    fields = {k: [str(e) for e in v] for k, v in errors.items() if k != "non_field_errors"}
    return InvalidRequest(form_errors=form, field_errors=fields)


class ProductListView(APIView):
    @extend_schema(
        summary="List products with live available stock per warehouse",
        responses={200: ProductAvailabilitySerializer(many=True)},
        tags=["catalogue"],
    )
    def get(self, request):
        data = ProductAvailabilitySerializer(services.list_products_with_availability(), many=True).data
        return Response(data)


class WarehouseListView(APIView):
    @extend_schema(summary="List warehouses", responses={200: WarehouseSerializer(many=True)}, tags=["catalogue"])
    def get(self, request):
        return Response(WarehouseSerializer(services.list_warehouses(), many=True).data)


class ReservationCreateView(APIView):
    @extend_schema(
        summary="Reserve stock for 10 minutes",
        request=CreateReservationSerializer,
        parameters=[IDEMPOTENCY_PARAM],
        responses={
            201: ReservationSerializer,
            400: ERR,
            404: OpenApiResponse(ErrorSerializer, description="No stock row for this product/warehouse"),
            409: OpenApiResponse(InsufficientStockSerializer, description="Insufficient stock"),
            429: OpenApiResponse(ErrorSerializer, description="Lock contention; retry after `Retry-After` seconds"),
        },
        tags=["reservations"],
    )
    def post(self, request):
        serializer = CreateReservationSerializer(data=request.data)
        if not serializer.is_valid():
            raise _flatten_errors(serializer.errors)
        key = _idempotency_key(request)

        if key and (cached := idempotency.get_cached("reserve", key)):
            return _replay(cached)

        result = services.create_reservation(
            product_id=serializer.validated_data["productId"],
            warehouse_id=serializer.validated_data["warehouseId"],
            quantity=serializer.validated_data["quantity"],
            idempotency_key=key,
        )
        body = ReservationSerializer(result.reservation).data
        if key:
            idempotency.store("reserve", key, status.HTTP_201_CREATED, body)
        headers = {idempotency.REPLAY_HEADER: "true"} if result.replayed else {}
        return Response(body, status=status.HTTP_201_CREATED, headers=headers)


class ReservationDetailView(APIView):
    @extend_schema(
        summary="Get a reservation",
        responses={200: ReservationSerializer, 404: ERR},
        tags=["reservations"],
    )
    def get(self, request, reservation_id: str):
        return Response(ReservationSerializer(services.get_reservation(reservation_id)).data)


class ReservationConfirmView(APIView):
    @extend_schema(
        summary="Confirm a reservation (deducts stock permanently)",
        request=None,
        parameters=[IDEMPOTENCY_PARAM],
        responses={
            200: ConfirmResponseSerializer,
            404: ERR,
            409: OpenApiResponse(ErrorSerializer, description="Not PENDING"),
            410: OpenApiResponse(ErrorSerializer, description="Expired (now marked RELEASED)"),
        },
        tags=["reservations"],
    )
    def post(self, request, reservation_id: str):
        key = _idempotency_key(request)
        if key and (cached := idempotency.get_cached("confirm", key)):
            return _replay(cached)

        reservation = services.confirm_reservation(reservation_id)
        body = {
            "id": reservation.id,
            "status": reservation.status,
            "productName": reservation.product.name,
            "warehouseName": reservation.warehouse.name,
            "quantity": reservation.quantity,
            "confirmedAt": js_iso(timezone.now()),
        }
        if key:
            idempotency.store("confirm", key, status.HTTP_200_OK, body)
        return Response(body, status=status.HTTP_200_OK)


class ReservationReleaseView(APIView):
    @extend_schema(
        summary="Release a reservation (idempotent)",
        request=None,
        responses={
            200: ReleaseResponseSerializer,
            404: ERR,
            409: OpenApiResponse(ErrorSerializer, description="Already CONFIRMED"),
        },
        tags=["reservations"],
    )
    def post(self, request, reservation_id: str):
        reservation = services.release_reservation(reservation_id)
        return Response({"id": reservation.id, "status": reservation.status, "releasedAt": js_iso(timezone.now())})


class CronExpireView(APIView):
    @extend_schema(
        summary="Release expired PENDING reservations (housekeeping)",
        description="Requires `Authorization: Bearer <CRON_SECRET>`. Fails closed if CRON_SECRET is not set.",
        responses={200: CronExpireResponseSerializer, 401: ERR},
        auth=[{"CronSecret": []}],
        tags=["cron"],
    )
    def get(self, request):
        secret = settings.CRON_SECRET
        auth = request.headers.get("Authorization", "")
        if not secret or not constant_time_compare(auth, f"Bearer {secret}"):
            return Response({"error": "Unauthorized"}, status=status.HTTP_401_UNAUTHORIZED)
        now = timezone.now()
        count = services.expire_reservations(now)
        return Response({"releasedCount": count, "ranAt": js_iso(now)})


class HealthView(APIView):
    @extend_schema(exclude=True)
    def get(self, request):
        return Response({"status": "ok"})
