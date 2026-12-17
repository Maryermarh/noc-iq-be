"""Middleware and exception helpers to enforce correlation IDs across all response paths."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import HTTPException, Request, Response
from fastapi.responses import JSONResponse

from app.utils.correlation import (
    generate_correlation_id,
    get_correlation_id,
    set_correlation_id,
)

logger = logging.getLogger(__name__)

CORRELATION_HEADER = "X-Correlation-ID"


def _has_correlation_header(response: Response) -> bool:
    target = CORRELATION_HEADER.lower()
    return any(key.lower() == target for key in response.headers.keys())


def _resolve_correlation_id(request: Request) -> str:
    state_corr_id = getattr(request.state, "correlation_id", None)
    if isinstance(state_corr_id, str) and state_corr_id.strip():
        return state_corr_id.strip()

    ctx_corr_id = get_correlation_id()
    if isinstance(ctx_corr_id, str) and ctx_corr_id.strip():
        return ctx_corr_id.strip()

    return generate_correlation_id()


def ensure_correlation_header(request: Request, response: Response) -> str:
    """Resolve, persist, and attach the request correlation ID without duplicating headers."""
    corr_id = _resolve_correlation_id(request)
    request.state.correlation_id = corr_id
    set_correlation_id(corr_id)

    if not _has_correlation_header(response):
        response.headers[CORRELATION_HEADER] = corr_id

    return corr_id


def _build_error_payload(exc: Exception, corr_id: str) -> tuple[int, dict[str, Any], dict[str, str]]:
    if isinstance(exc, HTTPException):
        status_code = exc.status_code
        error_detail: Any = exc.detail
        raw_headers = exc.headers or {}
    else:
        status_code = 500
        error_detail = "Internal server error"
        raw_headers = {}

    safe_headers = {
        key: value
        for key, value in raw_headers.items()
        if key.lower() != CORRELATION_HEADER.lower()
    }
    safe_headers[CORRELATION_HEADER] = corr_id

    payload: dict[str, Any] = {
        "error": error_detail,
        "correlation_id": corr_id,
    }
    return status_code, payload, safe_headers


async def correlation_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Ensure mapped HTTPException and unhandled error responses carry the correlation ID."""
    corr_id = _resolve_correlation_id(request)
    request.state.correlation_id = corr_id
    set_correlation_id(corr_id)

    if not isinstance(exc, HTTPException):
        logger.exception(
            "Unhandled exception on %s %s (correlation_id=%s)",
            request.method,
            request.url.path,
            corr_id,
        )

    status_code, payload, headers = _build_error_payload(exc, corr_id)
    return JSONResponse(
        status_code=status_code,
        content=payload,
        headers=headers,
    )