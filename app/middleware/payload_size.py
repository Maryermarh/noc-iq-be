from __future__ import annotations

from typing import Any, Callable

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import Message, Receive

from app.core.config import settings
from app.utils.logging import get_structured_logger

logger = get_structured_logger("payload_size_middleware")

SKIP_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})


def _payload_too_large_response(max_bytes: int) -> JSONResponse:
    return JSONResponse(
        status_code=413,
        content={
            "error": "Payload Too Large",
            "detail": f"Request body too large. Maximum allowed size is {max_bytes} bytes.",
            "max_bytes": max_bytes,
        },
    )


def _invalid_content_length_response() -> JSONResponse:
    return JSONResponse(
        status_code=400,
        content={
            "error": "Bad Request",
            "detail": "Invalid Content-Length header.",
        },
    )


def _get_correlation_id(request: Request) -> str | None:
    corr_id = getattr(request.state, "correlation_id", None)
    return corr_id if isinstance(corr_id, str) and corr_id else None


class PayloadSizeMiddleware(BaseHTTPMiddleware):
    """Middleware to enforce maximum incoming request payload size limits."""

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        if request.method.upper() in SKIP_METHODS:
            return await call_next(request)

        max_bytes = int(settings.MAX_REQUEST_BODY_SIZE_BYTES)
        correlation_id = _get_correlation_id(request)

        raw_content_length = request.headers.get("Content-Length")
        if raw_content_length is not None:
            try:
                content_length = int(raw_content_length.strip())
            except ValueError:
                logger.warning(
                    "Malformed Content-Length header",
                    content_length=raw_content_length,
                    path=request.url.path,
                    method=request.method,
                    correlation_id=correlation_id,
                )
                return _invalid_content_length_response()

            if content_length < 0:
                return _invalid_content_length_response()

            if content_length > max_bytes:
                logger.warning(
                    "Request body too large",
                    content_length=content_length,
                    max_allowed=max_bytes,
                    path=request.url.path,
                    method=request.method,
                    correlation_id=correlation_id,
                )
                return _payload_too_large_response(max_bytes)

        original_receive: Receive = request._receive
        total_body_size = 0
        exceeded = False

        async def size_limited_receive() -> Message:
            nonlocal total_body_size, exceeded
            message: dict[str, Any] = await original_receive()

            if message.get("type") == "http.request":
                chunk = message.get("body", b"")
                if chunk:
                    total_body_size += len(chunk)
                    if total_body_size > max_bytes:
                        exceeded = True
                        logger.warning(
                            "Request body size exceeded during read",
                            body_size=total_body_size,
                            max_allowed=max_bytes,
                            path=request.url.path,
                            method=request.method,
                            correlation_id=correlation_id,
                        )
                        return {"type": "http.request", "body": b"", "more_body": False}

            return message

        request._receive = size_limited_receive

        response = await call_next(request)
        if exceeded:
            return _payload_too_large_response(max_bytes)

        return response