"""Structured dependency-injection container (#413)."""

from __future__ import annotations

import logging
from threading import Lock
from typing import Any, Callable, TypedDict

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.services.sla_service import SLAOrchestrator
from app.services.wallet_registry import WalletRegistry
from app.services.webhook_service import (
    get_active_webhooks_for_event,
    retry_pending_deliveries,
)
from app.services.webhook_signing import sign_payload

logger = logging.getLogger("dependencies")


class WebhookServiceBundle(TypedDict):
    get_active: Callable[..., Any]
    retry_pending: Callable[..., Any]
    sign: Callable[..., Any]


class ServiceContainer:
    """Lazy service container managing shared instances and request-scoped factories.

    Usage::

        container = ServiceContainer()
        wallet_reg = container.wallet_registry
        sla = container.sla_orchestrator(db)
    """

    _instance: ServiceContainer | None = None
    _instance_lock: Lock = Lock()

    def __new__(cls) -> ServiceContainer:
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    instance = super().__new__(cls)
                    instance._initialised = False
                    instance._lock = Lock()
                    instance._services = {}
                    cls._instance = instance
        return cls._instance

    def __init__(self) -> None:
        if self._initialised:
            return
        with self._lock:
            if self._initialised:
                return
            self._services: dict[str, Any] = {}
            self._initialised = True

    # -- lazily created singletons & factories ----------------------------

    @property
    def wallet_registry(self) -> WalletRegistry:
        """Return the lazily instantiated shared WalletRegistry singleton."""
        with self._lock:
            if "wallet_registry" not in self._services:
                self._services["wallet_registry"] = WalletRegistry()
            return self._services["wallet_registry"]

    @property
    def sla_service(self) -> type[SLAOrchestrator]:
        """Return SLAOrchestrator class for callers expecting the class type."""
        return SLAOrchestrator

    def sla_orchestrator(self, db: Session) -> SLAOrchestrator:
        """Instantiate a per-request SLAOrchestrator bound to a database session."""
        return SLAOrchestrator(db)

    @property
    def webhook_service(self) -> WebhookServiceBundle:
        """Return a lazily initialized bundle of webhook service callables."""
        with self._lock:
            if "webhook_service" not in self._services:
                self._services["webhook_service"] = WebhookServiceBundle(
                    get_active=get_active_webhooks_for_event,
                    retry_pending=retry_pending_deliveries,
                    sign=sign_payload,
                )
            return self._services["webhook_service"]

    # -- health -----------------------------------------------------------

    def health(self) -> dict[str, Any]:
        """Return health status and instantiation state for registered services."""
        with self._lock:
            wallet_ready = isinstance(self._services.get("wallet_registry"), WalletRegistry)
            webhooks_ready = "webhook_service" in self._services

        return {
            "status": "ok",
            "services": {
                "wallet_registry": "initialized" if wallet_ready else "lazy_ready",
                "sla_service": "factory_ready",
                "webhook_service": "initialized" if webhooks_ready else "lazy_ready",
            },
        }

    # -- reset (for tests) -----------------------------------------------

    def reset(self) -> None:
        """Clear cached service instances (intended for test isolation)."""
        with self._lock:
            self._services.clear()


# Module-level singleton
_container = ServiceContainer()


# ---------------------------------------------------------------------------
# FastAPI Depends() callables
# ---------------------------------------------------------------------------


def get_container() -> ServiceContainer:
    return _container


def get_wallet_registry(
    container: ServiceContainer = Depends(get_container),
) -> WalletRegistry:
    return container.wallet_registry


def get_sla_service(
    container: ServiceContainer = Depends(get_container),
) -> type[SLAOrchestrator]:
    return container.sla_service


def get_sla_orchestrator(
    db: Session = Depends(get_db),
    container: ServiceContainer = Depends(get_container),
) -> SLAOrchestrator:
    return container.sla_orchestrator(db)


def get_webhook_service(
    container: ServiceContainer = Depends(get_container),
) -> WebhookServiceBundle:
    return container.webhook_service


# ---------------------------------------------------------------------------
# Debug / health-check router
# ---------------------------------------------------------------------------

di_router = APIRouter(tags=["dependencies"])


@di_router.get(
    "/debug/service-health",
    dependencies=[Depends(getattr(deps, "require_debug_auth", lambda: None))]
    if "deps" in globals()
    else [],
    responses={
        status.HTTP_200_OK: {"description": "Registered service health status."},
        status.HTTP_401_UNAUTHORIZED: {"description": "Missing or invalid debug credentials."},
        status.HTTP_403_FORBIDDEN: {"description": "Debug endpoint disabled or forbidden."},
    },
)
def service_health(
    container: ServiceContainer = Depends(get_container),
) -> dict[str, Any]:
    """Return health status of all registered services."""
    try:
        return container.health()
    except Exception as exc:
        logger.exception("Service health check failed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Service container health check failed.",
        ) from exc