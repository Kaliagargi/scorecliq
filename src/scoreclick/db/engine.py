"""PostgreSQL engine lifecycle, readiness inspection, and bootstrap migration."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from scoreclick.core.auth import Membership
from scoreclick.core.domain import Role
from scoreclick.core.settings import Settings

MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "migrations"


@dataclass(frozen=True, slots=True)
class DatabaseStatus:
    """Result of checking PostgreSQL connectivity and applied schema version."""

    status: str  # ok | unavailable | schema_missing | schema_mismatch
    schema_version: str | None
    expected_schema_version: str
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class WorkerStatus:
    """Result of checking background worker heartbeats."""

    status: str  # running | stale | offline | unknown
    active_workers: int
    total_workers: int
    detail: str | None = None


class DatabaseService:
    """Thin PostgreSQL wrapper with explicit connect and statement timeouts."""

    def __init__(self, engine: Engine, *, expected_schema_version: str) -> None:
        self._engine = engine
        self._expected_schema_version = expected_schema_version
        self._closed = False

    @classmethod
    def open(cls, settings: Settings) -> DatabaseService:
        """Create a SQLAlchemy PostgreSQL engine with explicit timeouts."""
        connect_timeout = max(1, int(round(settings.limits.db_connect_timeout_s)))
        stmt_timeout_ms = settings.limits.db_statement_timeout_ms
        engine = create_engine(
            settings.database_url,
            pool_pre_ping=True,
            connect_args={
                "connect_timeout": connect_timeout,
                "options": f"-c statement_timeout={stmt_timeout_ms}",
            },
        )
        return cls(engine, expected_schema_version=settings.expected_schema_version)

    @property
    def engine(self) -> Engine:
        """Return underlying SQLAlchemy engine."""
        return self._engine

    def check_schema(self) -> DatabaseStatus:
        """Verify PostgreSQL connectivity and applied schema version."""
        try:
            with self._engine.connect() as conn:
                conn.execute(text("SELECT 1"))
                table_exists = conn.execute(
                    text("SELECT to_regclass('public.schema_migrations')")
                ).scalar_one_or_none()
                if not table_exists:
                    return DatabaseStatus(
                        status="schema_missing",
                        schema_version=None,
                        expected_schema_version=self._expected_schema_version,
                        detail="schema_migrations table is missing",
                    )

                row = conn.execute(
                    text(
                        "SELECT version FROM schema_migrations "
                        "ORDER BY applied_at DESC, version DESC LIMIT 1"
                    )
                ).first()
                version = str(row[0]) if row else None
                if version is None:
                    return DatabaseStatus(
                        status="schema_missing",
                        schema_version=None,
                        expected_schema_version=self._expected_schema_version,
                        detail="schema_migrations table has no applied version",
                    )
                if version != self._expected_schema_version:
                    return DatabaseStatus(
                        status="schema_mismatch",
                        schema_version=version,
                        expected_schema_version=self._expected_schema_version,
                        detail=(
                            f"Expected schema_version '{self._expected_schema_version}', "
                            f"found '{version}'"
                        ),
                    )
                return DatabaseStatus(
                    status="ok",
                    schema_version=version,
                    expected_schema_version=self._expected_schema_version,
                )
        except SQLAlchemyError as exc:
            return DatabaseStatus(
                status="unavailable",
                schema_version=None,
                expected_schema_version=self._expected_schema_version,
                detail=type(exc).__name__,
            )

    def check_worker_status(self, *, ttl_seconds: int) -> WorkerStatus:
        """Inspect worker heartbeats separately from core DB/storage readiness."""
        try:
            with self._engine.connect() as conn:
                table_exists = conn.execute(
                    text("SELECT to_regclass('public.worker_heartbeats')")
                ).scalar_one_or_none()
                if not table_exists:
                    return WorkerStatus(
                        status="unknown",
                        active_workers=0,
                        total_workers=0,
                        detail="worker_heartbeats table not initialized",
                    )
                rows = conn.execute(
                    text("SELECT worker_id, status, last_seen_at FROM worker_heartbeats")
                ).all()
        except SQLAlchemyError as exc:
            return WorkerStatus(
                status="unknown",
                active_workers=0,
                total_workers=0,
                detail=type(exc).__name__,
            )

        if not rows:
            return WorkerStatus(
                status="offline",
                active_workers=0,
                total_workers=0,
                detail="no workers registered",
            )

        now = datetime.now(timezone.utc)
        active = 0
        for _worker_id, worker_state, last_seen_at in rows:
            if last_seen_at is None:
                continue
            seen = (
                last_seen_at.replace(tzinfo=timezone.utc)
                if last_seen_at.tzinfo is None
                else last_seen_at
            )
            age_s = (now - seen).total_seconds()
            if str(worker_state).lower() == "running" and age_s <= ttl_seconds:
                active += 1

        if active > 0:
            return WorkerStatus(
                status="running",
                active_workers=active,
                total_workers=len(rows),
            )
        return WorkerStatus(
            status="stale",
            active_workers=0,
            total_workers=len(rows),
            detail="no workers within heartbeat TTL",
        )

    def lookup_membership(self, actor_id: str, centre_id: str) -> Membership | None:
        """Fetch a single centre membership record for an actor."""
        with self._engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT centre_id, role, active FROM memberships "
                    "WHERE actor_id = :actor_id AND centre_id = :centre_id LIMIT 1"
                ),
                {"actor_id": actor_id, "centre_id": centre_id},
            ).first()
        if not row:
            return None
        return Membership(
            centre_id=str(row[0]),
            role=Role(str(row[1])),
            active=bool(row[2]),
        )

    def apply_bootstrap_migration(self, migration_file: Path | None = None) -> str:
        """Apply all SQL migrations up to expected_schema_version idempotently."""
        if migration_file is not None:
            sql_files = [migration_file]
        else:
            sql_files = sorted(MIGRATIONS_DIR.glob("*.sql"))
        if not sql_files:
            raise FileNotFoundError(f"No migration files found in {MIGRATIONS_DIR}")

        with self._engine.begin() as conn:
            for sql_path in sql_files:
                sql_text = sql_path.read_text(encoding="utf-8")
                for statement in [part.strip() for part in sql_text.split(";") if part.strip()]:
                    conn.execute(text(statement))
                if sql_path.stem == self._expected_schema_version:
                    break
        return self._expected_schema_version

    def close(self) -> None:
        """Dispose the SQLAlchemy engine cleanly."""
        if not self._closed:
            self._engine.dispose()
            self._closed = True

    def __repr__(self) -> str:
        return f"DatabaseService(expected_schema_version={self._expected_schema_version!r}, closed={self._closed})"
