"""Domain errors raised by the service layer and the DRF exception handler
that turns them (and everything else) into the original API's JSON shape:
``{"error": "<message>", ...extra}``."""

from __future__ import annotations

import logging
from typing import Any

from rest_framework import exceptions as drf_exceptions
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

logger = logging.getLogger(__name__)


class ServiceError(Exception):
    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR

    def __init__(self, message: str, *, extra: dict[str, Any] | None = None, headers: dict[str, str] | None = None):
        super().__init__(message)
        self.message = message
        self.extra = extra or {}
        self.headers = headers or {}

    def to_response(self) -> Response:
        return Response({"error": self.message, **self.extra}, status=self.status_code, headers=self.headers)


class NotFound(ServiceError):
    status_code = status.HTTP_404_NOT_FOUND


class Conflict(ServiceError):
    status_code = status.HTTP_409_CONFLICT


class InsufficientStock(Conflict):
    def __init__(self, available: int):
        available = max(0, available)
        super().__init__(f"Only {available} unit(s) available", extra={"available": available})


class Expired(ServiceError):
    status_code = status.HTTP_410_GONE


class LockContention(ServiceError):
    status_code = status.HTTP_429_TOO_MANY_REQUESTS

    def __init__(self, retry_after_seconds: int = 1):
        super().__init__(
            "Too many concurrent requests, please retry",
            headers={"Retry-After": str(retry_after_seconds)},
        )


class IdempotencyKeyReused(ServiceError):
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY

    def __init__(self):
        super().__init__("Idempotency-Key was already used with a different request")


class InvalidRequest(ServiceError):
    status_code = status.HTTP_400_BAD_REQUEST

    def __init__(self, form_errors: list[str] | None = None, field_errors: dict[str, list[str]] | None = None):
        super().__init__(
            "Invalid request",
            extra={"details": {"formErrors": form_errors or [], "fieldErrors": field_errors or {}}},
        )


def api_exception_handler(exc: Exception, context: dict) -> Response:
    if isinstance(exc, ServiceError):
        return exc.to_response()

    if isinstance(exc, drf_exceptions.ParseError):
        return InvalidRequest(form_errors=["Malformed JSON body"]).to_response()

    response = drf_exception_handler(exc, context)
    if response is not None:
        detail = response.data.get("detail") if isinstance(response.data, dict) else None
        response.data = {"error": str(detail) if detail is not None else response.data}
        return response

    view = context.get("view")
    logger.exception("Unhandled error in %s", type(view).__name__ if view else "view")
    return Response({"error": "Internal server error"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
