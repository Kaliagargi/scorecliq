"""Machine-readable stage summary generation and secret scrubbing."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable


def scrub_text(value: str, secrets: Iterable[str]) -> str:
    """Replace any known secret string with '***' without corrupting URL schemes."""
    cleaned = value
    for secret in secrets:
        if not secret:
            continue
        cleaned = cleaned.replace(f":{secret}@", ":***@")
        pattern = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(secret)}(?![A-Za-z0-9_])")
        cleaned = pattern.sub("***", cleaned)
    return cleaned


def scrub_obj(obj: Any, secrets: tuple[str, ...]) -> Any:
    """Recursively scrub known secrets from JSON-serializable structures."""
    if not secrets:
        return obj
    if isinstance(obj, str):
        return scrub_text(obj, secrets)
    if isinstance(obj, list):
        return [scrub_obj(item, secrets) for item in obj]
    if isinstance(obj, tuple):
        return [scrub_obj(item, secrets) for item in obj]
    if isinstance(obj, dict):
        return {str(k): scrub_obj(v, secrets) for k, v in obj.items()}
    return obj


def sha256_file(path: Path) -> str:
    """Compute SHA-256 hex digest of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True, slots=True)
class StageSummary:
    """Standardized CLI stage summary matching the implementation design contract."""

    stage: str
    run_id: str
    input_ids: dict[str, Any]
    status: str
    counts: dict[str, int]
    elapsed_seconds: float
    issues: list[dict[str, Any]]
    artifact_paths: dict[str, str]
    input_hashes: dict[str, str] = field(default_factory=dict)
    config: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert summary to JSON-serializable dictionary."""
        payload: dict[str, Any] = {
            "stage": self.stage,
            "run_id": self.run_id,
            "input_ids": self.input_ids,
            "input_hashes": self.input_hashes,
            "status": self.status,
            "counts": self.counts,
            "elapsed_seconds": round(self.elapsed_seconds, 6),
            "issues": self.issues,
            "artifact_paths": self.artifact_paths,
        }
        if self.config is not None:
            payload["config"] = self.config
        return payload


def write_stage_summary(
    summary_path: Path,
    summary: StageSummary,
    *,
    secrets: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Scrub secrets, atomically write summary.json, and return the written payload."""
    payload = scrub_obj(summary.to_dict(), secrets)
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = summary_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(payload, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    tmp_path.replace(summary_path)
    return payload
