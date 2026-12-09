"""Configuration parsing and secret-safe settings validation."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping
from urllib.parse import urlparse, urlunparse

from scoreclick.core.errors import ConfigError

ALLOWED_DEPLOYMENT_MODES = frozenset({"local", "development", "pilot", "production"})
ALLOWED_POSTGRES_SCHEMES = frozenset(
    {"postgresql", "postgresql+psycopg2", "postgresql+psycopg", "postgres"}
)


def redact_database_url(database_url: str) -> str:
    """Return a PostgreSQL URL with any password replaced by '***'."""
    parsed = urlparse(database_url)
    if not parsed.password:
        return database_url
    host = parsed.hostname or ""
    if parsed.port:
        host = f"{host}:{parsed.port}"
    userinfo = f"{parsed.username or ''}:***" if parsed.username is not None else "***"
    netloc = f"{userinfo}@{host}"
    return urlunparse(parsed._replace(netloc=netloc))


@dataclass(frozen=True, slots=True)
class ServiceLimits:
    """Explicit timeouts and operational bounds for services and intake."""

    db_connect_timeout_s: float = 5.0
    db_statement_timeout_ms: int = 5000
    storage_timeout_s: float = 5.0
    provider_timeout_s: float = 30.0
    worker_heartbeat_ttl_s: int = 60
    max_pdf_bytes: int = 52_428_800
    max_pdf_pages: int = 100
    max_paid_calls: int = 0
    max_cost_micro_usd: int = 0

    def to_dict(self) -> dict[str, float | int]:
        """Serialize limits for non-secret status reporting."""
        return {
            "db_connect_timeout_s": self.db_connect_timeout_s,
            "db_statement_timeout_ms": self.db_statement_timeout_ms,
            "storage_timeout_s": self.storage_timeout_s,
            "provider_timeout_s": self.provider_timeout_s,
            "worker_heartbeat_ttl_s": self.worker_heartbeat_ttl_s,
            "max_pdf_bytes": self.max_pdf_bytes,
            "max_pdf_pages": self.max_pdf_pages,
            "max_paid_calls": self.max_paid_calls,
            "max_cost_micro_usd": self.max_cost_micro_usd,
        }


@dataclass(frozen=True, slots=True)
class Settings:
    """Validated runtime settings with secret masking."""

    deployment_mode: str
    database_url: str
    blob_root: Path
    provider_alias: str
    expected_schema_version: str
    limits: ServiceLimits
    provider_api_key: str | None = None

    def secret_values(self) -> tuple[str, ...]:
        """Return non-empty secret strings that must never be logged or emitted."""
        secrets: list[str] = []
        parsed = urlparse(self.database_url)
        if parsed.password:
            secrets.append(parsed.password)
        if self.provider_api_key:
            secrets.append(self.provider_api_key)
        return tuple(secrets)

    def to_safe_dict(self) -> dict[str, object]:
        """Return a redacted configuration dictionary safe for summaries and logs."""
        return {
            "deployment_mode": self.deployment_mode,
            "database_url": redact_database_url(self.database_url),
            "blob_root": str(self.blob_root),
            "provider_alias": self.provider_alias,
            "provider_api_key_configured": bool(self.provider_api_key),
            "expected_schema_version": self.expected_schema_version,
            "limits": self.limits.to_dict(),
        }

    def __repr__(self) -> str:
        return f"Settings({self.to_safe_dict()!r})"


def _parse_positive_float(env: Mapping[str, str], key: str, default: float) -> float:
    raw = env.get(key)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"Invalid numeric setting for {key}") from exc
    if value <= 0:
        raise ConfigError(f"{key} must be greater than 0")
    return value


def _parse_int(env: Mapping[str, str], key: str, default: int, *, minimum: int = 1) -> int:
    raw = env.get(key)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"Invalid integer setting for {key}") from exc
    if value < minimum:
        raise ConfigError(f"{key} must be >= {minimum}")
    return value


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Parse and validate runtime configuration without exposing secret values."""
    source: Mapping[str, str] = os.environ if env is None else env
    missing: list[str] = []

    deployment_mode = (
        source.get("SCORECLICK_DEPLOYMENT_MODE")
        or source.get("SCORECLICK_ENV")
        or ""
    ).strip().lower()
    if not deployment_mode:
        missing.append("SCORECLICK_DEPLOYMENT_MODE")

    database_url = (
        source.get("SCORECLICK_DATABASE_URL")
        or source.get("DATABASE_URL")
        or ""
    ).strip()
    if not database_url:
        missing.append("SCORECLICK_DATABASE_URL")

    blob_root_raw = (source.get("SCORECLICK_BLOB_ROOT") or "").strip()
    if not blob_root_raw:
        missing.append("SCORECLICK_BLOB_ROOT")

    provider_alias = (source.get("SCORECLICK_PROVIDER_ALIAS") or "").strip()
    if not provider_alias:
        missing.append("SCORECLICK_PROVIDER_ALIAS")

    if missing:
        raise ConfigError(f"Missing required settings: {', '.join(missing)}")

    if deployment_mode not in ALLOWED_DEPLOYMENT_MODES:
        allowed = ", ".join(sorted(ALLOWED_DEPLOYMENT_MODES))
        raise ConfigError(
            f"Unsupported SCORECLICK_DEPLOYMENT_MODE; expected one of: {allowed}"
        )

    parsed_db = urlparse(database_url)
    if parsed_db.scheme not in ALLOWED_POSTGRES_SCHEMES:
        raise ConfigError("SCORECLICK_DATABASE_URL must use a PostgreSQL URI scheme")
    if not parsed_db.hostname or not parsed_db.path.strip("/"):
        raise ConfigError("SCORECLICK_DATABASE_URL must include both hostname and database name")

    limits = ServiceLimits(
        db_connect_timeout_s=_parse_positive_float(source, "SCORECLICK_DB_TIMEOUT_SECONDS", 5.0),
        db_statement_timeout_ms=_parse_int(source, "SCORECLICK_DB_STATEMENT_TIMEOUT_MS", 5000, minimum=1),
        storage_timeout_s=_parse_positive_float(source, "SCORECLICK_STORAGE_TIMEOUT_SECONDS", 5.0),
        provider_timeout_s=_parse_positive_float(source, "SCORECLICK_PROVIDER_TIMEOUT_SECONDS", 30.0),
        worker_heartbeat_ttl_s=_parse_int(source, "SCORECLICK_WORKER_HEARTBEAT_TTL_SECONDS", 60, minimum=1),
        max_pdf_bytes=_parse_int(source, "SCORECLICK_MAX_PDF_BYTES", 52_428_800, minimum=1),
        max_pdf_pages=_parse_int(source, "SCORECLICK_MAX_PDF_PAGES", 100, minimum=1),
        max_paid_calls=_parse_int(source, "SCORECLICK_MAX_PAID_CALLS", 0, minimum=0),
        max_cost_micro_usd=_parse_int(source, "SCORECLICK_MAX_COST_MICRO_USD", 0, minimum=0),
    )

    expected_schema_version = (
        source.get("SCORECLICK_SCHEMA_VERSION") or "0011_review_and_feedback"
    ).strip()
    if not expected_schema_version:
        raise ConfigError("SCORECLICK_SCHEMA_VERSION cannot be empty")

    provider_api_key_raw = source.get("SCORECLICK_PROVIDER_API_KEY")
    provider_api_key = provider_api_key_raw.strip() if provider_api_key_raw and provider_api_key_raw.strip() else None

    return Settings(
        deployment_mode=deployment_mode,
        database_url=database_url,
        blob_root=Path(blob_root_raw).expanduser(),
        provider_alias=provider_alias,
        expected_schema_version=expected_schema_version,
        limits=limits,
        provider_api_key=provider_api_key,
    )
