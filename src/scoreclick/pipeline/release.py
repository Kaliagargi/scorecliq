"""Stage 10 · release and correction: student report assembly, release validation, idempotent commit, delivery, and amendment."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from xml.sax.saxutils import escape as _xml_escape

from sqlalchemy import text

from scoreclick.core.auth import Scope
from scoreclick.core.domain import APPROVAL_AND_RELEASE_ROLES, Role, ScriptRevisionState
from scoreclick.core.errors import ConflictError, Denied, InvalidInputError, PrerequisiteBlockedError
from scoreclick.db.engine import DatabaseService
from scoreclick.pipeline.review_feedback import ApprovedScore, FeedbackDraft, FeedbackRevision
from scoreclick.storage.blobs import PrivateBlobStorage

ALLOWED_DESTINATIONS = frozenset({"sandbox", "email_stub", "portal_stub"})


@dataclass(frozen=True, slots=True)
class ReportDraft:
    """Immutable report payload keeping pseudonymous recipient association separate from display names."""

    report_revision_id: str
    script_revision_id: str
    script_id: str
    batch_id: str
    score_revision: str
    feedback_revision_id: str
    recipient_ref: str
    version: int
    total_half_marks: int
    max_half_marks: int
    question_marks: tuple[dict[str, Any], ...]
    summary_note: str
    revision_advice: tuple[dict[str, Any], ...]
    report_hash: str
    is_amended: bool = False
    supersedes_report_revision_id: str | None = None

    def to_report_payload(self) -> dict[str, Any]:
        """Return student-facing report content without display names or internal review chatter."""
        return {
            "report_revision_id": self.report_revision_id,
            "script_revision_id": self.script_revision_id,
            "script_id": self.script_id,
            "score_revision": self.score_revision,
            "feedback_revision_id": self.feedback_revision_id,
            "version": self.version,
            "total_half_marks": self.total_half_marks,
            "max_half_marks": self.max_half_marks,
            "total_marks": self.total_half_marks / 2.0,
            "max_marks": self.max_half_marks / 2.0,
            "question_marks": list(self.question_marks),
            "summary_note": self.summary_note,
            "revision_advice": list(self.revision_advice),
            "is_amended": self.is_amended,
            "supersedes_report_revision_id": self.supersedes_report_revision_id,
            "report_hash": self.report_hash,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            **self.to_report_payload(),
            "batch_id": self.batch_id,
            "recipient_ref": self.recipient_ref,
        }


@dataclass(frozen=True, slots=True)
class ReleaseBlocker:
    """Blocking reason preventing release of a selected report or keeping an unselected script pending."""

    script_revision_id: str
    script_id: str
    report_revision_id: str | None
    code: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "script_revision_id": self.script_revision_id,
            "script_id": self.script_id,
            "report_revision_id": self.report_revision_id,
            "code": self.code,
            "message": self.message,
        }


@dataclass(frozen=True, slots=True)
class ReleasePlan:
    """Validated release selection with explicit blockers, unselected pending reasons, and late-delivery visibility."""

    batch_id: str
    centre_id: str
    valid: bool
    selected_report_ids: tuple[str, ...]
    ready_reports: tuple[ReportDraft, ...]
    blockers: tuple[ReleaseBlocker, ...]
    pending_unselected: tuple[dict[str, Any], ...]
    late_delivery: bool
    next_test_at: str | None
    checked_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "centre_id": self.centre_id,
            "valid": self.valid,
            "selected_report_ids": list(self.selected_report_ids),
            "ready_reports": [r.to_dict() for r in self.ready_reports],
            "blockers": [b.to_dict() for b in self.blockers],
            "pending_unselected": list(self.pending_unselected),
            "late_delivery": self.late_delivery,
            "next_test_at": self.next_test_at,
            "checked_at": self.checked_at,
        }


@dataclass(frozen=True, slots=True)
class DeliveryRecord:
    """Per-report delivery state tracked uniquely per (centre_id, report_revision_id, recipient_ref)."""

    delivery_id: str
    release_id: str
    centre_id: str
    batch_id: str
    script_revision_id: str
    report_revision_id: str
    recipient_ref: str
    destination: str
    status: str  # pending | confirmed | uncertain | failed
    attempt_count: int
    blob_key: str | None = None
    external_ref: str | None = None
    error_detail: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "delivery_id": self.delivery_id,
            "release_id": self.release_id,
            "centre_id": self.centre_id,
            "batch_id": self.batch_id,
            "script_revision_id": self.script_revision_id,
            "report_revision_id": self.report_revision_id,
            "recipient_ref": self.recipient_ref,
            "destination": self.destination,
            "status": self.status,
            "attempt_count": self.attempt_count,
            "blob_key": self.blob_key,
            "external_ref": self.external_ref,
            "error_detail": self.error_detail,
        }


@dataclass(frozen=True, slots=True)
class ReleaseReceipt:
    """Idempotent transactionally committed release receipt."""

    release_id: str
    centre_id: str
    batch_id: str
    request_key: str
    selection_hash: str
    destination: str
    batch_state: str
    late_delivery: bool
    released_by: str
    deliveries: tuple[DeliveryRecord, ...]
    idempotent_replay: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "release_id": self.release_id,
            "centre_id": self.centre_id,
            "batch_id": self.batch_id,
            "request_key": self.request_key,
            "selection_hash": self.selection_hash,
            "destination": self.destination,
            "batch_state": self.batch_state,
            "late_delivery": self.late_delivery,
            "released_by": self.released_by,
            "idempotent_replay": self.idempotent_replay,
            "deliveries": [d.to_dict() for d in self.deliveries],
        }


@dataclass(frozen=True, slots=True)
class DeliveryResult:
    """Result of delivering or reconciling a single report delivery record."""

    delivery_id: str
    report_revision_id: str
    destination: str
    status: str  # pending | confirmed | uncertain | failed
    reconciled: bool
    blob_key: str | None = None
    external_ref: str | None = None
    detail: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "delivery_id": self.delivery_id,
            "report_revision_id": self.report_revision_id,
            "destination": self.destination,
            "status": self.status,
            "reconciled": self.reconciled,
            "blob_key": self.blob_key,
            "external_ref": self.external_ref,
            "detail": self.detail,
        }


@dataclass(frozen=True, slots=True)
class DraftRevision:
    """Amendment record requiring fresh review and approval while keeping prior version distinct."""

    amendment_id: str
    prior_report_revision_id: str
    script_revision_id: str
    new_state: str
    invalidated_approvals: int
    reason: str
    amended_by: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "amendment_id": self.amendment_id,
            "prior_report_revision_id": self.prior_report_revision_id,
            "script_revision_id": self.script_revision_id,
            "new_state": self.new_state,
            "invalidated_approvals": self.invalidated_approvals,
            "reason": self.reason,
            "amended_by": self.amended_by,
        }


def _require_release_role(scope: Scope, action_label: str) -> None:
    if scope.granted_role not in APPROVAL_AND_RELEASE_ROLES:
        raise Denied(f"Only owner or tutor can {action_label}; got '{scope.granted_role.value}'")


def _canonical_hash(obj: Any) -> str:
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


# 1. build_student_report
def build_student_report(
    score_set: ApprovedScore | Mapping[str, Any],
    feedback: FeedbackRevision | FeedbackDraft | Mapping[str, Any],
    binding: Mapping[str, Any],
    *,
    scope: Scope | None = None,
    db: DatabaseService | None = None,
) -> ReportDraft:
    """Assemble checked question marks and revision advice with exact totals, keeping association separate from display names."""
    if isinstance(score_set, ApprovedScore):
        srev_id = score_set.script_revision_id
        sid = score_set.script_id
        score_rev = score_set.score_revision
        total_hm = score_set.total_half_marks
        max_hm = score_set.max_half_marks
        q_scores = score_set.question_scores
    else:
        srev_id = str(score_set["script_revision_id"])
        sid = str(score_set.get("script_id", ""))
        score_rev = str(score_set["score_revision"])
        total_hm = int(score_set["total_half_marks"])
        max_hm = int(score_set["max_half_marks"])
        q_scores = dict(score_set.get("question_scores") or score_set["question_scores_json"])

    if isinstance(feedback, FeedbackRevision):
        frev_id = feedback.feedback_revision_id
        fb_draft = feedback.draft
        if not feedback.valid or feedback.validation_status != "valid":
            raise InvalidInputError(f"Feedback revision '{frev_id}' is not valid for report assembly")
    elif isinstance(feedback, FeedbackDraft):
        frev_id = f"frev_inline_{_canonical_hash(feedback.to_dict())[:12]}"
        fb_draft = feedback
    else:
        frev_id = str(feedback.get("feedback_revision_id") or f"frev_inline_{_canonical_hash(feedback)[:12]}")
        raw_draft = feedback.get("draft", feedback)
        from scoreclick.pipeline.review_feedback import _draft_from_feedback_json

        fb_draft = _draft_from_feedback_json(raw_draft)
        if feedback.get("valid") is False or raw_draft.get("validation_status") == "invalid":
            raise InvalidInputError(f"Feedback revision '{frev_id}' is invalidated")

    if fb_draft.script_revision_id != srev_id:
        raise InvalidInputError(
            f"Feedback script_revision_id '{fb_draft.script_revision_id}' does not match '{srev_id}'"
        )
    if fb_draft.score_revision != score_rev:
        raise InvalidInputError(
            f"Feedback pinned to score_revision '{fb_draft.score_revision}', expected '{score_rev}'"
        )
    if fb_draft.total_half_marks != total_hm or fb_draft.max_half_marks != max_hm:
        raise InvalidInputError(
            f"Feedback totals {fb_draft.total_half_marks}/{fb_draft.max_half_marks} "
            f"disagree with score_set {total_hm}/{max_hm}"
        )

    bind_srev = str(binding.get("script_revision_id") or srev_id)
    if bind_srev != srev_id:
        raise InvalidInputError(f"Binding script_revision_id '{bind_srev}' does not match '{srev_id}'")
    if str(binding.get("binding_status", "valid")) != "valid" or bool(binding.get("blocks_release", False)):
        raise PrerequisiteBlockedError(f"Script '{srev_id}' binding is invalid or blocks release")

    recipient_ref = str(binding.get("student_ref") or binding.get("recipient_ref") or "").strip()
    if not recipient_ref:
        raise InvalidInputError("Pseudonymous student_ref / recipient_ref is required in binding")
    batch_id = str(binding.get("batch_id") or "")

    # Verify per-question marks consistency & assemble ordered report marks
    question_marks: list[dict[str, Any]] = []
    for qid in sorted(q_scores.keys()):
        qm = q_scores[qid]
        aw = int(qm["awarded_half_marks"])
        mx = int(qm["max_half_marks"])
        if qid in fb_draft.question_marks and int(fb_draft.question_marks[qid]) != aw:
            raise InvalidInputError(f"Feedback marks mismatch on '{qid}': {fb_draft.question_marks[qid]} != {aw}")
        question_marks.append(
            {
                "question_id": qid,
                "awarded_half_marks": aw,
                "max_half_marks": mx,
                "awarded_marks": aw / 2.0,
                "max_marks": mx / 2.0,
            }
        )

    advice_items: list[dict[str, Any]] = []
    for it in fb_draft.items:
        qm = q_scores.get(it.question_id)
        if qm is not None and (it.awarded_half_marks != int(qm["awarded_half_marks"]) or it.max_half_marks != int(qm["max_half_marks"])):
            raise InvalidInputError(f"Feedback item marks mismatch on '{it.question_id}'")
        advice_items.append(it.to_dict())

    supersedes_id = binding.get("supersedes_report_revision_id")
    is_amended = bool(supersedes_id)

    payload_basis = {
        "script_revision_id": srev_id,
        "score_revision": score_rev,
        "feedback_revision_id": frev_id,
        "total_half_marks": total_hm,
        "max_half_marks": max_hm,
        "question_marks": question_marks,
        "summary_note": fb_draft.summary_note,
        "revision_advice": advice_items,
        "supersedes_report_revision_id": supersedes_id,
    }
    report_hash = _canonical_hash(payload_basis)
    version = 1
    report_rev_id = f"rep_{srev_id[-8:]}_v{version}_{report_hash[:8]}"

    if db is not None and scope is not None:
        with db.engine.begin() as conn:
            existing = conn.execute(
                text(
                    "SELECT report_revision_id, version, report_hash, is_amended, supersedes_report_revision_id "
                    "FROM report_revisions "
                    "WHERE centre_id = :cid AND script_revision_id = :srid "
                    "AND score_revision = :srev AND feedback_revision_id = :frid"
                ),
                {"cid": scope.centre_id, "srid": srev_id, "srev": score_rev, "frid": frev_id},
            ).mappings().first()
            if existing is not None:
                return ReportDraft(
                    report_revision_id=str(existing["report_revision_id"]),
                    script_revision_id=srev_id,
                    script_id=sid,
                    batch_id=batch_id,
                    score_revision=score_rev,
                    feedback_revision_id=frev_id,
                    recipient_ref=recipient_ref,
                    version=int(existing["version"]),
                    total_half_marks=total_hm,
                    max_half_marks=max_hm,
                    question_marks=tuple(question_marks),
                    summary_note=fb_draft.summary_note,
                    revision_advice=tuple(advice_items),
                    report_hash=str(existing["report_hash"]),
                    is_amended=bool(existing["is_amended"]),
                    supersedes_report_revision_id=existing["supersedes_report_revision_id"],
                )

            max_ver = conn.execute(
                text(
                    "SELECT COALESCE(MAX(version), 0) FROM report_revisions "
                    "WHERE centre_id = :cid AND script_revision_id = :srid"
                ),
                {"cid": scope.centre_id, "srid": srev_id},
            ).scalar_one()
            prior_rep = conn.execute(
                text(
                    "SELECT report_revision_id, is_amended FROM report_revisions "
                    "WHERE centre_id = :cid AND script_revision_id = :srid "
                    "ORDER BY version DESC LIMIT 1"
                ),
                {"cid": scope.centre_id, "srid": srev_id},
            ).mappings().first()
            if supersedes_id is None and prior_rep is not None and bool(prior_rep["is_amended"]):
                supersedes_id = str(prior_rep["report_revision_id"])
                is_amended = True

            version = int(max_ver) + 1
            report_rev_id = f"rep_{srev_id[-8:]}_v{version}_{report_hash[:8]}"

            draft = ReportDraft(
                report_revision_id=report_rev_id,
                script_revision_id=srev_id,
                script_id=sid,
                batch_id=batch_id,
                score_revision=score_rev,
                feedback_revision_id=frev_id,
                recipient_ref=recipient_ref,
                version=version,
                total_half_marks=total_hm,
                max_half_marks=max_hm,
                question_marks=tuple(question_marks),
                summary_note=fb_draft.summary_note,
                revision_advice=tuple(advice_items),
                report_hash=report_hash,
                is_amended=is_amended,
                supersedes_report_revision_id=supersedes_id,
            )

            conn.execute(
                text(
                    "UPDATE report_revisions SET is_current = FALSE "
                    "WHERE centre_id = :cid AND script_revision_id = :srid AND is_current = TRUE"
                ),
                {"cid": scope.centre_id, "srid": srev_id},
            )
            conn.execute(
                text(
                    "INSERT INTO report_revisions "
                    "(report_revision_id, centre_id, batch_id, script_revision_id, score_revision, "
                    "feedback_revision_id, recipient_ref, version, is_current, is_amended, "
                    "supersedes_report_revision_id, report_hash, report_json) "
                    "VALUES (:rrid, :cid, :bid, :srid, :srev, :frid, :rref, :ver, TRUE, :amd, :sup, :rh, CAST(:rj AS jsonb))"
                ),
                {
                    "rrid": report_rev_id,
                    "cid": scope.centre_id,
                    "bid": batch_id,
                    "srid": srev_id,
                    "srev": score_rev,
                    "frid": frev_id,
                    "rref": recipient_ref,
                    "ver": version,
                    "amd": is_amended,
                    "sup": supersedes_id,
                    "rh": report_hash,
                    "rj": json.dumps(draft.to_report_payload()),
                },
            )
            return draft

    return ReportDraft(
        report_revision_id=report_rev_id,
        script_revision_id=srev_id,
        script_id=sid,
        batch_id=batch_id,
        score_revision=score_rev,
        feedback_revision_id=frev_id,
        recipient_ref=recipient_ref,
        version=version,
        total_half_marks=total_hm,
        max_half_marks=max_hm,
        question_marks=tuple(question_marks),
        summary_note=fb_draft.summary_note,
        revision_advice=tuple(advice_items),
        report_hash=report_hash,
        is_amended=is_amended,
        supersedes_report_revision_id=supersedes_id,
    )


def _parse_iso_dt(value: str | datetime | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    cleaned = str(value).strip()
    if not cleaned:
        return None
    dt = datetime.fromisoformat(cleaned)
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _draft_from_report_row(row: Mapping[str, Any]) -> ReportDraft:
    rj = dict(row["report_json"])
    return ReportDraft(
        report_revision_id=str(row["report_revision_id"]),
        script_revision_id=str(row["script_revision_id"]),
        script_id=str(rj.get("script_id", "")),
        batch_id=str(row["batch_id"]),
        score_revision=str(row["score_revision"]),
        feedback_revision_id=str(row["feedback_revision_id"]),
        recipient_ref=str(row["recipient_ref"]),
        version=int(row["version"]),
        total_half_marks=int(rj["total_half_marks"]),
        max_half_marks=int(rj["max_half_marks"]),
        question_marks=tuple(dict(q) for q in rj.get("question_marks", [])),
        summary_note=str(rj.get("summary_note", "")),
        revision_advice=tuple(dict(a) for a in rj.get("revision_advice", [])),
        report_hash=str(row["report_hash"]),
        is_amended=bool(row["is_amended"]),
        supersedes_report_revision_id=row["supersedes_report_revision_id"],
    )


# 2. validate_release
def validate_release(
    scope: Scope,
    batch: str,
    selected_report_revisions: Sequence[str],
    *,
    db: DatabaseService,
    next_test_at: str | datetime | None = None,
    now: datetime | None = None,
) -> ReleasePlan:
    """Validate explicit report selections against current bindings and score/feedback approval pairs, and show unselected pending reasons."""
    _require_release_role(scope, "validate release")
    batch_id = batch.strip()
    if not batch_id:
        raise InvalidInputError("batch_id is required for release validation")

    selected = [str(r).strip() for r in selected_report_revisions if str(r).strip()]
    if not selected:
        raise InvalidInputError("At least one report_revision_id must be selected for release")
    if len(set(selected)) != len(selected):
        raise InvalidInputError("Duplicate report_revision_id in release selection")

    checked_dt = now or datetime.now(timezone.utc)
    if checked_dt.tzinfo is None:
        checked_dt = checked_dt.replace(tzinfo=timezone.utc)
    next_dt = _parse_iso_dt(next_test_at)
    late_delivery = bool(next_dt is not None and checked_dt > next_dt)

    ready_reports: list[ReportDraft] = []
    blockers: list[ReleaseBlocker] = []
    selected_srev_ids: set[str] = set()

    with db.engine.connect() as conn:
        for rep_id in selected:
            rep_row = conn.execute(
                text(
                    "SELECT report_revision_id, centre_id, batch_id, script_revision_id, score_revision, "
                    "feedback_revision_id, recipient_ref, version, is_current, is_amended, "
                    "supersedes_report_revision_id, report_hash, report_json "
                    "FROM report_revisions WHERE report_revision_id = :rrid"
                ),
                {"rrid": rep_id},
            ).mappings().first()

            if rep_row is None:
                blockers.append(ReleaseBlocker("", "", rep_id, "unknown_report_revision", f"Unknown report_revision_id '{rep_id}'"))
                continue
            if str(rep_row["centre_id"]) != scope.centre_id:
                blockers.append(ReleaseBlocker(str(rep_row["script_revision_id"]), "", rep_id, "cross_centre_denied", "Report belongs to another centre"))
                continue
            if str(rep_row["batch_id"]) != batch_id:
                blockers.append(ReleaseBlocker(str(rep_row["script_revision_id"]), "", rep_id, "wrong_batch", f"Report belongs to batch '{rep_row['batch_id']}', not '{batch_id}'"))
                continue

            srev_id = str(rep_row["script_revision_id"])
            selected_srev_ids.add(srev_id)

            sr_row = conn.execute(
                text(
                    "SELECT script_id, student_ref, is_current, state, binding_status, blocks_release "
                    "FROM script_revisions WHERE script_revision_id = :srid AND centre_id = :cid"
                ),
                {"srid": srev_id, "cid": scope.centre_id},
            ).mappings().first()
            if sr_row is None:
                blockers.append(ReleaseBlocker(srev_id, "", rep_id, "missing_script_revision", "Script revision missing"))
                continue
            sid = str(sr_row["script_id"])

            if not bool(rep_row["is_current"]) or bool(rep_row["is_amended"]):
                blockers.append(ReleaseBlocker(srev_id, sid, rep_id, "stale_report_revision", f"Report '{rep_id}' is superseded or amended"))
                continue
            if not bool(sr_row["is_current"]):
                blockers.append(ReleaseBlocker(srev_id, sid, rep_id, "superseded_script_revision", f"Script revision '{srev_id}' is superseded"))
                continue
            if str(sr_row["binding_status"]) != "valid" or bool(sr_row["blocks_release"]):
                blockers.append(ReleaseBlocker(srev_id, sid, rep_id, "binding_blocked", f"Script '{sid}' binding status '{sr_row['binding_status']}' blocks release"))
                continue
            if str(sr_row["student_ref"]) != str(rep_row["recipient_ref"]):
                blockers.append(ReleaseBlocker(srev_id, sid, rep_id, "recipient_binding_mismatch", "Report recipient_ref disagrees with current script student binding"))
                continue

            already_del = conn.execute(
                text(
                    "SELECT COUNT(*) FROM delivery_records "
                    "WHERE centre_id = :cid AND report_revision_id = :rrid"
                ),
                {"cid": scope.centre_id, "rrid": rep_id},
            ).scalar_one()
            if int(already_del) > 0 or str(sr_row["state"]) == ScriptRevisionState.RELEASED.value:
                blockers.append(ReleaseBlocker(srev_id, sid, rep_id, "already_released", f"Report '{rep_id}' was already released"))
                continue

            open_rev = conn.execute(
                text(
                    "SELECT COUNT(*) FROM review_items "
                    "WHERE centre_id = :cid AND script_revision_id = :srid AND status = 'open'"
                ),
                {"cid": scope.centre_id, "srid": srev_id},
            ).scalar_one()
            if int(open_rev) > 0:
                blockers.append(ReleaseBlocker(srev_id, sid, rep_id, "open_review_items", f"Script '{sid}' has {open_rev} open review item(s)"))
                continue

            score_rev = str(rep_row["score_revision"])
            frev_id = str(rep_row["feedback_revision_id"])

            ss_ok = conn.execute(
                text(
                    "SELECT COUNT(*) FROM score_snapshots ss "
                    "JOIN score_approvals sa ON sa.approval_id = ss.approval_id "
                    "WHERE ss.centre_id = :cid AND ss.script_revision_id = :srid AND ss.score_revision = :srev "
                    "AND ss.is_current = TRUE AND ss.valid = TRUE AND sa.valid = TRUE"
                ),
                {"cid": scope.centre_id, "srid": srev_id, "srev": score_rev},
            ).scalar_one()
            if int(ss_ok) == 0:
                blockers.append(ReleaseBlocker(srev_id, sid, rep_id, "invalid_or_stale_score_approval", f"Score revision '{score_rev}' is not currently tutor-approved"))
                continue

            fb_ok = conn.execute(
                text(
                    "SELECT COUNT(*) FROM feedback_revisions fr "
                    "JOIN feedback_approvals fa ON fa.feedback_revision_id = fr.feedback_revision_id "
                    "WHERE fr.centre_id = :cid AND fr.script_revision_id = :srid "
                    "AND fr.feedback_revision_id = :frid AND fr.score_revision = :srev "
                    "AND fr.valid = TRUE AND fa.valid = TRUE AND fa.score_revision = :srev"
                ),
                {"cid": scope.centre_id, "srid": srev_id, "frid": frev_id, "srev": score_rev},
            ).scalar_one()
            if int(fb_ok) == 0:
                blockers.append(ReleaseBlocker(srev_id, sid, rep_id, "invalid_or_stale_feedback_approval", f"Feedback revision '{frev_id}' lacks valid paired tutor approval for '{score_rev}'"))
                continue

            ready_reports.append(_draft_from_report_row(rep_row))

        # Inspect unselected current scripts in batch so pending reasons (e.g., awaiting_rescan) are visible
        all_scripts = conn.execute(
            text(
                "SELECT script_revision_id, script_id, state, binding_status, blocks_release "
                "FROM script_revisions "
                "WHERE centre_id = :cid AND batch_id = :bid AND is_current = TRUE "
                "ORDER BY script_id"
            ),
            {"cid": scope.centre_id, "bid": batch_id},
        ).mappings().all()

        pending_unselected: list[dict[str, Any]] = []
        for sr in all_scripts:
            srev_id = str(sr["script_revision_id"])
            if srev_id in selected_srev_ids:
                continue
            sid = str(sr["script_id"])
            st = str(sr["state"])
            bst = str(sr["binding_status"])
            blk = bool(sr["blocks_release"])

            if st == ScriptRevisionState.RELEASED.value:
                reason = "already_released"
            elif bst == "held_identity_conflict":
                reason = "identity_conflict"
            else:
                rescan_cnt = conn.execute(
                    text(
                        "SELECT COUNT(*) FROM review_decisions "
                        "WHERE centre_id = :cid AND script_revision_id = :srid AND decision_type = 'request_rescan'"
                    ),
                    {"cid": scope.centre_id, "srid": srev_id},
                ).scalar_one()
                if int(rescan_cnt) > 0:
                    reason = "awaiting_rescan"
                elif blk or bst == "blocked":
                    reason = "missing_page_or_blocked"
                else:
                    open_cnt = conn.execute(
                        text(
                            "SELECT COUNT(*) FROM review_items "
                            "WHERE centre_id = :cid AND script_revision_id = :srid AND status = 'open'"
                        ),
                        {"cid": scope.centre_id, "srid": srev_id},
                    ).scalar_one()
                    if int(open_cnt) > 0:
                        reason = "awaiting_tutor_review"
                    elif st != ScriptRevisionState.APPROVED.value:
                        reason = "awaiting_score_approval"
                    else:
                        fa_cnt = conn.execute(
                            text(
                                "SELECT COUNT(*) FROM feedback_approvals "
                                "WHERE centre_id = :cid AND script_revision_id = :srid AND valid = TRUE"
                            ),
                            {"cid": scope.centre_id, "srid": srev_id},
                        ).scalar_one()
                        reason = "ready_not_selected" if int(fa_cnt) > 0 else "awaiting_feedback_approval"

            pending_unselected.append(
                {
                    "script_revision_id": srev_id,
                    "script_id": sid,
                    "state": st,
                    "binding_status": bst,
                    "blocks_release": blk,
                    "pending_reason": reason,
                }
            )

    return ReleasePlan(
        batch_id=batch_id,
        centre_id=scope.centre_id,
        valid=(len(blockers) == 0 and len(ready_reports) == len(selected)),
        selected_report_ids=tuple(selected),
        ready_reports=tuple(ready_reports),
        blockers=tuple(blockers),
        pending_unselected=tuple(pending_unselected),
        late_delivery=late_delivery,
        next_test_at=next_dt.isoformat() if next_dt is not None else None,
        checked_at=checked_dt.isoformat(),
    )


# 3. commit_release
def commit_release(
    scope: Scope,
    plan: ReleasePlan,
    request_key: str,
    *,
    db: DatabaseService,
    storage: PrivateBlobStorage | None = None,
    destination: str = "sandbox",
) -> ReleaseReceipt:
    """Recheck approvals in transaction, commit immutable snapshots & unique deliveries, and enforce request_key idempotency."""
    _require_release_role(scope, "commit release")
    cleaned_key = request_key.strip()
    if not cleaned_key:
        raise InvalidInputError("request_key is required for release commit")
    dest = destination.strip().lower()
    if dest not in ALLOWED_DESTINATIONS:
        raise InvalidInputError(f"Unauthorized release destination '{destination}'")
    if plan.centre_id != scope.centre_id:
        raise Denied("ReleasePlan belongs to another centre")

    selection_hash = _canonical_hash(sorted(plan.selected_report_ids))
    release_id = f"rel_{uuid.uuid4().hex[:16]}"
    deliveries_out: list[DeliveryRecord] = []

    with db.engine.begin() as conn:
        existing_rel = conn.execute(
            text(
                "SELECT release_id, batch_id, selection_hash, destination, late_delivery, released_by, receipt_json "
                "FROM release_receipts WHERE centre_id = :cid AND request_key = :rk FOR UPDATE"
            ),
            {"cid": scope.centre_id, "rk": cleaned_key},
        ).mappings().first()

        if existing_rel is not None:
            if str(existing_rel["selection_hash"]) != selection_hash:
                raise ConflictError(
                    f"Release request_key '{cleaned_key}' reused with a different report selection"
                )
            existing_deliv_rows = conn.execute(
                text(
                    "SELECT delivery_id, release_id, centre_id, batch_id, script_revision_id, "
                    "report_revision_id, recipient_ref, destination, status, attempt_count, blob_key, external_ref, error_detail "
                    "FROM delivery_records WHERE release_id = :rel_id ORDER BY report_revision_id"
                ),
                {"rel_id": existing_rel["release_id"]},
            ).mappings().all()
            existing_deliveries = tuple(
                DeliveryRecord(
                    delivery_id=str(d["delivery_id"]),
                    release_id=str(d["release_id"]),
                    centre_id=str(d["centre_id"]),
                    batch_id=str(d["batch_id"]),
                    script_revision_id=str(d["script_revision_id"]),
                    report_revision_id=str(d["report_revision_id"]),
                    recipient_ref=str(d["recipient_ref"]),
                    destination=str(d["destination"]),
                    status=str(d["status"]),
                    attempt_count=int(d["attempt_count"]),
                    blob_key=d["blob_key"],
                    external_ref=d["external_ref"],
                    error_detail=d["error_detail"],
                )
                for d in existing_deliv_rows
            )
            rj = dict(existing_rel["receipt_json"])
            return ReleaseReceipt(
                release_id=str(existing_rel["release_id"]),
                centre_id=scope.centre_id,
                batch_id=str(existing_rel["batch_id"]),
                request_key=cleaned_key,
                selection_hash=selection_hash,
                destination=str(existing_rel["destination"]),
                batch_state=str(rj.get("batch_state", "partially_released")),
                late_delivery=bool(existing_rel["late_delivery"]),
                released_by=str(existing_rel["released_by"]),
                deliveries=existing_deliveries,
                idempotent_replay=True,
            )

        if not plan.valid or plan.blockers:
            raise ConflictError(
                f"Cannot commit blocked release selection: {plan.blockers[0].code if plan.blockers else 'invalid plan'}"
            )
        if not plan.ready_reports:
            raise InvalidInputError("ReleasePlan has no ready reports to commit")

        # Recheck current revisions, approvals, and absence of prior deliveries inside the transaction
        verified_reports: list[ReportDraft] = []
        for rep in plan.ready_reports:
            rep_row = conn.execute(
                text(
                    "SELECT report_revision_id, script_revision_id, score_revision, feedback_revision_id, "
                    "recipient_ref, is_current, is_amended "
                    "FROM report_revisions WHERE report_revision_id = :rrid AND centre_id = :cid FOR UPDATE"
                ),
                {"rrid": rep.report_revision_id, "cid": scope.centre_id},
            ).mappings().first()
            if rep_row is None or not bool(rep_row["is_current"]) or bool(rep_row["is_amended"]):
                raise ConflictError(f"Report '{rep.report_revision_id}' became stale or amended prior to commit")

            sr_row = conn.execute(
                text(
                    "SELECT is_current, state, binding_status, blocks_release "
                    "FROM script_revisions WHERE script_revision_id = :srid AND centre_id = :cid FOR UPDATE"
                ),
                {"srid": rep.script_revision_id, "cid": scope.centre_id},
            ).mappings().first()
            if (
                sr_row is None
                or not bool(sr_row["is_current"])
                or str(sr_row["binding_status"]) != "valid"
                or bool(sr_row["blocks_release"])
                or str(sr_row["state"]) != ScriptRevisionState.APPROVED.value
            ):
                raise ConflictError(
                    f"Script revision '{rep.script_revision_id}' is no longer in releasable approved state"
                )

            prior_del = conn.execute(
                text(
                    "SELECT COUNT(*) FROM delivery_records "
                    "WHERE centre_id = :cid AND report_revision_id = :rrid"
                ),
                {"cid": scope.centre_id, "rrid": rep.report_revision_id},
            ).scalar_one()
            if int(prior_del) > 0:
                raise ConflictError(
                    f"Report '{rep.report_revision_id}' was already released under another request key"
                )

            open_rev = conn.execute(
                text(
                    "SELECT COUNT(*) FROM review_items "
                    "WHERE centre_id = :cid AND script_revision_id = :srid AND status = 'open'"
                ),
                {"cid": scope.centre_id, "srid": rep.script_revision_id},
            ).scalar_one()
            if int(open_rev) > 0:
                raise ConflictError(f"Open review item appeared on '{rep.script_revision_id}'")

            pair_ok = conn.execute(
                text(
                    "SELECT COUNT(*) FROM score_snapshots ss "
                    "JOIN score_approvals sa ON sa.approval_id = ss.approval_id "
                    "JOIN feedback_approvals fa ON fa.script_revision_id = ss.script_revision_id "
                    "AND fa.score_revision = ss.score_revision "
                    "JOIN feedback_revisions fr ON fr.feedback_revision_id = fa.feedback_revision_id "
                    "WHERE ss.centre_id = :cid AND ss.script_revision_id = :srid "
                    "AND ss.score_revision = :srev AND fr.feedback_revision_id = :frid "
                    "AND ss.is_current = TRUE AND ss.valid = TRUE AND sa.valid = TRUE "
                    "AND fa.valid = TRUE AND fr.valid = TRUE"
                ),
                {
                    "cid": scope.centre_id,
                    "srid": rep.script_revision_id,
                    "srev": rep.score_revision,
                    "frid": rep.feedback_revision_id,
                },
            ).scalar_one()
            if int(pair_ok) == 0:
                raise ConflictError(
                    f"Score/feedback approval pair for '{rep.report_revision_id}' was invalidated prior to release"
                )
            verified_reports.append(rep)

        conn.execute(
            text(
                "INSERT INTO release_receipts "
                "(release_id, centre_id, batch_id, request_key, selection_hash, selected_report_ids_json, "
                "destination, late_delivery, released_by, receipt_json) "
                "VALUES (:rel_id, :cid, :bid, :rk, :sh, CAST(:sel AS jsonb), :dest, :late, :actor, CAST(:rj AS jsonb))"
            ),
            {
                "rel_id": release_id,
                "cid": scope.centre_id,
                "bid": plan.batch_id,
                "rk": cleaned_key,
                "sh": selection_hash,
                "sel": json.dumps(list(plan.selected_report_ids)),
                "dest": dest,
                "late": plan.late_delivery,
                "actor": scope.actor_id,
                "rj": json.dumps({"batch_state": "partially_released"}),
            },
        )

        for rep in verified_reports:
            delivery_id = f"del_{uuid.uuid4().hex[:16]}"
            blob_key = f"releases/{plan.batch_id}/{release_id}/{rep.report_revision_id}.json"
            snapshot_payload = rep.to_dict()
            if storage is not None:
                storage.write_bytes(
                    scope,
                    blob_key,
                    (json.dumps(snapshot_payload, indent=2) + "\n").encode("utf-8"),
                )

            conn.execute(
                text(
                    "INSERT INTO delivery_records "
                    "(delivery_id, release_id, centre_id, batch_id, script_revision_id, report_revision_id, "
                    "recipient_ref, destination, status, attempt_count, blob_key, snapshot_json) "
                    "VALUES (:did, :rel_id, :cid, :bid, :srid, :rrid, :rref, :dest, 'pending', 0, :bkey, CAST(:sj AS jsonb))"
                ),
                {
                    "did": delivery_id,
                    "rel_id": release_id,
                    "cid": scope.centre_id,
                    "bid": plan.batch_id,
                    "srid": rep.script_revision_id,
                    "rrid": rep.report_revision_id,
                    "rref": rep.recipient_ref,
                    "dest": dest,
                    "bkey": blob_key,
                    "sj": json.dumps(snapshot_payload),
                },
            )
            conn.execute(
                text(
                    "UPDATE script_revisions SET state = :st WHERE centre_id = :cid AND script_revision_id = :srid"
                ),
                {"st": ScriptRevisionState.RELEASED.value, "cid": scope.centre_id, "srid": rep.script_revision_id},
            )
            deliveries_out.append(
                DeliveryRecord(
                    delivery_id=delivery_id,
                    release_id=release_id,
                    centre_id=scope.centre_id,
                    batch_id=plan.batch_id,
                    script_revision_id=rep.script_revision_id,
                    report_revision_id=rep.report_revision_id,
                    recipient_ref=rep.recipient_ref,
                    destination=dest,
                    status="pending",
                    attempt_count=0,
                    blob_key=blob_key,
                )
            )

        remaining_unreleased = conn.execute(
            text(
                "SELECT COUNT(*) FROM script_revisions "
                "WHERE centre_id = :cid AND batch_id = :bid AND is_current = TRUE AND state != 'released'"
            ),
            {"cid": scope.centre_id, "bid": plan.batch_id},
        ).scalar_one()
        batch_state = "released" if int(remaining_unreleased) == 0 else "partially_released"

        conn.execute(
            text("UPDATE batches SET state = :bst, updated_at = NOW() WHERE centre_id = :cid AND batch_id = :bid"),
            {"bst": batch_state, "cid": scope.centre_id, "bid": plan.batch_id},
        )
        conn.execute(
            text(
                "UPDATE release_receipts SET receipt_json = CAST(:rj AS jsonb) "
                "WHERE release_id = :rel_id AND centre_id = :cid"
            ),
            {
                "rj": json.dumps(
                    {
                        "batch_state": batch_state,
                        "released_count": len(deliveries_out),
                        "pending_unselected": list(plan.pending_unselected),
                    }
                ),
                "rel_id": release_id,
                "cid": scope.centre_id,
            },
        )
        conn.execute(
            text(
                "INSERT INTO audit_entries "
                "(audit_id, centre_id, actor_id, entity_type, entity_id, action, details_json) "
                "VALUES (:aid, :cid, :actor, 'release_receipt', :eid, 'commit_release', CAST(:det AS jsonb))"
            ),
            {
                "aid": f"aud_{uuid.uuid4().hex[:16]}",
                "cid": scope.centre_id,
                "actor": scope.actor_id,
                "eid": release_id,
                "det": json.dumps(
                    {
                        "batch_id": plan.batch_id,
                        "request_key": cleaned_key,
                        "destination": dest,
                        "batch_state": batch_state,
                        "report_ids": list(plan.selected_report_ids),
                    }
                ),
            },
        )

    return ReleaseReceipt(
        release_id=release_id,
        centre_id=scope.centre_id,
        batch_id=plan.batch_id,
        request_key=cleaned_key,
        selection_hash=selection_hash,
        destination=dest,
        batch_state=batch_state,
        late_delivery=plan.late_delivery,
        released_by=scope.actor_id,
        deliveries=tuple(deliveries_out),
        idempotent_replay=False,
    )


# 4. deliver_report
def deliver_report(
    delivery_record: DeliveryRecord | Mapping[str, Any],
    destination: str,
    *,
    scope: Scope,
    db: DatabaseService,
    storage: PrivateBlobStorage | None = None,
    transport: Callable[[DeliveryRecord, str], Mapping[str, Any]] | None = None,
    reconciler: Callable[[DeliveryRecord, str], Mapping[str, Any]] | None = None,
) -> DeliveryResult:
    """Deliver through authorized scoped destination, recording status and reconciling uncertain sends before retrying."""
    _require_release_role(scope, "deliver reports")
    dest = destination.strip().lower()
    if dest not in ALLOWED_DESTINATIONS:
        raise InvalidInputError(f"Unauthorized delivery destination '{destination}'")

    did = (
        delivery_record.delivery_id
        if isinstance(delivery_record, DeliveryRecord)
        else str(delivery_record["delivery_id"])
    )

    with db.engine.begin() as conn:
        row = conn.execute(
            text(
                "SELECT delivery_id, release_id, centre_id, batch_id, script_revision_id, report_revision_id, "
                "recipient_ref, destination, status, attempt_count, blob_key, external_ref, error_detail, snapshot_json "
                "FROM delivery_records WHERE delivery_id = :did FOR UPDATE"
            ),
            {"did": did},
        ).mappings().first()
        if row is None:
            raise InvalidInputError(f"Unknown delivery_id '{did}'")
        if str(row["centre_id"]) != scope.centre_id:
            raise Denied("Cannot deliver report belonging to another centre")

        rec = DeliveryRecord(
            delivery_id=str(row["delivery_id"]),
            release_id=str(row["release_id"]),
            centre_id=str(row["centre_id"]),
            batch_id=str(row["batch_id"]),
            script_revision_id=str(row["script_revision_id"]),
            report_revision_id=str(row["report_revision_id"]),
            recipient_ref=str(row["recipient_ref"]),
            destination=str(row["destination"]),
            status=str(row["status"]),
            attempt_count=int(row["attempt_count"]),
            blob_key=row["blob_key"],
            external_ref=row["external_ref"],
            error_detail=row["error_detail"],
        )

        if rec.status == "confirmed":
            return DeliveryResult(
                delivery_id=rec.delivery_id,
                report_revision_id=rec.report_revision_id,
                destination=dest,
                status="confirmed",
                reconciled=False,
                blob_key=rec.blob_key,
                external_ref=rec.external_ref,
                detail="Already confirmed; skipped duplicate delivery",
            )

        reconciled = False
        if rec.status == "uncertain":
            if reconciler is not None:
                rec_res = reconciler(rec, dest)
                rec_status = str(rec_res.get("status", "uncertain")).lower()
                if rec_status == "confirmed":
                    ext_ref = str(rec_res.get("external_ref") or rec.external_ref or f"reconciled:{rec.delivery_id}")
                    conn.execute(
                        text(
                            "UPDATE delivery_records SET status = 'confirmed', external_ref = :eref, "
                            "error_detail = NULL, updated_at = NOW() WHERE delivery_id = :did"
                        ),
                        {"eref": ext_ref, "did": rec.delivery_id},
                    )
                    conn.execute(
                        text(
                            "INSERT INTO audit_entries (audit_id, centre_id, actor_id, entity_type, entity_id, action, details_json) "
                            "VALUES (:aid, :cid, :actor, 'delivery_record', :eid, 'reconcile_delivery_confirmed', CAST(:det AS jsonb))"
                        ),
                        {"aid": f"aud_{uuid.uuid4().hex[:16]}", "cid": scope.centre_id, "actor": scope.actor_id, "eid": rec.delivery_id, "det": json.dumps({"external_ref": ext_ref})},
                    )
                    return DeliveryResult(
                        delivery_id=rec.delivery_id,
                        report_revision_id=rec.report_revision_id,
                        destination=dest,
                        status="confirmed",
                        reconciled=True,
                        blob_key=rec.blob_key,
                        external_ref=ext_ref,
                        detail="Confirmed via uncertain delivery reconciliation without re-sending",
                    )
                elif rec_status != "failed":
                    return DeliveryResult(
                        delivery_id=rec.delivery_id,
                        report_revision_id=rec.report_revision_id,
                        destination=dest,
                        status="uncertain",
                        reconciled=False,
                        blob_key=rec.blob_key,
                        external_ref=rec.external_ref,
                        detail="Delivery remains uncertain after reconciliation; retry blocked",
                    )
                reconciled = True
            else:
                return DeliveryResult(
                    delivery_id=rec.delivery_id,
                    report_revision_id=rec.report_revision_id,
                    destination=dest,
                    status="uncertain",
                    reconciled=False,
                    blob_key=rec.blob_key,
                    external_ref=rec.external_ref,
                    detail="Uncertain delivery must be reconciled before retrying",
                )

        # Dispatch (sandbox writes scoped delivery artifact; custom transport handles external stub)
        new_status = "confirmed"
        ext_ref: str | None = None
        err_detail: str | None = None
        deliv_blob = f"releases/{rec.batch_id}/{rec.release_id}/delivered/{rec.report_revision_id}.json"

        if dest == "sandbox":
            if storage is not None:
                snap_payload = dict(row["snapshot_json"])
                storage.write_bytes(
                    scope,
                    deliv_blob,
                    (
                        json.dumps(
                            {
                                "delivery_id": rec.delivery_id,
                                "release_id": rec.release_id,
                                "report_revision_id": rec.report_revision_id,
                                "recipient_ref": rec.recipient_ref,
                                "destination": "sandbox",
                                "delivered_at": datetime.now(timezone.utc).isoformat(),
                                "snapshot": snap_payload,
                            },
                            indent=2,
                        )
                        + "\n"
                    ).encode("utf-8"),
                )
                pdf_blob = f"releases/{rec.batch_id}/{rec.release_id}/delivered/{rec.report_revision_id}.pdf"
                storage.write_bytes(scope, pdf_blob, render_student_report_pdf(snap_payload))
            ext_ref = f"sandbox:{rec.report_revision_id}"
        elif transport is not None:
            try:
                tres = transport(rec, dest)
                new_status = str(tres.get("status", "pending")).lower()
                if new_status not in {"pending", "confirmed", "uncertain", "failed"}:
                    new_status = "uncertain"
                ext_ref = tres.get("external_ref")
                err_detail = tres.get("error_detail")
            except (TimeoutError, ConnectionError) as exc:
                new_status = "uncertain"
                err_detail = str(exc) or type(exc).__name__
            except Exception as exc:
                new_status = "failed"
                err_detail = str(exc) or type(exc).__name__
        else:
            ext_ref = f"{dest}:{rec.report_revision_id}"

        conn.execute(
            text(
                "UPDATE delivery_records "
                "SET status = :st, destination = :dest, attempt_count = attempt_count + 1, "
                "blob_key = COALESCE(:bkey, blob_key), external_ref = COALESCE(:eref, external_ref), "
                "error_detail = :edet, updated_at = NOW() "
                "WHERE delivery_id = :did"
            ),
            {
                "st": new_status,
                "dest": dest,
                "bkey": deliv_blob if dest == "sandbox" else None,
                "eref": ext_ref,
                "edet": err_detail,
                "did": rec.delivery_id,
            },
        )
        conn.execute(
            text(
                "INSERT INTO audit_entries (audit_id, centre_id, actor_id, entity_type, entity_id, action, details_json) "
                "VALUES (:aid, :cid, :actor, 'delivery_record', :eid, 'deliver_report', CAST(:det AS jsonb))"
            ),
            {
                "aid": f"aud_{uuid.uuid4().hex[:16]}",
                "cid": scope.centre_id,
                "actor": scope.actor_id,
                "eid": rec.delivery_id,
                "det": json.dumps({"destination": dest, "status": new_status, "external_ref": ext_ref, "reconciled": reconciled}),
            },
        )

    return DeliveryResult(
        delivery_id=rec.delivery_id,
        report_revision_id=rec.report_revision_id,
        destination=dest,
        status=new_status,
        reconciled=reconciled,
        blob_key=deliv_blob if dest == "sandbox" else rec.blob_key,
        external_ref=ext_ref,
        detail=err_detail,
    )


# 5. amend_release
def amend_release(
    scope: Scope,
    prior_release: str | Mapping[str, Any],
    correction: Mapping[str, Any],
    *,
    db: DatabaseService,
    rubric: RubricDraft | None = None,
) -> DraftRevision:
    """Amend a released report, keeping old and replacement versions distinct and requiring fresh review & approval."""
    _require_release_role(scope, "amend released report")
    reason = str(correction.get("reason") or "").strip()
    if not reason:
        raise InvalidInputError("Correction reason is required to amend a release")

    if isinstance(prior_release, str):
        rep_id = prior_release.strip()
        rel_id = None
    else:
        rep_id = str(prior_release.get("report_revision_id") or "").strip()
        rel_id = str(prior_release.get("release_id") or "").strip() or None
    if not rep_id:
        raise InvalidInputError("prior_report_revision_id is required to amend release")

    amendment_id = f"amd_{uuid.uuid4().hex[:16]}"
    now = datetime.now(timezone.utc)

    with db.engine.begin() as conn:
        rep_row = conn.execute(
            text(
                "SELECT report_revision_id, centre_id, batch_id, script_revision_id, score_revision, "
                "feedback_revision_id, is_amended "
                "FROM report_revisions WHERE report_revision_id = :rrid FOR UPDATE"
            ),
            {"rrid": rep_id},
        ).mappings().first()
        if rep_row is None:
            raise InvalidInputError(f"Unknown report_revision_id '{rep_id}'")
        if str(rep_row["centre_id"]) != scope.centre_id:
            raise Denied("Cannot amend report belonging to another centre")

        batch_id = str(rep_row["batch_id"])
        srev_id = str(rep_row["script_revision_id"])

        if rel_id is None:
            del_rel = conn.execute(
                text(
                    "SELECT release_id FROM delivery_records "
                    "WHERE centre_id = :cid AND report_revision_id = :rrid LIMIT 1"
                ),
                {"cid": scope.centre_id, "rrid": rep_id},
            ).first()
            rel_id = str(del_rel[0]) if del_rel is not None else None

        # Mark old report_revision amended & non-current while preserving its immutable payload and delivery history
        conn.execute(
            text(
                "UPDATE report_revisions SET is_amended = TRUE, is_current = FALSE "
                "WHERE centre_id = :cid AND report_revision_id = :rrid"
            ),
            {"cid": scope.centre_id, "rrid": rep_id},
        )

        # Invalidate score_approvals, score_snapshots, feedback_revisions, and feedback_approvals
        from scoreclick.pipeline.review_feedback import _invalidate_script_approvals_conn, _recompute_script_totals_conn

        invalidated = _invalidate_script_approvals_conn(
            conn, centre_id=scope.centre_id, script_revision_id=srev_id, now=now
        )

        # Optional direct criterion correction (else open an amendment review item requiring explicit tutor decision)
        crit_id = str(correction.get("criterion_id") or "").strip()
        aw_hm = correction.get("awarded_half_marks")
        sd_row = conn.execute(
            text(
                "SELECT rubric_revision_id FROM score_drafts "
                "WHERE centre_id = :cid AND script_revision_id = :srid ORDER BY created_at DESC LIMIT 1"
            ),
            {"cid": scope.centre_id, "srid": srev_id},
        ).first()
        rrid = str(sd_row[0]) if sd_row is not None else ""

        if crit_id and aw_hm is not None:
            new_aw = int(aw_hm)
            if new_aw < 0:
                raise InvalidInputError("awarded_half_marks cannot be negative")
            if rubric is None and rrid:
                rrow = conn.execute(
                    text("SELECT rubric_json FROM rubric_revisions WHERE rubric_revision_id = :rrid AND centre_id = :cid"),
                    {"rrid": rrid, "cid": scope.centre_id},
                ).first()
                if rrow is not None:
                    rubric = RubricDraft.from_dict(rrow[0])
            if rubric is not None:
                c_obj = next((c for q in rubric.questions for c in q.criteria if c.criterion_id == crit_id), None)
                if c_obj is None:
                    raise InvalidInputError(f"Unknown criterion_id '{crit_id}'")
                if new_aw > c_obj.awarded_half_marks:
                    raise InvalidInputError(f"awarded_half_marks {new_aw} exceeds max {c_obj.awarded_half_marks}")
            conn.execute(
                text(
                    "UPDATE criterion_drafts SET status = 'scored', awarded_half_marks = :aw, "
                    "method = 'tutor_review', rationale = :rat WHERE centre_id = :cid AND script_revision_id = :srid AND criterion_id = :crid"
                ),
                {"aw": new_aw, "rat": f"Release amendment correction: {reason}", "cid": scope.centre_id, "srid": srev_id, "crid": crit_id},
            )
            if rrid:
                _recompute_script_totals_conn(
                    conn, centre_id=scope.centre_id, script_revision_id=srev_id, rubric_revision_id=rrid, rubric=rubric
                )

        # Open explicit review item so amendment requires fresh review and approval
        qid = str(correction.get("question_id") or "")
        rev_item_id = f"rev_amd_{uuid.uuid4().hex[:12]}"
        conn.execute(
            text(
                "INSERT INTO review_items "
                "(review_item_id, centre_id, batch_id, script_revision_id, rubric_revision_id, "
                "question_id, criterion_id, question_type, signal_type, severity, blocks_release, "
                "priority_score, status, version, reason) "
                "VALUES (:rid, :cid, :bid, :srid, :rrid, :qid, :crid, 'theory', 'release_amendment', "
                "'blocker', TRUE, 1200.0, 'open', 1, :rsn) "
                "ON CONFLICT (centre_id, script_revision_id, question_id, criterion_id, signal_type) "
                "DO UPDATE SET status = 'open', blocks_release = TRUE, version = review_items.version + 1, "
                "reason = EXCLUDED.reason, updated_at = NOW()"
            ),
            {
                "rid": rev_item_id,
                "cid": scope.centre_id,
                "bid": batch_id,
                "srid": srev_id,
                "rrid": rrid,
                "qid": qid,
                "crid": crit_id,
                "rsn": f"Release amendment requires fresh review/approval: {reason}",
            },
        )

        conn.execute(
            text(
                "UPDATE script_revisions SET state = :st, invalidated_at = :now "
                "WHERE centre_id = :cid AND script_revision_id = :srid"
            ),
            {"st": ScriptRevisionState.NEEDS_REVIEW.value, "now": now, "cid": scope.centre_id, "srid": srev_id},
        )
        conn.execute(
            text("UPDATE batches SET state = 'needs_review', updated_at = :now WHERE centre_id = :cid AND batch_id = :bid"),
            {"now": now, "cid": scope.centre_id, "bid": batch_id},
        )
        conn.execute(
            text(
                "INSERT INTO release_amendments "
                "(amendment_id, centre_id, batch_id, prior_release_id, prior_report_revision_id, "
                "script_revision_id, reason, correction_json, amended_by) "
                "VALUES (:aid, :cid, :bid, :prel, :prep, :srid, :rsn, CAST(:cj AS jsonb), :actor)"
            ),
            {
                "aid": amendment_id,
                "cid": scope.centre_id,
                "bid": batch_id,
                "prel": rel_id,
                "prep": rep_id,
                "srid": srev_id,
                "rsn": reason,
                "cj": json.dumps(dict(correction)),
                "actor": scope.actor_id,
            },
        )
        conn.execute(
            text(
                "INSERT INTO audit_entries "
                "(audit_id, centre_id, actor_id, entity_type, entity_id, action, details_json) "
                "VALUES (:aid, :cid, :actor, 'release_amendment', :eid, 'amend_release', CAST(:det AS jsonb))"
            ),
            {
                "aid": f"aud_{uuid.uuid4().hex[:16]}",
                "cid": scope.centre_id,
                "actor": scope.actor_id,
                "eid": amendment_id,
                "det": json.dumps(
                    {
                        "prior_report_revision_id": rep_id,
                        "prior_release_id": rel_id,
                        "script_revision_id": srev_id,
                        "invalidated_approvals": invalidated,
                        "reason": reason,
                    }
                ),
            },
        )

    return DraftRevision(
        amendment_id=amendment_id,
        prior_report_revision_id=rep_id,
        script_revision_id=srev_id,
        new_state=ScriptRevisionState.NEEDS_REVIEW.value,
        invalidated_approvals=invalidated,
        reason=reason,
        amended_by=scope.actor_id,
    )


def get_released_report(
    scope: Scope,
    release_id: str,
    report_id: str,
    *,
    db: DatabaseService,
) -> dict[str, Any]:
    """Scoped report retrieval allowed only for authorized owner/tutor or the intended recipient."""
    with db.engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT d.delivery_id, d.release_id, d.centre_id, d.report_revision_id, d.recipient_ref, "
                "d.status, d.destination, d.snapshot_json "
                "FROM delivery_records d "
                "WHERE d.release_id = :rel_id AND d.report_revision_id = :rep_id AND d.centre_id = :cid"
            ),
            {"rel_id": release_id, "rep_id": report_id, "cid": scope.centre_id},
        ).mappings().first()
    if row is None:
        raise InvalidInputError(f"Released report '{report_id}' not found in release '{release_id}'")

    is_authorized_staff = scope.granted_role in APPROVAL_AND_RELEASE_ROLES
    is_intended_recipient = scope.granted_role == Role.STUDENT and scope.actor_id == str(row["recipient_ref"])
    if not (is_authorized_staff or is_intended_recipient):
        raise Denied("Access denied: report retrieval is restricted to authorized tutor/owner or intended recipient")

    return {
        "release_id": str(row["release_id"]),
        "report_revision_id": str(row["report_revision_id"]),
        "delivery_id": str(row["delivery_id"]),
        "status": str(row["status"]),
        "destination": str(row["destination"]),
        "report": dict(row["snapshot_json"]),
    }


def _fmt_marks(half_marks: int) -> str:
    marks = half_marks / 2.0
    if float(marks).is_integer():
        return str(int(marks))
    return f"{marks:.1f}"


def render_student_report_pdf(
    report: ReportDraft | Mapping[str, Any],
    out_path: Path | None = None,
) -> bytes:
    """Render a student-facing assessment report payload (never display names/recipient refs) as a formatted PDF."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    payload: dict[str, Any] = report.to_report_payload() if isinstance(report, ReportDraft) else dict(report)
    if "report" in payload and isinstance(payload["report"], Mapping):
        payload = dict(payload["report"])

    total_hm = int(payload.get("total_half_marks", 0))
    max_hm = int(payload.get("max_half_marks", 0))
    pct = (100.0 * total_hm / max_hm) if max_hm > 0 else 0.0

    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title=f"ScoreClick Student Report {payload.get('report_revision_id', '')}",
        author="ScoreClick",
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "ScoreClickTitle",
        parent=styles["Heading1"],
        fontSize=16,
        leading=20,
        textColor=colors.HexColor("#0F172A"),
        spaceAfter=4,
    )
    subtitle_style = ParagraphStyle(
        "ScoreClickSubtitle",
        parent=styles["Normal"],
        fontSize=9,
        leading=12,
        textColor=colors.HexColor("#475569"),
        spaceAfter=10,
    )
    h2_style = ParagraphStyle(
        "ScoreClickH2",
        parent=styles["Heading2"],
        fontSize=12,
        leading=15,
        textColor=colors.HexColor("#1E293B"),
        spaceBefore=10,
        spaceAfter=6,
    )
    body_style = ParagraphStyle(
        "ScoreClickBody",
        parent=styles["Normal"],
        fontSize=9.5,
        leading=13,
        textColor=colors.HexColor("#1E293B"),
    )
    small_style = ParagraphStyle(
        "ScoreClickSmall",
        parent=styles["Normal"],
        fontSize=8.5,
        leading=11.5,
        textColor=colors.HexColor("#334155"),
    )

    story: list[Any] = []
    story.append(Paragraph("ScoreClick Student Assessment Report", title_style))
    meta_parts = [
        f"Report Revision: <b>{_xml_escape(str(payload.get('report_revision_id', '-')))}</b>",
        f"Version: <b>v{_xml_escape(str(payload.get('version', 1)))}</b>",
        f"Score Revision: {_xml_escape(str(payload.get('score_revision', '-')))}",
        f"Feedback Revision: {_xml_escape(str(payload.get('feedback_revision_id', '-')))}",
    ]
    if payload.get("is_amended"):
        meta_parts.append(
            f"Amended (supersedes {_xml_escape(str(payload.get('supersedes_report_revision_id') or '-'))})"
        )
    story.append(Paragraph(" &nbsp;|&nbsp; ".join(meta_parts), subtitle_style))

    # Score summary banner
    summary_data = [
        [
            Paragraph("<b>Total Score</b>", small_style),
            Paragraph("<b>Percentage</b>", small_style),
            Paragraph("<b>Half-Marks</b>", small_style),
            Paragraph("<b>Script ID</b>", small_style),
        ],
        [
            Paragraph(f"<b>{_fmt_marks(total_hm)} / {_fmt_marks(max_hm)}</b>", body_style),
            Paragraph(f"<b>{pct:.1f}%</b>", body_style),
            Paragraph(f"{total_hm} / {max_hm}", body_style),
            Paragraph(_xml_escape(str(payload.get("script_id", "-"))), body_style),
        ],
    ]
    summary_table = Table(summary_data, colWidths=[42 * mm, 35 * mm, 38 * mm, 63 * mm])
    summary_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E2E8F0")),
                ("BACKGROUND", (0, 1), (-1, 1), colors.HexColor("#F8FAFC")),
                ("BOX", (0, 0), (-1, -1), 0.75, colors.HexColor("#CBD5E1")),
                ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(summary_table)
    story.append(Spacer(1, 8))

    summary_note = str(payload.get("summary_note") or "").strip()
    if summary_note:
        story.append(Paragraph("Tutor Summary", h2_style))
        story.append(Paragraph(_xml_escape(summary_note), body_style))

    # Per-question mark breakdown
    qmarks = list(payload.get("question_marks") or [])
    if qmarks:
        story.append(Paragraph("Question-by-Question Marks", h2_style))
        q_rows: list[list[Any]] = [
            [
                Paragraph(f'<font color="#FFFFFF"><b>{h}</b></font>', small_style)
                for h in ("Question", "Awarded", "Max", "Half-Marks", "Outcome")
            ]
        ]
        for qm in qmarks:
            qid = str(qm.get("question_id", ""))
            aw = int(qm.get("awarded_half_marks", 0))
            mx = int(qm.get("max_half_marks", 0))
            if mx > 0 and aw == mx:
                outcome = "Full marks"
            elif aw > 0:
                outcome = "Partial credit"
            else:
                outcome = "Zero / No credit"
            q_rows.append(
                [
                    Paragraph(_xml_escape(qid), small_style),
                    Paragraph(_fmt_marks(aw), small_style),
                    Paragraph(_fmt_marks(mx), small_style),
                    Paragraph(f"{aw} / {mx}", small_style),
                    Paragraph(outcome, small_style),
                ]
            )
        q_table = Table(q_rows, colWidths=[32 * mm, 28 * mm, 24 * mm, 32 * mm, 62 * mm], repeatRows=1)
        q_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E293B")),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
                    ("BOX", (0, 0), (-1, -1), 0.75, colors.HexColor("#CBD5E1")),
                    ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#E2E8F0")),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                    ("LEFTPADDING", (0, 0), (-1, -1), 6),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ]
            )
        )
        story.append(q_table)

    # Detailed Revision Advice & Feedback
    advice = list(payload.get("revision_advice") or [])
    if advice:
        story.append(Paragraph("Detailed Revision Advice & Question Feedback", h2_style))
        for item in advice:
            qid = str(item.get("question_id", ""))
            kind = str(item.get("issue_kind", "feedback")).replace("_", " ").title()
            aw = int(item.get("awarded_half_marks", 0))
            mx = int(item.get("max_half_marks", 0))
            pending = bool(item.get("diagnosis_pending", False))
            badge = f"{kind}" + (" (Diagnosis Pending)" if pending else "")
            wrote = str(item.get("what_student_wrote") or "-")
            earned_lost = str(item.get("earned_and_lost") or "-")
            correction = str(item.get("practical_correction") or "-")
            citation = item.get("citation")
            cit_text = ""
            if isinstance(citation, Mapping):
                cit_parts = [
                    str(citation.get("chapter") or "").strip(),
                    str(citation.get("section") or "").strip(),
                    f"p. {citation['page']}" if citation.get("page") is not None else "",
                ]
                cit_clean = " | ".join(p for p in cit_parts if p)
                if cit_clean:
                    cit_text = f"<br/><b>Textbook Ref:</b> {_xml_escape(cit_clean)}"

            card_rows = [
                [
                    Paragraph(
                        f'<font color="#FFFFFF"><b>{_xml_escape(qid)} — {_xml_escape(badge)} '
                        f'({_fmt_marks(aw)} / {_fmt_marks(mx)} marks)</b></font>',
                        small_style,
                    )
                ],
                [
                    Paragraph(
                        f"<b>What you wrote:</b> {_xml_escape(wrote)}<br/>"
                        f"<b>Marks &amp; breakdown:</b> {_xml_escape(earned_lost)}<br/>"
                        f"<b>Correction:</b> {_xml_escape(correction)}"
                        f"{cit_text}",
                        small_style,
                    )
                ],
            ]
            card = Table(card_rows, colWidths=[178 * mm])
            card.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (0, 0), colors.HexColor("#334155")),
                        ("BACKGROUND", (0, 1), (0, 1), colors.HexColor("#F8FAFC")),
                        ("BOX", (0, 0), (-1, -1), 0.6, colors.HexColor("#CBD5E1")),
                        ("TOPPADDING", (0, 0), (-1, -1), 4),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                        ("LEFTPADDING", (0, 0), (-1, -1), 6),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                    ]
                )
            )
            story.append(card)
            story.append(Spacer(1, 5))

    report_hash = str(payload.get("report_hash") or "")
    if report_hash:
        story.append(Spacer(1, 6))
        story.append(
            Paragraph(
                f"Integrity SHA-256: {_xml_escape(report_hash)}",
                ParagraphStyle("HashFoot", parent=small_style, fontSize=7.5, textColor=colors.HexColor("#64748B")),
            )
        )

    doc.build(story)
    pdf_bytes = buf.getvalue()
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(pdf_bytes)
    return pdf_bytes

