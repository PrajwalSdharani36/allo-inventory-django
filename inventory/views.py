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
from .exceptions import IdempotencyKeyReused, InvalidRequest
from .serializers import (
    BatchReservationResponseSerializer,
    BatchReservationSerializer,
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
    description="Optional, up to 200 characters. Repeating a request with the same key replays the "
    "first successful response (with `X-Idempotent-Replayed: true`) and performs no side effects. "
    "Reusing a key with a different request returns 422.",
)
ERR = OpenApiResponse(ErrorSerializer)
KEY_REUSED = OpenApiResponse(ErrorSerializer, description="Idempotency-Key reused with a different request")


def _idempotency_key(request) -> str | None:
    key = request.headers.get(idempotency.HEADER)
    if key is None:
        return None
    if not key or len(key) > idempotency.MAX_KEY_LENGTH:
        raise InvalidRequest(form_errors=[f"{idempotency.HEADER} must be 1-{idempotency.MAX_KEY_LENGTH} characters"])
    return key


def _replay(cached: idempotency.CachedResponse, request_fingerprint: str) -> Response:
    if cached.fingerprint is not None and cached.fingerprint != request_fingerprint:
        raise IdempotencyKeyReused()
    return Response(cached.body, status=cached.status, headers={idempotency.REPLAY_HEADER: "true"})


def _flatten_errors(errors) -> InvalidRequest:
    """DRF errors -> Zod-style {formErrors, fieldErrors}; nested fields become dotted paths."""
    form: list[str] = []
    fields: dict[str, list[str]] = {}

    def walk(node, path: str) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "non_field_errors":
                    walk(value, path)
                else:
                    walk(value, f"{path}.{key}" if path else str(key))
        elif isinstance(node, list) and any(isinstance(v, (dict, list)) for v in node):
            for index, value in enumerate(node):
                if value:
                    walk(value, f"{path}.{index}" if path else str(index))
        else:
            messages = [str(m) for m in (node if isinstance(node, list) else [node])]
            if path:
                fields.setdefault(path, []).extend(messages)
            else:
                form.extend(messages)

    walk(errors, "")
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
            422: KEY_REUSED,
            429: OpenApiResponse(ErrorSerializer, description="Lock contention; retry after `Retry-After` seconds"),
        },
        tags=["reservations"],
    )
    def post(self, request):
        serializer = CreateReservationSerializer(data=request.data)
        if not serializer.is_valid():
            raise _flatten_errors(serializer.errors)
        key = _idempotency_key(request)
        fp = idempotency.fingerprint(serializer.validated_data)

        if key and (cached := idempotency.get_cached("reserve", key)):
            return _replay(cached, fp)

        result = services.create_reservation(
            product_id=serializer.validated_data["productId"],
            warehouse_id=serializer.validated_data["warehouseId"],
            quantity=serializer.validated_data["quantity"],
            idempotency_key=key,
        )
        body = ReservationSerializer(result.reservation).data
        if key:
            idempotency.store("reserve", key, status.HTTP_201_CREATED, body, fp)
        headers = {idempotency.REPLAY_HEADER: "true"} if result.replayed else {}
        return Response(body, status=status.HTTP_201_CREATED, headers=headers)


class ReservationBatchView(APIView):
    @extend_schema(
        summary="Reserve every line of a cart atomically (all or nothing)",
        description=(
            "Up to 20 lines, each a distinct product/warehouse pair. Either every line is reserved "
            "or none is. Locks are taken in a global order, so overlapping carts never deadlock. "
            "A 404/409 names the failing `productId`/`warehouseId`."
        ),
        request=BatchReservationSerializer,
        parameters=[IDEMPOTENCY_PARAM],
        responses={
            201: BatchReservationResponseSerializer,
            400: ERR,
            404: ERR,
            409: OpenApiResponse(InsufficientStockSerializer, description="A line has insufficient stock"),
            422: KEY_REUSED,
            429: OpenApiResponse(ErrorSerializer, description="Lock contention; retry after `Retry-After` seconds"),
        },
        tags=["reservations"],
    )
    def post(self, request):
        serializer = BatchReservationSerializer(data=request.data)
        if not serializer.is_valid():
            raise _flatten_errors(serializer.errors)
        key = _idempotency_key(request)
        lines = serializer.validated_data["items"]
        fp = idempotency.fingerprint(lines)

        if key and (cached := idempotency.get_cached("reserve-batch", key)):
            return _replay(cached, fp)

        result = services.create_batch_reservation(
            [services.CartItem(i["productId"], i["warehouseId"], i["quantity"]) for i in lines],
            idempotency_key=key,
        )
        body = {"reservations": ReservationSerializer(result.reservations, many=True).data}
        if key:
            idempotency.store("reserve-batch", key, status.HTTP_201_CREATED, body, fp)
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
            422: KEY_REUSED,
        },
        tags=["reservations"],
    )
    def post(self, request, reservation_id: str):
        key = _idempotency_key(request)
        fp = idempotency.fingerprint({"reservationId": reservation_id})
        if key and (cached := idempotency.get_cached("confirm", key)):
            return _replay(cached, fp)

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
            idempotency.store("confirm", key, status.HTTP_200_OK, body, fp)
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
