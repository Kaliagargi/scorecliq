"""Stage 11 · API and worker integration: batch lifecycle, logical stage jobs, leases, recovery, status, and purge."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Sequence

from sqlalchemy import text

from scoreclick.core.auth import Scope
from scoreclick.core.domain import APPROVAL_AND_RELEASE_ROLES
from scoreclick.core.errors import (
    ConflictError,
    Denied,
    InvalidInputError,
    OperationalError,
    PrerequisiteBlockedError,
)
from scoreclick.db.engine import DatabaseService
from scoreclick.gateway.service import purge_script_replay_cache
from scoreclick.storage.blobs import PrivateBlobStorage


@dataclass(frozen=True, slots=True)
class BatchRef:
    """Tenant-scoped batch reference returned by `create_batch`."""

    batch_id: str
    centre_id: str
    exam_id: str
    exam_revision_id: str | None
    state: str
    request_key: str
    manifest_sha256: str
    deduplicated: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "centre_id": self.centre_id,
            "exam_id": self.exam_id,
            "exam_revision_id": self.exam_revision_id,
            "state": self.state,
            "request_key": self.request_key,
            "manifest_sha256": self.manifest_sha256,
            "deduplicated": self.deduplicated,
        }


@dataclass(frozen=True, slots=True)
class JobRef:
    """Logical job reference uniquely pinned to one stage and input revision set."""

    job_id: str
    centre_id: str
    batch_id: str | None
    exam_id: str | None
    stage: str
    logical_key: str
    status: str
    attempt_count: int
    max_attempts: int
    deduplicated: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "centre_id": self.centre_id,
            "batch_id": self.batch_id,
            "exam_id": self.exam_id,
            "stage": self.stage,
            "logical_key": self.logical_key,
            "status": self.status,
            "attempt_count": self.attempt_count,
            "max_attempts": self.max_attempts,
            "deduplicated": self.deduplicated,
        }


@dataclass(frozen=True, slots=True)
class JobLease:
    """Atomic worker lease token preventing stale workers from committing outputs."""

    job_id: str
    attempt_id: str
    centre_id: str
    batch_id: str | None
    exam_id: str | None
    stage: str
    worker_id: str
    lease_token: str
    lease_until: str
    attempt_number: int
    max_attempts: int
    input_revision: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "attempt_id": self.attempt_id,
            "centre_id": self.centre_id,
            "batch_id": self.batch_id,
            "exam_id": self.exam_id,
            "stage": self.stage,
            "worker_id": self.worker_id,
            "lease_token": self.lease_token,
            "lease_until": self.lease_until,
            "attempt_number": self.attempt_number,
            "max_attempts": self.max_attempts,
            "input_revision": self.input_revision,
        }


@dataclass(frozen=True, slots=True)
class StageResult:
    """Execution outcome of a leased stage job."""

    job_id: str
    attempt_id: str
    stage: str
    status: str  # succeeded | retry_wait | failed_permanent | manual_intervention
    error_kind: str | None = None
    error_detail: str | None = None
    output_pointer: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "attempt_id": self.attempt_id,
            "stage": self.stage,
            "status": self.status,
            "error_kind": self.error_kind,
            "error_detail": self.error_detail,
            "output_pointer": self.output_pointer,
        }


@dataclass(frozen=True, slots=True)
class RecoverySummary:
    """Summary of expired/transient jobs recovered or escalated to manual intervention."""

    checked_at: str
    requeued_count: int
    preserved_committed_count: int
    manual_intervention_count: int
    requeued_job_ids: tuple[str, ...]
    preserved_job_ids: tuple[str, ...]
    manual_intervention_job_ids: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "checked_at": self.checked_at,
            "requeued_count": self.requeued_count,
            "preserved_committed_count": self.preserved_committed_count,
            "manual_intervention_count": self.manual_intervention_count,
            "requeued_job_ids": list(self.requeued_job_ids),
            "preserved_job_ids": list(self.preserved_job_ids),
            "manual_intervention_job_ids": list(self.manual_intervention_job_ids),
        }


@dataclass(frozen=True, slots=True)
class BatchStatus:
    """Aggregate batch operational status containing zero student or script content."""

    batch_id: str
    centre_id: str
    exam_id: str
    state: str
    script_counts: dict[str, int]
    binding_counts: dict[str, int]
    checkpoints: dict[str, Any]
    review_blockers: dict[str, Any]
    failure_reasons: tuple[dict[str, Any], ...]
    release_state: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "centre_id": self.centre_id,
            "exam_id": self.exam_id,
            "state": self.state,
            "script_counts": dict(self.script_counts),
            "binding_counts": dict(self.binding_counts),
            "checkpoints": dict(self.checkpoints),
            "review_blockers": dict(self.review_blockers),
            "failure_reasons": list(self.failure_reasons),
            "release_state": dict(self.release_state),
        }


@dataclass(frozen=True, slots=True)
class RetentionPolicy:
    """Configured retention policy detailing immediate purge vs backup expiry."""

    backup_expiry_days: int = 30
    purge_blobs_immediately: bool = True
    preserve_audit_metadata: bool = True


@dataclass(frozen=True, slots=True)
class DeletionReceipt:
    """Scoped purge receipt documenting immediate deletions and backup expiry."""

    deletion_id: str
    centre_id: str
    batch_id: str
    deleted_counts: dict[str, int]
    removed_immediately: tuple[str, ...]
    removed_on_backup_expiry: str
    purged_by: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "deletion_id": self.deletion_id,
            "centre_id": self.centre_id,
            "batch_id": self.batch_id,
            "deleted_counts": dict(self.deleted_counts),
            "removed_immediately": list(self.removed_immediately),
            "removed_on_backup_expiry": self.removed_on_backup_expiry,
            "purged_by": self.purged_by,
        }


def _canonical_hash(obj: Any) -> str:
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


# 1. create_batch
def create_batch(
    scope: Scope,
    manifest: Mapping[str, Any],
    request_key: str,
    *,
    db: DatabaseService,
) -> BatchRef:
    """Create or deduplicate a tenant-scoped batch; reject conflicting reuse of request_key."""
    rk = request_key.strip()
    if not rk:
        raise InvalidInputError("request_key is required for create_batch")

    exam_id = str(manifest.get("exam_id") or "").strip()
    if not exam_id:
        raise InvalidInputError("manifest.exam_id is required")
    exam_rev_id = str(manifest.get("exam_revision_id") or "").strip() or None
    batch_id = str(manifest.get("batch_id") or f"bat_{uuid.uuid4().hex[:12]}").strip()

    canonical_manifest = {
        "exam_id": exam_id,
        "exam_revision_id": exam_rev_id,
        "manifest": {k: v for k, v in manifest.items() if k not in {"batch_id"}},
    }
    manifest_sha = str(manifest.get("manifest_sha256") or _canonical_hash(canonical_manifest))

    with db.engine.begin() as conn:
        existing = conn.execute(
            text(
                "SELECT batch_id, exam_id, exam_revision_id, state, manifest_sha256 "
                "FROM batches WHERE centre_id = :cid AND request_key = :rk FOR UPDATE"
            ),
            {"cid": scope.centre_id, "rk": rk},
        ).mappings().first()
        if existing is not None:
            if str(existing["manifest_sha256"] or "") != manifest_sha:
                raise ConflictError(
                    f"Batch request_key '{rk}' already used with a different manifest"
                )
            return BatchRef(
                batch_id=str(existing["batch_id"]),
                centre_id=scope.centre_id,
                exam_id=str(existing["exam_id"]),
                exam_revision_id=existing["exam_revision_id"],
                state=str(existing["state"]),
                request_key=rk,
                manifest_sha256=str(existing["manifest_sha256"] or manifest_sha),
                deduplicated=True,
            )

        if exam_rev_id is not None:
            er_ok = conn.execute(
                text(
                    "SELECT COUNT(*) FROM exam_revisions "
                    "WHERE centre_id = :cid AND exam_revision_id = :erid"
                ),
                {"cid": scope.centre_id, "erid": exam_rev_id},
            ).scalar_one()
            if int(er_ok) == 0:
                raise PrerequisiteBlockedError(f"Exam revision '{exam_rev_id}' not found in centre")

        by_id = conn.execute(
            text("SELECT centre_id FROM batches WHERE batch_id = :bid"),
            {"bid": batch_id},
        ).first()
        if by_id is not None:
            raise ConflictError(f"Batch ID '{batch_id}' already exists")

        conn.execute(
            text(
                "INSERT INTO batches "
                "(batch_id, centre_id, exam_id, exam_revision_id, state, request_key, manifest_sha256) "
                "VALUES (:bid, :cid, :eid, :erid, 'received', :rk, :msha)"
            ),
            {
                "bid": batch_id,
                "cid": scope.centre_id,
                "eid": exam_id,
                "erid": exam_rev_id,
                "rk": rk,
                "msha": manifest_sha,
            },
        )
        conn.execute(
            text(
                "INSERT INTO audit_entries "
                "(audit_id, centre_id, actor_id, entity_type, entity_id, action, details_json) "
                "VALUES (:aid, :cid, :actor, 'batch', :eid, 'create_batch', CAST(:det AS jsonb))"
            ),
            {
                "aid": f"aud_{uuid.uuid4().hex[:16]}",
                "cid": scope.centre_id,
                "actor": scope.actor_id,
                "eid": batch_id,
                "det": json.dumps({"exam_id": exam_id, "request_key": rk, "manifest_sha256": manifest_sha}),
            },
        )

    return BatchRef(
        batch_id=batch_id,
        centre_id=scope.centre_id,
        exam_id=exam_id,
        exam_revision_id=exam_rev_id,
        state="received",
        request_key=rk,
        manifest_sha256=manifest_sha,
        deduplicated=False,
    )


def _verify_stage_prerequisites_conn(
    conn: Any,
    *,
    centre_id: str,
    batch_id: str | None,
    stage: str,
    input_revision: Mapping[str, Any],
) -> tuple[str | None, str | None]:
    st = stage.strip().lower()
    exam_id = str(input_revision.get("exam_id") or "").strip() or None

    if batch_id is not None:
        b_row = conn.execute(
            text("SELECT exam_id FROM batches WHERE batch_id = :bid AND centre_id = :cid"),
            {"bid": batch_id, "cid": centre_id},
        ).first()
        if b_row is None:
            raise PrerequisiteBlockedError(f"Batch '{batch_id}' not found in centre '{centre_id}'")
        if exam_id is None:
            exam_id = str(b_row[0])

    if st in {"rubric_draft", "rubric_approve"}:
        erid = str(input_revision.get("exam_revision_id") or "").strip()
        if not erid:
            raise PrerequisiteBlockedError(f"Stage '{stage}' requires exam_revision_id")
        cnt = conn.execute(
            text("SELECT COUNT(*) FROM exam_revisions WHERE centre_id = :cid AND exam_revision_id = :erid"),
            {"cid": centre_id, "erid": erid},
        ).scalar_one()
        if int(cnt) == 0:
            raise PrerequisiteBlockedError(f"Prerequisite exam_revision_id '{erid}' missing")
    elif st in {"grading", "verification"}:
        rrid = str(input_revision.get("rubric_revision_id") or "").strip()
        if not rrid:
            raise PrerequisiteBlockedError(f"Stage '{stage}' requires rubric_revision_id")
        cnt = conn.execute(
            text("SELECT COUNT(*) FROM rubric_revisions WHERE centre_id = :cid AND rubric_revision_id = :rrid"),
            {"cid": centre_id, "rrid": rrid},
        ).scalar_one()
        if int(cnt) == 0:
            raise PrerequisiteBlockedError(f"Prerequisite rubric_revision_id '{rrid}' missing")
        if batch_id is not None:
            mapped_cnt = conn.execute(
                text(
                    "SELECT COUNT(*) FROM answer_map_revisions "
                    "WHERE centre_id = :cid AND batch_id = :bid AND is_current = TRUE"
                ),
                {"cid": centre_id, "bid": batch_id},
            ).scalar_one()
            if int(mapped_cnt) == 0:
                raise PrerequisiteBlockedError(f"Stage '{stage}' requires mapped scripts in batch '{batch_id}'")
    elif st == "feedback":
        srev = str(input_revision.get("score_revision") or "").strip()
        if not srev:
            raise PrerequisiteBlockedError("Stage 'feedback' requires approved score_revision")
        cnt = conn.execute(
            text("SELECT COUNT(*) FROM score_snapshots WHERE centre_id = :cid AND score_revision = :sr AND valid = TRUE"),
            {"cid": centre_id, "sr": srev},
        ).scalar_one()
        if int(cnt) == 0:
            raise PrerequisiteBlockedError(f"Prerequisite valid score_revision '{srev}' missing")
    elif st == "release":
        rep_ids = list(input_revision.get("report_revision_ids") or ())
        if not rep_ids:
            raise PrerequisiteBlockedError("Stage 'release' requires report_revision_ids")
        for rep_id in rep_ids:
            cnt = conn.execute(
                text("SELECT COUNT(*) FROM report_revisions WHERE centre_id = :cid AND report_revision_id = :rrid AND is_current = TRUE"),
                {"cid": centre_id, "rrid": str(rep_id)},
            ).scalar_one()
            if int(cnt) == 0:
                raise PrerequisiteBlockedError(f"Prerequisite current report_revision_id '{rep_id}' missing")
    elif st == "exam_intake":
        doc_id = str(input_revision.get("document_id") or input_revision.get("paper_document_id") or "").strip()
        if doc_id:
            cnt = conn.execute(
                text("SELECT COUNT(*) FROM documents WHERE centre_id = :cid AND document_id = :did"),
                {"cid": centre_id, "did": doc_id},
            ).scalar_one()
            if int(cnt) == 0:
                raise PrerequisiteBlockedError(f"Prerequisite document_id '{doc_id}' missing")

    return batch_id, exam_id


# 2. enqueue_stage
def enqueue_stage(
    scope: Scope,
    batch: BatchRef | str | None,
    stage: str,
    input_revision: Mapping[str, Any],
    *,
    db: DatabaseService,
    max_attempts: int = 3,
) -> JobRef:
    """Enforce prerequisite revisions and enqueue one logical job per (stage, input_revision) inside tenant."""
    cleaned_stage = stage.strip()
    if not cleaned_stage:
        raise InvalidInputError("stage is required")
    if max_attempts < 1:
        raise InvalidInputError("max_attempts must be >= 1")

    batch_id = batch.batch_id if isinstance(batch, BatchRef) else (batch.strip() if isinstance(batch, str) and batch.strip() else None)
    if isinstance(batch, BatchRef) and batch.centre_id != scope.centre_id:
        raise Denied("Cannot enqueue job on batch belonging to another centre")

    norm_inputs = dict(input_revision)
    logical_key = f"{cleaned_stage}:{batch_id or ''}:{_canonical_hash(norm_inputs)}"
    job_id = f"job_{uuid.uuid4().hex[:16]}"

    with db.engine.begin() as conn:
        resolved_batch_id, resolved_exam_id = _verify_stage_prerequisites_conn(
            conn,
            centre_id=scope.centre_id,
            batch_id=batch_id,
            stage=cleaned_stage,
            input_revision=norm_inputs,
        )

        existing = conn.execute(
            text(
                "SELECT job_id, batch_id, exam_id, status, attempt_count, max_attempts "
                "FROM stage_jobs WHERE centre_id = :cid AND logical_key = :lk FOR UPDATE"
            ),
            {"cid": scope.centre_id, "lk": logical_key},
        ).mappings().first()
        if existing is not None:
            return JobRef(
                job_id=str(existing["job_id"]),
                centre_id=scope.centre_id,
                batch_id=existing["batch_id"],
                exam_id=existing["exam_id"],
                stage=cleaned_stage,
                logical_key=logical_key,
                status=str(existing["status"]),
                attempt_count=int(existing["attempt_count"]),
                max_attempts=int(existing["max_attempts"]),
                deduplicated=True,
            )

        conn.execute(
            text(
                "INSERT INTO stage_jobs "
                "(job_id, centre_id, batch_id, exam_id, stage, logical_key, input_revision_json, status, max_attempts) "
                "VALUES (:jid, :cid, :bid, :eid, :st, :lk, CAST(:ir AS jsonb), 'queued', :ma)"
            ),
            {
                "jid": job_id,
                "cid": scope.centre_id,
                "bid": resolved_batch_id,
                "eid": resolved_exam_id,
                "st": cleaned_stage,
                "lk": logical_key,
                "ir": json.dumps(norm_inputs),
                "ma": max_attempts,
            },
        )
        conn.execute(
            text(
                "INSERT INTO audit_entries "
                "(audit_id, centre_id, actor_id, entity_type, entity_id, action, details_json) "
                "VALUES (:aid, :cid, :actor, 'stage_job', :eid, 'enqueue_stage', CAST(:det AS jsonb))"
            ),
            {
                "aid": f"aud_{uuid.uuid4().hex[:16]}",
                "cid": scope.centre_id,
                "actor": scope.actor_id,
                "eid": job_id,
                "det": json.dumps({"stage": cleaned_stage, "batch_id": resolved_batch_id, "logical_key": logical_key}),
            },
        )

    return JobRef(
        job_id=job_id,
        centre_id=scope.centre_id,
        batch_id=resolved_batch_id,
        exam_id=resolved_exam_id,
        stage=cleaned_stage,
        logical_key=logical_key,
        status="queued",
        attempt_count=0,
        max_attempts=max_attempts,
        deduplicated=False,
    )


# 3. claim_job
def claim_job(
    worker_id: str,
    lease_until: datetime | float,
    *,
    db: DatabaseService,
    now: datetime | None = None,
    centre_id: str | None = None,
) -> JobLease | None:
    """Atomically claim one eligible job and return a fenced lease token."""
    wid = worker_id.strip()
    if not wid:
        raise InvalidInputError("worker_id is required to claim a job")
    now_dt = now or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)

    if isinstance(lease_until, (int, float)):
        lease_dt = now_dt + timedelta(seconds=max(1.0, float(lease_until)))
    else:
        lease_dt = lease_until if lease_until.tzinfo is not None else lease_until.replace(tzinfo=timezone.utc)

    lease_token = uuid.uuid4().hex
    attempt_id = f"jatt_{uuid.uuid4().hex[:16]}"
    centre_filter = "AND centre_id = :cid " if centre_id else ""

    with db.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO worker_heartbeats (worker_id, status, last_seen_at, metadata) "
                "VALUES (:wid, 'running', :now, CAST(:md AS jsonb)) "
                "ON CONFLICT (worker_id) DO UPDATE SET status = 'running', last_seen_at = EXCLUDED.last_seen_at"
            ),
            {"wid": wid, "now": now_dt, "md": json.dumps({"centre_id": centre_id})},
        )

        row = conn.execute(
            text(
                "SELECT job_id, centre_id, batch_id, exam_id, stage, input_revision_json, "
                "attempt_count, max_attempts, lease_token AS prev_token, status "
                "FROM stage_jobs "
                "WHERE (status IN ('queued', 'retry_wait') OR (status = 'leased' AND lease_until <= :now)) "
                "AND attempt_count < max_attempts "
                f"{centre_filter}"
                "ORDER BY created_at ASC "
                "FOR UPDATE SKIP LOCKED LIMIT 1"
            ),
            {"now": now_dt, **({"cid": centre_id} if centre_id else {})},
        ).mappings().first()

        if row is None:
            return None

        job_id = str(row["job_id"])
        job_centre = str(row["centre_id"])
        if str(row["status"]) == "leased" and row["prev_token"]:
            conn.execute(
                text(
                    "UPDATE job_attempts SET status = 'expired_lease', finished_at = :now "
                    "WHERE job_id = :jid AND lease_token = :ptok AND status = 'running'"
                ),
                {"now": now_dt, "jid": job_id, "ptok": str(row["prev_token"])},
            )

        next_attempt = int(row["attempt_count"]) + 1
        conn.execute(
            text(
                "UPDATE stage_jobs "
                "SET status = 'leased', worker_id = :wid, lease_token = :ltok, "
                "lease_until = :lu, attempt_count = :att, updated_at = :now "
                "WHERE job_id = :jid"
            ),
            {
                "wid": wid,
                "ltok": lease_token,
                "lu": lease_dt,
                "att": next_attempt,
                "now": now_dt,
                "jid": job_id,
            },
        )
        conn.execute(
            text(
                "INSERT INTO job_attempts "
                "(attempt_id, job_id, centre_id, worker_id, lease_token, attempt_number, status, started_at) "
                "VALUES (:aid, :jid, :cid, :wid, :ltok, :att, 'running', :now)"
            ),
            {
                "aid": attempt_id,
                "jid": job_id,
                "cid": job_centre,
                "wid": wid,
                "ltok": lease_token,
                "att": next_attempt,
                "now": now_dt,
            },
        )

    return JobLease(
        job_id=job_id,
        attempt_id=attempt_id,
        centre_id=job_centre,
        batch_id=row["batch_id"],
        exam_id=row["exam_id"],
        stage=str(row["stage"]),
        worker_id=wid,
        lease_token=lease_token,
        lease_until=lease_dt.isoformat(),
        attempt_number=next_attempt,
        max_attempts=int(row["max_attempts"]),
        input_revision=dict(row["input_revision_json"] or {}),
    )


# 4. run_job
def run_job(
    lease: JobLease,
    adapters: Mapping[str, Callable[[JobLease], Mapping[str, Any]]] | Any,
    *,
    db: DatabaseService,
    storage: PrivateBlobStorage | None = None,
    scope: Scope | None = None,
    deadline: datetime | None = None,
    now: datetime | None = None,
) -> StageResult:
    """Execute pinned stage handler under deadline, persist output blob before atomic commit, and classify errors."""
    now_dt = now or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)

    lease_dt = datetime.fromisoformat(lease.lease_until)
    if lease_dt.tzinfo is None:
        lease_dt = lease_dt.replace(tzinfo=timezone.utc)
    eff_deadline = min(lease_dt, deadline) if deadline is not None else lease_dt

    handler: Callable[[JobLease], Mapping[str, Any]] | None = None
    if isinstance(adapters, Mapping):
        handler = adapters.get(lease.stage) or adapters.get("*")
    elif callable(adapters):
        handler = adapters

    def _finish_error(err_kind: str, att_status: str, detail: str) -> StageResult:
        with db.engine.begin() as conn:
            cur = conn.execute(
                text(
                    "SELECT status, lease_token, attempt_count, max_attempts "
                    "FROM stage_jobs WHERE job_id = :jid FOR UPDATE"
                ),
                {"jid": lease.job_id},
            ).mappings().first()
            if cur is None or str(cur["lease_token"] or "") != lease.lease_token or str(cur["status"]) != "leased":
                raise ConflictError(f"Stale lease token on job '{lease.job_id}'; refusing to commit error")

            if err_kind == "invalid_content":
                next_job_status = "failed_permanent"
            elif int(cur["attempt_count"]) < int(cur["max_attempts"]):
                next_job_status = "retry_wait"
            else:
                next_job_status = "manual_intervention"

            conn.execute(
                text(
                    "UPDATE stage_jobs SET status = :st, last_error_kind = :ek, last_error_detail = :ed, "
                    "lease_token = NULL, lease_until = NULL, updated_at = NOW() WHERE job_id = :jid"
                ),
                {"st": next_job_status, "ek": err_kind, "ed": detail[:500], "jid": lease.job_id},
            )
            conn.execute(
                text(
                    "UPDATE job_attempts SET status = :ast, error_detail = :ed, finished_at = NOW() "
                    "WHERE attempt_id = :aid"
                ),
                {"ast": att_status, "ed": detail[:500], "aid": lease.attempt_id},
            )
        return StageResult(
            job_id=lease.job_id,
            attempt_id=lease.attempt_id,
            stage=lease.stage,
            status=next_job_status,
            error_kind=err_kind,
            error_detail=detail[:500],
        )

    if now_dt > eff_deadline:
        return _finish_error("retryable", "retryable_error", "Worker lease/deadline expired before execution")

    try:
        raw_out = dict(handler(lease)) if handler is not None else {"stage": lease.stage, "status": "completed", "pinned_inputs": lease.input_revision}
    except (InvalidInputError, Denied, PrerequisiteBlockedError, ConflictError, ValueError) as exc:
        return _finish_error("invalid_content", "invalid_content", str(exc) or type(exc).__name__)
    except (TimeoutError, ConnectionError, OperationalError) as exc:
        return _finish_error("retryable", "retryable_error", str(exc) or type(exc).__name__)
    except Exception as exc:
        return _finish_error("retryable", "retryable_error", str(exc) or type(exc).__name__)

    # Store output payload BEFORE atomically committing the output pointer!
    blob_key: str | None = None
    if storage is not None and scope is not None:
        blob_key = f"jobs/{lease.job_id}/attempt_{lease.attempt_number}.json"
        storage.write_bytes(
            scope,
            blob_key,
            (json.dumps(raw_out, sort_keys=True, indent=2) + "\n").encode("utf-8"),
        )

    output_pointer = {
        "blob_key": blob_key,
        "output_sha256": _canonical_hash(raw_out),
        "revision_id": raw_out.get("revision_id") or raw_out.get("exam_revision_id") or raw_out.get("rubric_revision_id"),
        "stage": lease.stage,
        "attempt_number": lease.attempt_number,
    }

    with db.engine.begin() as conn:
        cur = conn.execute(
            text(
                "SELECT status, lease_token FROM stage_jobs WHERE job_id = :jid FOR UPDATE"
            ),
            {"jid": lease.job_id},
        ).mappings().first()
        if cur is None or str(cur["lease_token"] or "") != lease.lease_token or str(cur["status"]) != "leased":
            raise ConflictError(
                f"Stale lease token '{lease.lease_token}' on job '{lease.job_id}'; output pointer rejected"
            )

        conn.execute(
            text(
                "UPDATE stage_jobs "
                "SET status = 'succeeded', output_pointer_json = CAST(:op AS jsonb), "
                "committed_at = NOW(), last_error_kind = NULL, last_error_detail = NULL, "
                "lease_token = NULL, lease_until = NULL, updated_at = NOW() "
                "WHERE job_id = :jid"
            ),
            {"op": json.dumps(output_pointer), "jid": lease.job_id},
        )
        conn.execute(
            text(
                "UPDATE job_attempts SET status = 'succeeded', finished_at = NOW() "
                "WHERE attempt_id = :aid"
            ),
            {"aid": lease.attempt_id},
        )
        conn.execute(
            text(
                "INSERT INTO audit_entries "
                "(audit_id, centre_id, actor_id, entity_type, entity_id, action, details_json) "
                "VALUES (:aid, :cid, :actor, 'stage_job', :eid, 'commit_job_output', CAST(:det AS jsonb))"
            ),
            {
                "aid": f"aud_{uuid.uuid4().hex[:16]}",
                "cid": lease.centre_id,
                "actor": lease.worker_id,
                "eid": lease.job_id,
                "det": json.dumps(output_pointer),
            },
        )

    return StageResult(
        job_id=lease.job_id,
        attempt_id=lease.attempt_id,
        stage=lease.stage,
        status="succeeded",
        output_pointer=output_pointer,
    )


# 5. recover_jobs
def recover_jobs(
    now: datetime | None,
    retry_policy: Mapping[str, Any] | None = None,
    *,
    db: DatabaseService,
    centre_id: str | None = None,
) -> RecoverySummary:
    """Requeue expired or transient jobs within retry limits, preserving committed outputs and escalating exhausted jobs."""
    now_dt = now or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    policy_max = int((retry_policy or {}).get("max_attempts", 3))
    centre_filter = "AND centre_id = :cid " if centre_id else ""

    requeued: list[str] = []
    preserved: list[str] = []
    manual: list[str] = []

    with db.engine.begin() as conn:
        rows = conn.execute(
            text(
                "SELECT job_id, status, attempt_count, max_attempts, lease_token, committed_at, output_pointer_json, last_error_kind "
                "FROM stage_jobs "
                "WHERE (status = 'retry_wait' OR (status = 'leased' AND lease_until <= :now) "
                "OR status IN ('failed_permanent', 'manual_intervention')) "
                f"{centre_filter}"
                "FOR UPDATE"
            ),
            {"now": now_dt, **({"cid": centre_id} if centre_id else {})},
        ).mappings().all()

        for r in rows:
            jid = str(r["job_id"])
            st = str(r["status"])
            eff_max = min(policy_max, int(r["max_attempts"]))

            # Preserve committed work unconditionally
            if r["committed_at"] is not None or r["output_pointer_json"] is not None:
                if st != "succeeded":
                    conn.execute(
                        text(
                            "UPDATE stage_jobs SET status = 'succeeded', lease_token = NULL, lease_until = NULL, updated_at = :now "
                            "WHERE job_id = :jid"
                        ),
                        {"now": now_dt, "jid": jid},
                    )
                    preserved.append(jid)
                continue

            if st in {"failed_permanent", "manual_intervention"}:
                manual.append(jid)
                continue

            if st == "leased" and r["lease_token"]:
                conn.execute(
                    text(
                        "UPDATE job_attempts SET status = 'expired_lease', finished_at = :now "
                        "WHERE job_id = :jid AND lease_token = :ltok AND status = 'running'"
                    ),
                    {"now": now_dt, "jid": jid, "ltok": str(r["lease_token"])},
                )

            if int(r["attempt_count"]) < eff_max:
                conn.execute(
                    text(
                        "UPDATE stage_jobs SET status = 'queued', worker_id = NULL, lease_token = NULL, "
                        "lease_until = NULL, updated_at = :now WHERE job_id = :jid"
                    ),
                    {"now": now_dt, "jid": jid},
                )
                requeued.append(jid)
            else:
                conn.execute(
                    text(
                        "UPDATE stage_jobs SET status = 'manual_intervention', worker_id = NULL, "
                        "lease_token = NULL, lease_until = NULL, updated_at = :now WHERE job_id = :jid"
                    ),
                    {"now": now_dt, "jid": jid},
                )
                manual.append(jid)

    return RecoverySummary(
        checked_at=now_dt.isoformat(),
        requeued_count=len(requeued),
        preserved_committed_count=len(preserved),
        manual_intervention_count=len(manual),
        requeued_job_ids=tuple(requeued),
        preserved_job_ids=tuple(preserved),
        manual_intervention_job_ids=tuple(manual),
    )


# 6. get_batch_status
def get_batch_status(
    scope: Scope,
    batch_id: str,
    *,
    db: DatabaseService,
) -> BatchStatus:
    """Return operational counts, checkpoints, blockers, failure reasons, and release state without leaking script content."""
    bid = batch_id.strip()
    if not bid:
        raise InvalidInputError("batch_id is required")

    with db.engine.connect() as conn:
        b_row = conn.execute(
            text(
                "SELECT batch_id, centre_id, exam_id, state FROM batches "
                "WHERE batch_id = :bid AND centre_id = :cid"
            ),
            {"bid": bid, "cid": scope.centre_id},
        ).mappings().first()
        if b_row is None:
            raise InvalidInputError(f"Batch '{bid}' not found in centre '{scope.centre_id}'")

        sr_rows = conn.execute(
            text(
                "SELECT script_revision_id, state, binding_status, blocks_release "
                "FROM script_revisions WHERE centre_id = :cid AND batch_id = :bid AND is_current = TRUE"
            ),
            {"cid": scope.centre_id, "bid": bid},
        ).mappings().all()

        script_counts: dict[str, int] = {"total": len(sr_rows)}
        binding_counts: dict[str, int] = {}
        for r in sr_rows:
            st = str(r["state"])
            bst = str(r["binding_status"])
            script_counts[st] = script_counts.get(st, 0) + 1
            binding_counts[bst] = binding_counts.get(bst, 0) + 1

        rev_rows = conn.execute(
            text(
                "SELECT severity, blocks_release, COUNT(*) AS cnt "
                "FROM review_items WHERE centre_id = :cid AND batch_id = :bid AND status = 'open' "
                "GROUP BY severity, blocks_release"
            ),
            {"cid": scope.centre_id, "bid": bid},
        ).mappings().all()
        open_total = 0
        release_blockers = 0
        by_sev: dict[str, int] = {}
        for rr in rev_rows:
            cnt = int(rr["cnt"])
            open_total += cnt
            sev = str(rr["severity"])
            by_sev[sev] = by_sev.get(sev, 0) + cnt
            if bool(rr["blocks_release"]):
                release_blockers += cnt

        job_rows = conn.execute(
            text(
                "SELECT job_id, stage, status, last_error_kind, last_error_detail "
                "FROM stage_jobs WHERE centre_id = :cid AND batch_id = :bid ORDER BY created_at"
            ),
            {"cid": scope.centre_id, "bid": bid},
        ).mappings().all()
        job_counts: dict[str, int] = {}
        failure_reasons: list[dict[str, Any]] = []
        for jr in job_rows:
            jst = str(jr["status"])
            job_counts[jst] = job_counts.get(jst, 0) + 1
            if jr["last_error_kind"]:
                failure_reasons.append(
                    {
                        "job_id": str(jr["job_id"]),
                        "stage": str(jr["stage"]),
                        "status": jst,
                        "error_kind": str(jr["last_error_kind"]),
                    }
                )

        ocr_cp_cnt = conn.execute(
            text("SELECT COUNT(*) FROM ocr_checkpoints WHERE centre_id = :cid"),
            {"cid": scope.centre_id},
        ).scalar_one()

        del_rows = conn.execute(
            text(
                "SELECT status, COUNT(*) AS cnt FROM delivery_records "
                "WHERE centre_id = :cid AND batch_id = :bid GROUP BY status"
            ),
            {"cid": scope.centre_id, "bid": bid},
        ).mappings().all()
        del_counts = {str(d["status"]): int(d["cnt"]) for d in del_rows}

    return BatchStatus(
        batch_id=bid,
        centre_id=scope.centre_id,
        exam_id=str(b_row["exam_id"]),
        state=str(b_row["state"]),
        script_counts=script_counts,
        binding_counts=binding_counts,
        checkpoints={"ocr_checkpoints": int(ocr_cp_cnt), "jobs": job_counts},
        review_blockers={"open_total": open_total, "release_blockers": release_blockers, "by_severity": by_sev},
        failure_reasons=tuple(failure_reasons),
        release_state={"batch_state": str(b_row["state"]), "deliveries": del_counts},
    )


# 7. purge_batch
def purge_batch(
    scope: Scope,
    batch_id: str,
    retention_policy: RetentionPolicy | Mapping[str, Any] | None = None,
    *,
    db: DatabaseService,
    storage: PrivateBlobStorage,
) -> DeletionReceipt:
    """Apply scoped deletion of original scans, derived blobs, replay payloads, and batch DB records per retention lifecycle."""
    if scope.granted_role not in APPROVAL_AND_RELEASE_ROLES:
        raise Denied("Only owner or tutor can purge batch data")

    bid = batch_id.strip()
    if not bid:
        raise InvalidInputError("batch_id is required to purge batch")

    if isinstance(retention_policy, RetentionPolicy):
        pol = retention_policy
    elif isinstance(retention_policy, Mapping):
        pol = RetentionPolicy(
            backup_expiry_days=int(retention_policy.get("backup_expiry_days", 30)),
            purge_blobs_immediately=bool(retention_policy.get("purge_blobs_immediately", True)),
            preserve_audit_metadata=bool(retention_policy.get("preserve_audit_metadata", True)),
        )
    else:
        pol = RetentionPolicy()

    deletion_id = f"delb_{uuid.uuid4().hex[:16]}"
    counts: dict[str, int] = {}
    removed_immediately: list[str] = []

    with db.engine.begin() as conn:
        b_row = conn.execute(
            text("SELECT batch_id FROM batches WHERE centre_id = :cid AND batch_id = :bid FOR UPDATE"),
            {"cid": scope.centre_id, "bid": bid},
        ).first()
        if b_row is None:
            raise InvalidInputError(f"Batch '{bid}' not found in centre '{scope.centre_id}'")

        sr_rows = conn.execute(
            text(
                "SELECT script_revision_id, script_id, document_id FROM script_revisions "
                "WHERE centre_id = :cid AND batch_id = :bid"
            ),
            {"cid": scope.centre_id, "bid": bid},
        ).mappings().all()
        srev_ids = [str(r["script_revision_id"]) for r in sr_rows]
        script_ids = sorted({str(r["script_id"]) for r in sr_rows})
        doc_ids = sorted({str(r["document_id"]) for r in sr_rows})

        # Delete replay blobs, crops, release snapshots, job blobs, and original script blobs if configured
        blob_deletes = 0
        if pol.purge_blobs_immediately:
            for sid in script_ids:
                blob_deletes += purge_script_replay_cache(storage, scope, sid)
                blob_deletes += storage.delete_prefix(scope, f"crops/{sid}")
            blob_deletes += storage.delete_prefix(scope, f"releases/{bid}")
            job_rows = conn.execute(
                text("SELECT job_id FROM stage_jobs WHERE centre_id = :cid AND batch_id = :bid"),
                {"cid": scope.centre_id, "bid": bid},
            ).all()
            for (jid,) in job_rows:
                blob_deletes += storage.delete_prefix(scope, f"jobs/{jid}")
            for did in doc_ids:
                doc_blob = conn.execute(
                    text("SELECT blob_key FROM documents WHERE centre_id = :cid AND document_id = :did"),
                    {"cid": scope.centre_id, "did": did},
                ).first()
                if doc_blob and doc_blob[0]:
                    blob_deletes += storage.delete_prefix(scope, str(doc_blob[0]))
            removed_immediately.append("original_scripts_crops_replay_and_release_blobs")
        counts["blobs_deleted"] = blob_deletes

        # Delete DB rows in dependency order inside tenant scope
        for tbl in (
            "release_amendments",
            "delivery_records",
            "release_receipts",
            "report_revisions",
            "review_decisions",
            "review_items",
            "run_usage_telemetry",
            "score_snapshots",
            "score_drafts",
            "answer_map_revisions",
            "stage_jobs",
        ):
            res = conn.execute(
                text(f"DELETE FROM {tbl} WHERE centre_id = :cid AND batch_id = :bid"),
                {"cid": scope.centre_id, "bid": bid},
            )
            counts[tbl] = int(res.rowcount or 0)

        for srev_id in srev_ids:
            for tbl in (
                "feedback_approvals",
                "feedback_revisions",
                "criterion_decisions",
                "score_approvals",
                "second_read_records",
                "criterion_drafts",
                "question_evaluations",
            ):
                res = conn.execute(
                    text(f"DELETE FROM {tbl} WHERE centre_id = :cid AND script_revision_id = :srid"),
                    {"cid": scope.centre_id, "srid": srev_id},
                )
                counts[tbl] = counts.get(tbl, 0) + int(res.rowcount or 0)

        res_sr = conn.execute(
            text("DELETE FROM script_revisions WHERE centre_id = :cid AND batch_id = :bid"),
            {"cid": scope.centre_id, "bid": bid},
        )
        counts["script_revisions"] = int(res_sr.rowcount or 0)
        res_b = conn.execute(
            text("DELETE FROM batches WHERE centre_id = :cid AND batch_id = :bid"),
            {"cid": scope.centre_id, "bid": bid},
        )
        counts["batches"] = int(res_b.rowcount or 0)
        removed_immediately.append("batch_db_rows_and_derived_artifacts")

        backup_note = f"PostgreSQL WAL/snapshot backups expire automatically within {pol.backup_expiry_days} days; immutable audit trail retained."
        conn.execute(
            text(
                "INSERT INTO batch_deletions "
                "(deletion_id, centre_id, batch_id, retention_policy_json, deleted_counts_json, backup_expiry_note, purged_by) "
                "VALUES (:did, :cid, :bid, CAST(:rp AS jsonb), CAST(:dc AS jsonb), :bn, :actor)"
            ),
            {
                "did": deletion_id,
                "cid": scope.centre_id,
                "bid": bid,
                "rp": json.dumps(
                    {
                        "backup_expiry_days": pol.backup_expiry_days,
                        "purge_blobs_immediately": pol.purge_blobs_immediately,
                        "preserve_audit_metadata": pol.preserve_audit_metadata,
                    }
                ),
                "dc": json.dumps(counts),
                "bn": backup_note,
                "actor": scope.actor_id,
            },
        )
        conn.execute(
            text(
                "INSERT INTO audit_entries "
                "(audit_id, centre_id, actor_id, entity_type, entity_id, action, details_json) "
                "VALUES (:aid, :cid, :actor, 'batch', :eid, 'purge_batch', CAST(:det AS jsonb))"
            ),
            {
                "aid": f"aud_{uuid.uuid4().hex[:16]}",
                "cid": scope.centre_id,
                "actor": scope.actor_id,
                "eid": bid,
                "det": json.dumps({"deletion_id": deletion_id, "counts": counts, "backup_expiry_days": pol.backup_expiry_days}),
            },
        )

    return DeletionReceipt(
        deletion_id=deletion_id,
        centre_id=scope.centre_id,
        batch_id=bid,
        deleted_counts=counts,
        removed_immediately=tuple(removed_immediately),
        removed_on_backup_expiry=backup_note,
        purged_by=scope.actor_id,
    )
