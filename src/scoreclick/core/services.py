"""Service initialization, cleanup on partial failure, and readiness checks."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from scoreclick.core.settings import Settings
from scoreclick.db.engine import DatabaseService, DatabaseStatus, WorkerStatus
from scoreclick.providers.base import ConfiguredProviderAdapter, build_provider_adapter
from scoreclick.storage.blobs import BlobProbeResult, PrivateBlobStorage


class Closable(Protocol):
    """Protocol for resources closed during teardown or partial-init rollback."""

    def close(self) -> None:
        """Release held resources."""


@dataclass
class Services:
    """Container for initialized database, storage, and provider services."""

    settings: Settings
    db: DatabaseService
    storage: PrivateBlobStorage
    provider: ConfiguredProviderAdapter
    _closed: bool = False

    def close(self) -> None:
        """Close all initialized services in reverse dependency order."""
        if self._closed:
            return
        self._closed = True
        for resource in (self.provider, self.storage, self.db):
            try:
                resource.close()
            except Exception:
                pass

    def __enter__(self) -> Services:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


@dataclass(frozen=True, slots=True)
class Readiness:
    """Outcome of Stage 01 local readiness checks."""

    ready: bool
    database: str
    blob_write_read: str
    schema_version: str | None
    expected_schema_version: str
    worker: str
    config: dict[str, Any]
    issues: tuple[dict[str, str], ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        """Serialize readiness details without secrets."""
        return {
            "ready": self.ready,
            "database": self.database,
            "blob_write_read": self.blob_write_read,
            "schema_version": self.schema_version,
            "expected_schema_version": self.expected_schema_version,
            "worker": self.worker,
            "config": self.config,
            "issues": list(self.issues),
        }


DbFactory = Callable[[Settings], DatabaseService]
StorageFactory = Callable[[Settings], PrivateBlobStorage]
ProviderFactory = Callable[[Settings], ConfiguredProviderAdapter]


def _default_storage_factory(settings: Settings) -> PrivateBlobStorage:
    return PrivateBlobStorage.open(
        settings.blob_root,
        timeout_s=settings.limits.storage_timeout_s,
    )


def open_services(
    settings: Settings,
    *,
    db_factory: DbFactory | None = None,
    storage_factory: StorageFactory | None = None,
    provider_factory: ProviderFactory | None = None,
) -> Services:
    """Initialize DB, private storage, and provider adapter with timeouts; rollback on failure."""
    make_db = db_factory or DatabaseService.open
    make_storage = storage_factory or _default_storage_factory
    make_provider = provider_factory or build_provider_adapter

    initialized: list[Closable] = []
    try:
        db = make_db(settings)
        initialized.append(db)

        storage = make_storage(settings)
        initialized.append(storage)

        provider = make_provider(settings)
        initialized.append(provider)

        return Services(
            settings=settings,
            db=db,
            storage=storage,
            provider=provider,
        )
    except Exception:
        for resource in reversed(initialized):
            try:
                resource.close()
            except Exception:
                pass
        raise


def check_readiness(services: Services, *, run_id: str | None = None) -> Readiness:
    """Check DB schema, temporary blob write/read, and separate worker state."""
    probe_id = run_id or uuid.uuid4().hex[:12]
    issues: list[dict[str, str]] = []

    db_status: DatabaseStatus = services.db.check_schema()
    if db_status.status != "ok":
        issues.append(
            {
                "component": "database",
                "code": db_status.status,
                "message": db_status.detail or "database readiness check failed",
            }
        )

    blob_status: BlobProbeResult = services.storage.probe_write_read(probe_id)
    if blob_status.status != "ok":
        issues.append(
            {
                "component": "storage",
                "code": "blob_write_read_failed",
                "message": blob_status.detail or "private blob write/read check failed",
            }
        )

    worker_status: WorkerStatus
    if db_status.status == "unavailable":
        worker_status = WorkerStatus(
            status="unknown",
            active_workers=0,
            total_workers=0,
            detail="database unavailable",
        )
    else:
        worker_status = services.db.check_worker_status(
            ttl_seconds=services.settings.limits.worker_heartbeat_ttl_s
        )

    ready = db_status.status == "ok" and blob_status.status == "ok"

    config_report: dict[str, Any] = {
        **services.settings.to_safe_dict(),
        "database": db_status.status,
        "blob_write_read": blob_status.status,
        "schema_version": db_status.schema_version,
        "worker": worker_status.status,
        "worker_detail": {
            "status": worker_status.status,
            "active_workers": worker_status.active_workers,
            "total_workers": worker_status.total_workers,
            "detail": worker_status.detail,
        },
    }

    return Readiness(
        ready=ready,
        database=db_status.status,
        blob_write_read=blob_status.status,
        schema_version=db_status.schema_version,
        expected_schema_version=db_status.expected_schema_version,
        worker=worker_status.status,
        config=config_report,
        issues=tuple(issues),
    )
