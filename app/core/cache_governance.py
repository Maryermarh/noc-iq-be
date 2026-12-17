from __future__ import annotations

import logging
from enum import StrEnum

logger = logging.getLogger(__name__)


class CacheKeyNamespace(StrEnum):
    WALLET = "wallet"
    RATE_LIMIT = "rate-limit"
    SESSION = "session"
    OUTAGE = "outage"
    METRICS = "metrics"


_NAMESPACE_TTL_LIMITS: dict[CacheKeyNamespace, int] = {
    CacheKeyNamespace.WALLET: 300,
    CacheKeyNamespace.RATE_LIMIT: 60,
    CacheKeyNamespace.SESSION: 3600,
    CacheKeyNamespace.OUTAGE: 120,
    CacheKeyNamespace.METRICS: 30,
}

# Fail at import time if any namespace is missing an explicit TTL ceiling.
_missing_namespaces = set(CacheKeyNamespace) - set(_NAMESPACE_TTL_LIMITS)
if _missing_namespaces:
    raise RuntimeError(f"Missing TTL limits for namespaces: {sorted(_missing_namespaces)}")


class CacheGovernance:
    """Validates cache keys against namespace rules and enforces TTL limits."""

    @staticmethod
    def validate_namespace(namespace: CacheKeyNamespace) -> None:
        if not isinstance(namespace, CacheKeyNamespace):
            raise ValueError(f"Unknown cache namespace: {namespace!r}")

    @staticmethod
    def max_ttl(namespace: CacheKeyNamespace) -> int:
        CacheGovernance.validate_namespace(namespace)
        return _NAMESPACE_TTL_LIMITS[namespace]

    @staticmethod
    def enforce_ttl(namespace: CacheKeyNamespace, requested_ttl: int) -> int:
        """Return a valid, non-negative TTL clamped to the namespace maximum."""
        CacheGovernance.validate_namespace(namespace)
        if isinstance(requested_ttl, bool) or not isinstance(requested_ttl, int):
            raise TypeError(f"TTL must be an int, got {type(requested_ttl).__name__}")
        if requested_ttl < 0:
            raise ValueError(f"TTL must be non-negative, got {requested_ttl}")

        max_ttl = _NAMESPACE_TTL_LIMITS[namespace]
        if requested_ttl > max_ttl:
            logger.warning(
                "TTL %ds exceeds policy max %ds for namespace '%s'; clamping",
                requested_ttl,
                max_ttl,
                namespace.value,
            )
            return max_ttl
        return requested_ttl

    @staticmethod
    def build_key(namespace: CacheKeyNamespace, *parts: str) -> str:
        return CacheKeyBuilder.build(namespace, *parts)


class CacheKeyBuilder:
    """Constructs and parses colon-delimited namespaced cache keys."""

    @staticmethod
    def build(namespace: CacheKeyNamespace, *parts: str) -> str:
        CacheGovernance.validate_namespace(namespace)
        clean_parts: list[str] = []
        for part in parts:
            if not isinstance(part, str):
                raise TypeError(f"Cache key segment must be str, got {type(part).__name__}")
            stripped = part.strip()
            if not stripped:
                raise ValueError("Cache key segment must not be empty or whitespace")
            if ":" in stripped:
                raise ValueError(f"Cache key segment must not contain ':': {stripped!r}")
            clean_parts.append(stripped)

        if not clean_parts:
            return namespace.value
        return f"{namespace.value}:{':'.join(clean_parts)}"

    @staticmethod
    def parse(key: str) -> tuple[CacheKeyNamespace | None, str]:
        """Return (namespace, remainder) or (None, key) if no namespace matches."""
        if not isinstance(key, str) or not key:
            return None, key

        namespace_str, sep, rest = key.partition(":")
        try:
            namespace = CacheKeyNamespace(namespace_str)
        except ValueError:
            return None, key

        if not sep:
            return namespace, ""
        return namespace, rest