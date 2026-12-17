from __future__ import annotations

import json
import re
import time
from typing import AsyncIterator, Callable

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware

from app.utils.correlation import (
    generate_correlation_id,
    reset_correlation_id,
    set_correlation_id,
)
from app.utils.logging import get_structured_logger

logger = get_structured_logger("correlation_middleware")

CORRELATION_HEADER = "X-Correlation-ID"
MAX_CORRELATION_ID_LEN = 128
VALID_CORRELATION_ID_RE = re.compile(r"^[A-Za-z0-9._:-]+$")


async def _single_body_iterator(body: bytes) -> AsyncIterator[bytes]:
    yield body


def _resolve_incoming_correlation_id(request: Request) -> str:
    raw = request.headers.get(CORRELATION_HEADER)
    if raw:
        candidate = raw.strip()
        if 0 < len(candidate) <= MAX_CORRELATION_ID_LEN and VALID_CORRELATION_ID_RE.match(candidate):
            return candidate

    generated = generate_correlation_id()
    headers = [
        (name, value)
        for name, value in request.scope.get("headers", [])
        if name.lower() != b"x-correlation-id"
    ]
    headers.append((b"x-correlation-id", generated.encode("latin-1")))
    request.scope["headers"] = headers
    return generated


def _is_json_error_response(response: Response) -> bool:
    if response.status_code < 400:
        return False
    content_type = response.headers.get("content-type", "").lower()
    return "application/json" in content_type


async def _inject_correlation_id_into_error_json(
    response: Response,
    correlation_id: str,
) -> None:
    if not hasattr(response, "body_iterator"):
        return

    chunks: list[bytes] = []
    async for chunk in response.body_iterator:
        chunks.append(chunk if isinstance(chunk, bytes) else bytes(chunk))

    raw_body = b"".join(chunks)
    if not raw_body:
        response.body_iterator = _single_body_iterator(raw_body)
        return

    try:
        parsed = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        response.body_iterator = _single_body_iterator(raw_body)
        return

    if not isinstance(parsed, dict):
        response.body_iterator = _single_body_iterator(raw_body)
        return

    parsed.setdefault("correlation_id", correlation_id)
    parsed["correlation_id"] = correlation_id
    encoded = json.dumps(parsed, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    response.body_iterator = _single_body_iterator(encoded)
    response.headers["Content-Length"] = str(len(encoded))


class CorrelationMiddleware(BaseHTTPMiddleware):
    """Middleware to resolve, propagate, log, and enforce correlation IDs on requests."""

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        correlation_id = _resolve_incoming_correlation_id(request)
        context_token = set_correlation_id(correlation_id)
        request.state.correlation_id = correlation_id
        start_time = time.perf_counter()

        try:
            logger.info(
                "Incoming request",
                method=request.method,
                url=str(request.url),
                client_host=request.client.host if request.client else None,
                user_agent=request.headers.get("User-Agent"),
                correlation_id=correlation_id,
            )

            response = await call_next(request)
            duration_ms = round((time.perf_counter() - start_time) * 1000, 2)

            response.headers[CORRELATION_HEADER] = correlation_id
            if _is_json_error_response(response):
                try:
                    await _inject_correlation_id_into_error_json(response, correlation_id)
                except Exception as body_exc:
                    logger.warning(
                        "Failed to inject correlation_id into JSON error body",
                        method=request.method,
                        url=str(request.url),
                        status_code=response.status_code,
                        error=str(body_exc),
                        correlation_id=correlation_id,
                    )

            logger.info(
                "Request completed",
                method=request.method,
                url=str(request.url),
                status_code=response.status_code,
                duration_ms=duration_ms,
                correlation_id=correlation_id,
            )

            return response

        except Exception as exc:
            duration_ms = round((time.perf_counter() - start_time) * 1000, 2)
            logger.error(
                "Request failed",
                method=request.method,
                url=str(request.url),
                error=str(exc),
                duration_ms=duration_ms,
                correlation_id=correlation_id,
            )
            raise
        finally:
            reset_correlation_id(context_token)