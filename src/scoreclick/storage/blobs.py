"""Local private blob storage enforcing tenant scoping on every fetch and write."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from scoreclick.core.auth import Scope
from scoreclick.core.errors import Denied, OperationalError


@dataclass(frozen=True, slots=True)
class BlobProbeResult:
    """Outcome of testing private storage write, read-back, and cleanup."""

    status: str  # ok | failed
    detail: str | None = None


class PrivateBlobStorage:
    """Filesystem-backed private blob store scoped strictly by centre_id."""

    def __init__(self, root: Path, *, timeout_s: float = 5.0) -> None:
        self._root = root.resolve()
        self._timeout_s = timeout_s
        self._closed = False

        if self._root.exists() and not self._root.is_dir():
            raise OperationalError("Private blob root exists and is not a directory")
        try:
            self._root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise OperationalError(f"Failed to prepare private blob root: {type(exc).__name__}") from exc

    @classmethod
    def open(cls, root: Path, *, timeout_s: float = 5.0) -> PrivateBlobStorage:
        """Open and validate the private blob storage root."""
        return cls(root=root, timeout_s=timeout_s)

    @property
    def root(self) -> Path:
        """Return resolved private blob root path."""
        return self._root

    def _resolve_scoped_path(self, scope: Scope, relative_key: str) -> Path:
        if self._closed:
            raise OperationalError("Blob storage is closed")
        if not scope.centre_id.strip():
            raise Denied("Centre scope is required for blob access")
        if not relative_key or Path(relative_key).is_absolute():
            raise Denied("Blob key must be a non-empty relative path")

        centre_root = (self._root / "centres" / scope.centre_id).resolve()
        target = (centre_root / relative_key).resolve()
        try:
            target.relative_to(centre_root)
        except ValueError as exc:
            raise Denied("Blob key escapes centre tenant boundary") from exc
        return target

    def write_bytes(self, scope: Scope, relative_key: str, data: bytes) -> Path:
        """Write bytes inside the caller's centre-scoped directory."""
        target = self._resolve_scoped_path(scope, relative_key)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return target

    def read_bytes(self, scope: Scope, relative_key: str) -> bytes:
        """Read bytes only from inside the caller's centre-scoped directory."""
        target = self._resolve_scoped_path(scope, relative_key)
        if not target.is_file():
            raise FileNotFoundError(f"Blob not found for key '{relative_key}'")
        return target.read_bytes()

    def exists(self, scope: Scope, relative_key: str) -> bool:
        """Check existence inside the caller's centre-scoped directory."""
        target = self._resolve_scoped_path(scope, relative_key)
        return target.is_file()

    def delete_prefix(self, scope: Scope, relative_prefix: str) -> int:
        """Delete all scoped blobs under a centre-relative directory prefix."""
        import shutil

        target = self._resolve_scoped_path(scope, relative_prefix)
        if not target.exists():
            return 0
        if target.is_file():
            target.unlink()
            return 1
        count = sum(1 for item in target.rglob("*") if item.is_file())
        shutil.rmtree(target)
        return count

    def probe_write_read(self, run_id: str) -> BlobProbeResult:
        """Verify storage write, read-back, digest check, and cleanup via a temporary object."""
        if self._closed:
            return BlobProbeResult(status="failed", detail="storage is closed")

        probe_dir = (self._root / "_healthcheck").resolve()
        probe_path = (probe_dir / f"probe-{run_id}.tmp").resolve()
        payload = f"scoreclick-probe:{run_id}".encode("utf-8")
        expected_hash = hashlib.sha256(payload).hexdigest()

        try:
            probe_dir.mkdir(parents=True, exist_ok=True)
            probe_path.write_bytes(payload)
            observed = probe_path.read_bytes()
            if hashlib.sha256(observed).hexdigest() != expected_hash:
                return BlobProbeResult(status="failed", detail="read-back digest mismatch")
            return BlobProbeResult(status="ok")
        except OSError as exc:
            return BlobProbeResult(status="failed", detail=type(exc).__name__)
        finally:
            try:
                if probe_path.exists():
                    probe_path.unlink()
            except OSError:
                pass

    def close(self) -> None:
        """Mark storage client closed."""
        self._closed = True
