"""Shared configuration helpers for the Data Platform."""

from __future__ import annotations

import os


class ConfigError(RuntimeError):
    """Raised when required platform security or runtime configuration is missing or invalid."""


def get_environment() -> str:
    """Return the normalized runtime environment name (default: ``development``)."""
    raw = os.getenv("ENVIRONMENT", "development").strip().lower()
    return raw or "development"


def is_mock_auth_enabled() -> bool:
    """Return True strictly when ``ENVIRONMENT=development`` AND ``ENABLE_MOCK_AUTH=true``."""
    return (
        get_environment() == "development"
        and os.getenv("ENABLE_MOCK_AUTH", "").strip().lower() == "true"
    )


def get_redis_url() -> str:
    """Return the configured Redis connection URL (empty string if unset)."""
    return os.getenv("REDIS_URL", "").strip()


def get_tenant_id() -> str:
    """Return the configured Microsoft Entra tenant ID."""
    return os.getenv("TENANT_ID", "").strip()


def get_client_id() -> str:
    """Return the configured Microsoft Entra client ID."""
    return os.getenv("CLIENT_ID", "").strip()


def get_api_audience() -> str:
    """Return the configured API audience / application ID URI."""
    return os.getenv("API_AUDIENCE", "").strip()


def is_airgapped_mode() -> bool:
    """Return True when ``AIRGAPPED_MODE=true`` (disables external font/CDN fetches)."""
    return os.getenv("AIRGAPPED_MODE", "").strip().lower() == "true"


def validate_auth_config(
    *,
    tenant_id: str | None = None,
    client_id: str | None = None,
    api_audience: str | None = None,
) -> None:
    """Fail closed outside dev mock mode if Entra tenant or audience/client config is missing."""
    if is_mock_auth_enabled():
        return

    resolved_tenant = (tenant_id if tenant_id is not None else get_tenant_id()).strip()
    resolved_client = (client_id if client_id is not None else get_client_id()).strip()
    resolved_audience = (
        api_audience if api_audience is not None else get_api_audience()
    ).strip()

    missing: list[str] = []
    if not resolved_tenant:
        missing.append("TENANT_ID")
    if not (resolved_audience or resolved_client):
        missing.append("API_AUDIENCE or CLIENT_ID")

    if missing:
        raise ConfigError(
            f"Fail-closed auth configuration error in environment '{get_environment()}': "
            f"missing {', '.join(missing)}."
        )
