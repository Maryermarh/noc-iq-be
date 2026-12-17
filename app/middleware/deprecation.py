from __future__ import annotations

import logging
from typing import Optional

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp

logger = logging.getLogger(__name__)

# RFC 8594 deprecation contract for legacy V0 endpoints (Issue #511).
DEPRECATION_HEADER_NAME = "Deprecation"
SUNSET_HEADER_NAME = "Sunset"
LINK_HEADER_NAME = "Link"

_DEPRECATION_VALUE = "@1735689600"  # 2025-01-01T00:00:00Z epoch timestamp
_SUNSET_VALUE = "Sat, 31 Dec 2026 23:59:59 GMT"
_V0_PREFIX = "/api/v0"


def _is_legacy_v0_path(path: str) -> bool:
    normalized = path.rstrip("/") or "/"
    return normalized == _V0_PREFIX or normalized.startswith(f"{_V0_PREFIX}/")


class DeprecationHeaderMiddleware(BaseHTTPMiddleware):
    """Inject RFC 8594 ``Deprecation`` and ``Sunset`` headers on legacy V0 routes.

    Legacy ``/api/v0/*`` endpoints are being sunset; every response served
    under that prefix carries standard deprecation headers so clients can
    plan migration, and each invocation is logged for traffic tracking.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        deprecation_value: str = _DEPRECATION_VALUE,
        sunset_value: str = _SUNSET_VALUE,
        replacement_href: Optional[str] = None,
    ) -> None:
        super().__init__(app)
        self.deprecation_value = deprecation_value
        self.sunset_value = sunset_value
        self.replacement_href = replacement_href

    async def dispatch(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        is_legacy = _is_legacy_v0_path(request.url.path)

        if is_legacy:
            correlation_id = getattr(request.state, "correlation_id", None)
            extra: dict[str, object] = {
                "method": request.method,
                "path": request.url.path,
                "deprecation": self.deprecation_value,
                "sunset": self.sunset_value,
            }
            if correlation_id:
                extra["correlation_id"] = correlation_id

            # stdlib loggers reject arbitrary kwargs; pass context via ``extra``.
            logger.info("Legacy API V0 invocation", extra=extra)

        response = await call_next(request)

        if is_legacy:
            response.headers.setdefault(DEPRECATION_HEADER_NAME, self.deprecation_value)
            response.headers.setdefault(SUNSET_HEADER_NAME, self.sunset_value)
            if self.replacement_href:
                response.headers.setdefault(
                    LINK_HEADER_NAME,
                    f'<{self.replacement_href}>; rel="successor-version"',
                )

        return response