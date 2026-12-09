"""Stage 09 · tutor review and feedback: review queue, decisions, score locking, feedback generation, edits, and approval."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from sqlalchemy import text

from scoreclick.core.auth import Scope
from scoreclick.core.domain import (
    APPROVAL_AND_RELEASE_ROLES,
    DEFAULT_EXAM_MAX_HALF_MARKS,
    AnswerDisposition,
    ScriptRevisionState,
)
from scoreclick.core.errors import ConflictError, Denied, InvalidInputError, PrerequisiteBlockedError
from scoreclick.db.engine import DatabaseService
from scoreclick.gateway import ExecutionMode, GatewayPolicy, ProviderRequest, run_provider_call
from scoreclick.pipeline.answer_mapping import AnswerMap, MapRevision, MappingEdit, apply_mapping_override
from scoreclick.pipeline.exam_intake import ExamDraft
from scoreclick.pipeline.grading import CriterionDraft, ScoreDraft, aggregate_marks, validate_criterion_drafts
from scoreclick.pipeline.ocr_routing import AnswerEvidence
from scoreclick.pipeline.rubric import Criterion, QuestionRubric, RubricDraft
from scoreclick.pipeline.textbook import (
    IndexRevision,
    ProposedRef,
    UnresolvedRef,
    VerifiedRef,
    retrieve_revision_sources,
    verify_book_reference,
)
from scoreclick.pipeline.verification import ReviewItem
from scoreclick.providers.base import ProviderAdapter
from scoreclick.storage.blobs import PrivateBlobStorage


@dataclass(frozen=True, slots=True)
class ReviewDecisionInput:
    """Validated tutor/reviewer decision targeting a specific ReviewItem version."""

    review_item_id: str
    decision_type: str  # mark_update | dismiss | confirm_blank | mapping_override | request_rescan | resolve_identity
    reason: str
    question_id: str | None = None
    criterion_id: str | None = None
    awarded_half_marks: int | None = None
    mapping_edit: MappingEdit | None = None


@dataclass(frozen=True, slots=True)
class ReviewRevision:
    """Committed review decision revision with updated version, recalculated total, and audit link."""

    decision_id: str
    review_item_id: str
    script_revision_id: str
    decision_type: str
    new_version: int
    status: str
    blocks_release: bool
    question_id: str
    criterion_id: str
    awarded_half_marks: int | None
    recomputed_total_half_marks: int
    invalidated_approvals: int
    actor_id: str
    reason: str
    audit_id: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision_id": self.decision_id,
            "review_item_id": self.review_item_id,
            "script_revision_id": self.script_revision_id,
            "decision_type": self.decision_type,
            "new_version": self.new_version,
            "status": self.status,
            "blocks_release": self.blocks_release,
            "question_id": self.question_id,
            "criterion_id": self.criterion_id,
            "awarded_half_marks": self.awarded_half_marks,
            "recomputed_total_half_marks": self.recomputed_total_half_marks,
            "invalidated_approvals": self.invalidated_approvals,
            "actor_id": self.actor_id,
            "reason": self.reason,
            "audit_id": self.audit_id,
        }


@dataclass(frozen=True, slots=True)
class ApprovedScore:
    """Immutable tutor-approved score snapshot bound to a script revision and rubric."""

    score_revision: str
    approval_id: str
    script_revision_id: str
    script_id: str
    rubric_revision_id: str
    version: int
    total_half_marks: int
    max_half_marks: int
    question_scores: dict[str, dict[str, Any]]
    criterion_scores: dict[str, dict[str, Any]]
    approved_by: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "score_revision": self.score_revision,
            "approval_id": self.approval_id,
            "script_revision_id": self.script_revision_id,
            "script_id": self.script_id,
            "rubric_revision_id": self.rubric_revision_id,
            "version": self.version,
            "total_half_marks": self.total_half_marks,
            "max_half_marks": self.max_half_marks,
            "question_scores": self.question_scores,
            "criterion_scores": self.criterion_scores,
            "approved_by": self.approved_by,
        }


@dataclass(frozen=True, slots=True)
class ApprovedScoreSet:
    """Set of explicitly selected script revisions locked by tutor approval."""

    batch_id: str
    centre_id: str
    approved_by: str
    approved_scores: tuple[ApprovedScore, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "centre_id": self.centre_id,
            "approved_by": self.approved_by,
            "approved_scores": [s.to_dict() for s in self.approved_scores],
        }


@dataclass(frozen=True, slots=True)
class FeedbackPlanItem:
    """Planned feedback entry derived from an approved deduction or unreadable-evidence hold."""

    question_id: str
    awarded_half_marks: int
    max_half_marks: int
    deducted_half_marks: int
    issue_kind: str  # slip | conceptual_gap | unreadable_pending
    diagnosis_pending: bool
    pending_reason: str | None
    student_text_excerpt: str
    omitted_or_deducted_criteria: tuple[dict[str, Any], ...]
    proposed_citation: ProposedRef | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "question_id": self.question_id,
            "awarded_half_marks": self.awarded_half_marks,
            "max_half_marks": self.max_half_marks,
            "deducted_half_marks": self.deducted_half_marks,
            "issue_kind": self.issue_kind,
            "diagnosis_pending": self.diagnosis_pending,
            "pending_reason": self.pending_reason,
            "student_text_excerpt": self.student_text_excerpt,
            "omitted_or_deducted_criteria": list(self.omitted_or_deducted_criteria),
            "proposed_citation": (
                {
                    "edition": self.proposed_citation.edition,
                    "section_id": self.proposed_citation.section_id,
                    "excerpt": self.proposed_citation.excerpt,
                    "pdf_page": self.proposed_citation.pdf_page,
                    "printed_page": self.proposed_citation.printed_page,
                }
                if self.proposed_citation is not None
                else None
            ),
        }


@dataclass(frozen=True, slots=True)
class FeedbackPlan:
    """Structured plan driving feedback drafting for one approved script revision."""

    script_revision_id: str
    script_id: str
    score_revision: str
    rubric_revision_id: str
    total_half_marks: int
    max_half_marks: int
    question_marks: dict[str, int]
    items: tuple[FeedbackPlanItem, ...]
    edition: str | None = None
    index_revision_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "script_revision_id": self.script_revision_id,
            "script_id": self.script_id,
            "score_revision": self.score_revision,
            "rubric_revision_id": self.rubric_revision_id,
            "total_half_marks": self.total_half_marks,
            "max_half_marks": self.max_half_marks,
            "question_marks": dict(self.question_marks),
            "edition": self.edition,
            "index_revision_id": self.index_revision_id,
            "items": [it.to_dict() for it in self.items],
        }


@dataclass(frozen=True, slots=True)
class FeedbackDraftItem:
    """Rendered feedback entry for a deducted question."""

    question_id: str
    issue_kind: str
    diagnosis_pending: bool
    awarded_half_marks: int
    max_half_marks: int
    what_student_wrote: str
    earned_and_lost: str
    practical_correction: str
    pending_reason: str | None = None
    citation: VerifiedRef | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "question_id": self.question_id,
            "issue_kind": self.issue_kind,
            "diagnosis_pending": self.diagnosis_pending,
            "awarded_half_marks": self.awarded_half_marks,
            "max_half_marks": self.max_half_marks,
            "what_student_wrote": self.what_student_wrote,
            "earned_and_lost": self.earned_and_lost,
            "practical_correction": self.practical_correction,
            "pending_reason": self.pending_reason,
            "citation": self.citation.to_dict() if self.citation is not None else None,
        }


@dataclass(frozen=True, slots=True)
class FeedbackDraft:
    """Template or gateway-rewritten feedback draft bound to an approved score revision."""

    script_revision_id: str
    script_id: str
    score_revision: str
    total_half_marks: int
    max_half_marks: int
    question_marks: dict[str, int]
    summary_note: str
    items: tuple[FeedbackDraftItem, ...]
    source_mode: str = "template"  # template | gateway_rewrite
    has_unreadable_pending: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "script_revision_id": self.script_revision_id,
            "script_id": self.script_id,
            "score_revision": self.score_revision,
            "total_half_marks": self.total_half_marks,
            "max_half_marks": self.max_half_marks,
            "question_marks": dict(self.question_marks),
            "summary_note": self.summary_note,
            "items": [it.to_dict() for it in self.items],
            "source_mode": self.source_mode,
            "has_unreadable_pending": self.has_unreadable_pending,
        }


@dataclass(frozen=True, slots=True)
class ValidatedFeedback:
    """Validation outcome verifying marks, diagnoses, and same-edition citations."""

    valid: bool
    draft: FeedbackDraft
    issues: tuple[dict[str, Any], ...] = ()
    route_to_review: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "route_to_review": self.route_to_review,
            "issues": list(self.issues),
            "draft": self.draft.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class FeedbackRevision:
    """Versioned feedback artifact persisted in PostgreSQL and pinned to score_revision."""

    feedback_revision_id: str
    script_revision_id: str
    score_revision: str
    version: int
    valid: bool
    validation_status: str
    draft: FeedbackDraft
    issues: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "feedback_revision_id": self.feedback_revision_id,
            "script_revision_id": self.script_revision_id,
            "score_revision": self.score_revision,
            "version": self.version,
            "valid": self.valid,
            "validation_status": self.validation_status,
            "issues": list(self.issues),
            "draft": self.draft.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class FeedbackApproval:
    """Tutor approval binding exact score_revision and feedback_revision_id."""

    approval_id: str
    script_revision_id: str
    score_revision: str
    feedback_revision_id: str
    feedback_version: int
    approved_by: str
    valid: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "approval_id": self.approval_id,
            "script_revision_id": self.script_revision_id,
            "score_revision": self.score_revision,
            "feedback_revision_id": self.feedback_revision_id,
            "feedback_version": self.feedback_version,
            "approved_by": self.approved_by,
            "valid": self.valid,
        }


def _require_approval_role(scope: Scope, action_label: str) -> None:
    if scope.granted_role not in APPROVAL_AND_RELEASE_ROLES:
        raise Denied(f"Only owner or tutor can {action_label}; got '{scope.granted_role.value}'")


def _invalidate_script_approvals_conn(
    conn: Any,
    *,
    centre_id: str,
    script_revision_id: str,
    now: datetime,
) -> int:
    res_sa = conn.execute(
        text(
            "UPDATE score_approvals SET valid = FALSE, invalidated_at = :now "
            "WHERE centre_id = :cid AND script_revision_id = :srid AND valid = TRUE"
        ),
        {"now": now, "cid": centre_id, "srid": script_revision_id},
    )
    conn.execute(
        text(
            "UPDATE score_snapshots SET valid = FALSE, is_current = FALSE, invalidated_at = :now "
            "WHERE centre_id = :cid AND script_revision_id = :srid AND valid = TRUE"
        ),
        {"now": now, "cid": centre_id, "srid": script_revision_id},
    )
    conn.execute(
        text(
            "UPDATE feedback_revisions SET valid = FALSE, invalidated_at = :now "
            "WHERE centre_id = :cid AND script_revision_id = :srid AND valid = TRUE"
        ),
        {"now": now, "cid": centre_id, "srid": script_revision_id},
    )
    res_fa = conn.execute(
        text(
            "UPDATE feedback_approvals SET valid = FALSE, invalidated_at = :now "
            "WHERE centre_id = :cid AND script_revision_id = :srid AND valid = TRUE"
        ),
        {"now": now, "cid": centre_id, "srid": script_revision_id},
    )
    return int(res_sa.rowcount or 0) + int(res_fa.rowcount or 0)


def _recompute_script_totals_conn(
    conn: Any,
    *,
    centre_id: str,
    script_revision_id: str,
    rubric_revision_id: str,
    rubric: RubricDraft | None,
) -> tuple[int, bool]:
    cd_rows = conn.execute(
        text(
            "SELECT question_id, criterion_id, evidence_hash, criterion_hash, status, "
            "awarded_half_marks, method, evidence_region_ids_json, rationale, review_reason "
            "FROM criterion_drafts "
            "WHERE centre_id = :cid AND script_revision_id = :srid AND rubric_revision_id = :rrid"
        ),
        {"cid": centre_id, "srid": script_revision_id, "rrid": rubric_revision_id},
    ).mappings().all()

    if rubric is not None:
        crit_meta = {c.criterion_id: c for q in rubric.questions for c in q.criteria}
        drafts = [
            CriterionDraft(
                criterion_id=str(r["criterion_id"]),
                question_id=str(r["question_id"]),
                status=str(r["status"]),
                awarded_half_marks=r["awarded_half_marks"],
                max_half_marks=crit_meta[str(r["criterion_id"])].awarded_half_marks if str(r["criterion_id"]) in crit_meta else 0,
                method=str(r["method"]),
                evidence_region_ids=tuple(str(x) for x in (r["evidence_region_ids_json"] or [])),
                rationale=str(r["rationale"] or ""),
                review_reason=r["review_reason"],
                alternative_group_id=crit_meta[str(r["criterion_id"])].alternative_group_id if str(r["criterion_id"]) in crit_meta else None,
                criterion_hash=str(r["criterion_hash"] or ""),
                evidence_hash=str(r["evidence_hash"] or ""),
            )
            for r in cd_rows
        ]
        sd = aggregate_marks(drafts, rubric)
        for qid, qs in sd.question_scores.items():
            conn.execute(
                text(
                    "UPDATE question_evaluations "
                    "SET awarded_half_marks = :aw, state = :st, updated_at = NOW() "
                    "WHERE centre_id = :cid AND script_revision_id = :srid AND question_id = :qid"
                ),
                {
                    "aw": qs.awarded_half_marks,
                    "st": "needs_review" if qs.provisional else "draft",
                    "cid": centre_id,
                    "srid": script_revision_id,
                    "qid": qid,
                },
            )
        conn.execute(
            text(
                "UPDATE score_drafts "
                "SET total_half_marks = :tot, provisional = :prov, "
                "unresolved_question_ids_json = CAST(:uq AS jsonb), "
                "question_scores_json = CAST(:qs AS jsonb) "
                "WHERE centre_id = :cid AND script_revision_id = :srid AND rubric_revision_id = :rrid"
            ),
            {
                "tot": sd.total_half_marks,
                "prov": sd.provisional,
                "uq": json.dumps(list(sd.unresolved_question_ids)),
                "qs": json.dumps({k: v.to_dict() for k, v in sd.question_scores.items()}),
                "cid": centre_id,
                "srid": script_revision_id,
                "rrid": rubric_revision_id,
            },
        )
        return sd.total_half_marks, sd.provisional

    # Fallback summation from criterion_drafts grouped by question when RubricDraft is not passed
    q_totals: dict[str, int] = {}
    provisional = False
    for r in cd_rows:
        if r["status"] != "scored" or r["awarded_half_marks"] is None:
            provisional = True
            continue
        qid = str(r["question_id"])
        q_totals[qid] = q_totals.get(qid, 0) + int(r["awarded_half_marks"])

    for qid, pts in q_totals.items():
        conn.execute(
            text(
                "UPDATE question_evaluations SET awarded_half_marks = :aw, updated_at = NOW() "
                "WHERE centre_id = :cid AND script_revision_id = :srid AND question_id = :qid"
            ),
            {"aw": pts, "cid": centre_id, "srid": script_revision_id, "qid": qid},
        )
    total = min(DEFAULT_EXAM_MAX_HALF_MARKS, sum(q_totals.values()))
    conn.execute(
        text(
            "UPDATE score_drafts SET total_half_marks = :tot, provisional = :prov "
            "WHERE centre_id = :cid AND script_revision_id = :srid AND rubric_revision_id = :rrid"
        ),
        {"tot": total, "prov": provisional, "cid": centre_id, "srid": script_revision_id, "rrid": rubric_revision_id},
    )
    return total, provisional


# 1. get_review_queue
def get_review_queue(
    scope: Scope,
    batch: str,
    filters: Mapping[str, Any] | None = None,
    *,
    db: DatabaseService,
) -> list[ReviewItem]:
    """Expose only centre-scoped review items with severity, crop refs, rubric, and proposed mark."""
    batch_id = batch.strip()
    if not batch_id:
        raise InvalidInputError("batch_id is required to query review queue")

    flt = dict(filters or {})
    clauses = ["centre_id = :cid", "batch_id = :bid"]
    params: dict[str, Any] = {"cid": scope.centre_id, "bid": batch_id}

    status = flt.get("status")
    if status is not None and str(status).strip():
        clauses.append("status = :status")
        params["status"] = str(status).strip().lower()
    elif "include_closed" not in flt or not bool(flt["include_closed"]):
        clauses.append("status = 'open'")

    if flt.get("severity"):
        clauses.append("severity = :severity")
        params["severity"] = str(flt["severity"]).strip().lower()
    if flt.get("blocks_release") is not None:
        clauses.append("blocks_release = :blk")
        params["blk"] = bool(flt["blocks_release"])
    if flt.get("question_id") is not None and str(flt["question_id"]).strip():
        clauses.append("question_id = :qid")
        params["qid"] = str(flt["question_id"]).strip()
    if flt.get("script_revision_id"):
        clauses.append("script_revision_id = :srid")
        params["srid"] = str(flt["script_revision_id"]).strip()

    limit = max(1, min(500, int(flt.get("limit", 100))))
    offset = max(0, int(flt.get("offset", 0)))
    params["lim"] = limit
    params["off"] = offset

    sql = (
        "SELECT review_item_id, centre_id, batch_id, script_revision_id, rubric_revision_id, "
        "question_id, criterion_id, question_type, signal_type, severity, blocks_release, "
        "priority_score, status, version, crop_refs_json, evidence_region_ids_json, "
        "rubric_excerpt_json, proposed_half_marks, max_half_marks, first_reading_json, "
        "second_reading_json, reason "
        f"FROM review_items WHERE {' AND '.join(clauses)} "
        "ORDER BY blocks_release DESC, priority_score DESC, question_id, criterion_id, review_item_id "
        "LIMIT :lim OFFSET :off"
    )
    with db.engine.connect() as conn:
        rows = conn.execute(text(sql), params).mappings().all()

    return [
        ReviewItem(
            review_item_id=str(r["review_item_id"]),
            centre_id=str(r["centre_id"]),
            batch_id=str(r["batch_id"]),
            script_revision_id=str(r["script_revision_id"]),
            rubric_revision_id=str(r["rubric_revision_id"] or ""),
            question_id=str(r["question_id"]),
            criterion_id=str(r["criterion_id"]),
            question_type=str(r["question_type"] or "theory"),
            signal_type=str(r["signal_type"]),
            severity=str(r["severity"]),
            blocks_release=bool(r["blocks_release"]),
            priority_score=float(r["priority_score"]),
            status=str(r["status"]),
            version=int(r["version"]),
            crop_refs=tuple(str(c) for c in (r["crop_refs_json"] or [])),
            evidence_region_ids=tuple(str(x) for x in (r["evidence_region_ids_json"] or [])),
            rubric_excerpt=dict(r["rubric_excerpt_json"] or {}),
            proposed_half_marks=r["proposed_half_marks"],
            max_half_marks=r["max_half_marks"],
            first_reading=dict(r["first_reading_json"]) if r["first_reading_json"] is not None else None,
            second_reading=dict(r["second_reading_json"]) if r["second_reading_json"] is not None else None,
            reason=str(r["reason"]),
        )
        for r in rows
    ]


# 2. apply_review_decision
def apply_review_decision(
    scope: Scope,
    decision: ReviewDecisionInput | Mapping[str, Any],
    expected_version: int,
    *,
    db: DatabaseService,
    exam: ExamDraft | None = None,
    rubric: RubricDraft | None = None,
) -> ReviewRevision:
    """Validate revision and criteria, persist actor and reason, reject stale edits, and support rescans/mapping overrides."""
    if not scope.actor_id.strip():
        raise Denied("Actor identity is required for review decisions")
    if expected_version < 1:
        raise InvalidInputError("expected_version must be >= 1")

    if isinstance(decision, Mapping):
        raw_map_edit = decision.get("mapping_edit")
        map_edit_obj = (
            MappingEdit(
                source_question_id=str(raw_map_edit["source_question_id"]),
                destination_question_id=str(raw_map_edit["destination_question_id"]),
                region_ids=tuple(str(r) for r in raw_map_edit.get("region_ids", ())),
                reason=str(raw_map_edit.get("reason") or decision.get("reason") or ""),
            )
            if isinstance(raw_map_edit, Mapping)
            else None
        )
        dec = ReviewDecisionInput(
            review_item_id=str(decision["review_item_id"]),
            decision_type=str(decision["decision_type"]).strip().lower(),
            reason=str(decision.get("reason") or ""),
            question_id=decision.get("question_id"),
            criterion_id=decision.get("criterion_id"),
            awarded_half_marks=(
                int(decision["awarded_half_marks"])
                if decision.get("awarded_half_marks") is not None
                else None
            ),
            mapping_edit=map_edit_obj,
        )
    else:
        dec = decision

    if not dec.reason.strip():
        raise InvalidInputError("Review decision reason is required")
    valid_types = {"mark_update", "dismiss", "confirm_blank", "mapping_override", "request_rescan", "resolve_identity"}
    if dec.decision_type not in valid_types:
        raise InvalidInputError(f"Unsupported decision_type '{dec.decision_type}'")
    if dec.decision_type == "resolve_identity":
        _require_approval_role(scope, "resolve identity/binding conflicts")

    now = datetime.now(timezone.utc)
    decision_id = f"rdec_{uuid.uuid4().hex[:16]}"
    audit_id = f"aud_{uuid.uuid4().hex[:16]}"
    map_override_needed = False
    map_revision_row: dict[str, Any] | None = None

    with db.engine.begin() as conn:
        item_row = conn.execute(
            text(
                "SELECT review_item_id, centre_id, batch_id, script_revision_id, rubric_revision_id, "
                "question_id, criterion_id, signal_type, severity, blocks_release, status, version, max_half_marks "
                "FROM review_items WHERE review_item_id = :rid FOR UPDATE"
            ),
            {"rid": dec.review_item_id},
        ).mappings().first()

        if item_row is None:
            raise InvalidInputError(f"Unknown review_item_id '{dec.review_item_id}'")
        if str(item_row["centre_id"]) != scope.centre_id:
            raise Denied("Cannot modify review item belonging to another centre")

        current_ver = int(item_row["version"])
        if current_ver != expected_version:
            raise ConflictError(
                f"Stale review edit on '{dec.review_item_id}': expected version {expected_version}, actual {current_ver}"
            )

        batch_id = str(item_row["batch_id"])
        srev_id = str(item_row["script_revision_id"])
        rrid = str(item_row["rubric_revision_id"] or "")
        qid = (dec.question_id or str(item_row["question_id"]) or "").strip()
        crid = (dec.criterion_id or str(item_row["criterion_id"]) or "").strip()

        if rubric is None and rrid:
            rr_row = conn.execute(
                text("SELECT rubric_json FROM rubric_revisions WHERE rubric_revision_id = :rrid AND centre_id = :cid"),
                {"rrid": rrid, "cid": scope.centre_id},
            ).first()
            if rr_row is not None:
                rubric = RubricDraft.from_dict(rr_row[0])

        crit_max = int(item_row["max_half_marks"]) if item_row["max_half_marks"] is not None else None
        if rubric is not None and crid:
            crit_obj = next((c for q in rubric.questions for c in q.criteria if c.criterion_id == crid), None)
            if crit_obj is None:
                raise InvalidInputError(f"Unknown criterion_id '{crid}' in approved rubric '{rrid}'")
            if qid and crit_obj.question_id != qid:
                raise InvalidInputError(f"Criterion '{crid}' belongs to '{crit_obj.question_id}', not '{qid}'")
            qid = crit_obj.question_id
            crit_max = crit_obj.awarded_half_marks

        new_status = "resolved"
        new_blocks_release = False
        awarded_hm = dec.awarded_half_marks
        invalidated_count = 0

        if dec.decision_type == "mark_update":
            if not crid:
                raise InvalidInputError("criterion_id is required for mark_update")
            if awarded_hm is None or awarded_hm < 0:
                raise InvalidInputError("awarded_half_marks must be a non-negative integer")
            if crit_max is not None and awarded_hm > crit_max:
                raise InvalidInputError(f"awarded_half_marks {awarded_hm} exceeds criterion max {crit_max}")
            conn.execute(
                text(
                    "UPDATE criterion_drafts "
                    "SET status = 'scored', awarded_half_marks = :aw, method = 'tutor_review', "
                    "rationale = :rat, review_reason = NULL "
                    "WHERE centre_id = :cid AND script_revision_id = :srid AND criterion_id = :crid"
                ),
                {"aw": awarded_hm, "rat": f"Tutor review decision: {dec.reason.strip()}", "cid": scope.centre_id, "srid": srev_id, "crid": crid},
            )
            invalidated_count = _invalidate_script_approvals_conn(
                conn, centre_id=scope.centre_id, script_revision_id=srev_id, now=now
            )
            conn.execute(
                text(
                    "UPDATE script_revisions "
                    "SET state = CASE WHEN state IN ('approved', 'released') THEN 'needs_review' ELSE state END "
                    "WHERE centre_id = :cid AND script_revision_id = :srid"
                ),
                {"cid": scope.centre_id, "srid": srev_id},
            )
        elif dec.decision_type == "confirm_blank":
            if awarded_hm is not None and awarded_hm != 0:
                raise InvalidInputError("Confirmed blank cannot receive non-zero half-marks")
            awarded_hm = 0
            if crid:
                conn.execute(
                    text(
                        "UPDATE criterion_drafts "
                        "SET status = 'scored', awarded_half_marks = 0, method = 'tutor_review', "
                        "rationale = :rat, review_reason = NULL "
                        "WHERE centre_id = :cid AND script_revision_id = :srid AND criterion_id = :crid"
                    ),
                    {"rat": f"Confirmed blank by tutor: {dec.reason.strip()}", "cid": scope.centre_id, "srid": srev_id, "crid": crid},
                )
            elif qid:
                conn.execute(
                    text(
                        "UPDATE criterion_drafts "
                        "SET status = 'scored', awarded_half_marks = 0, method = 'tutor_review', "
                        "rationale = :rat, review_reason = NULL "
                        "WHERE centre_id = :cid AND script_revision_id = :srid AND question_id = :qid"
                    ),
                    {"rat": f"Confirmed blank by tutor: {dec.reason.strip()}", "cid": scope.centre_id, "srid": srev_id, "qid": qid},
                )
            invalidated_count = _invalidate_script_approvals_conn(
                conn, centre_id=scope.centre_id, script_revision_id=srev_id, now=now
            )
        elif dec.decision_type == "request_rescan":
            new_status = "open"
            new_blocks_release = True
            conn.execute(
                text(
                    "UPDATE script_revisions SET state = 'needs_review', blocks_release = TRUE "
                    "WHERE centre_id = :cid AND script_revision_id = :srid"
                ),
                {"cid": scope.centre_id, "srid": srev_id},
            )
            invalidated_count = _invalidate_script_approvals_conn(
                conn, centre_id=scope.centre_id, script_revision_id=srev_id, now=now
            )
        elif dec.decision_type == "resolve_identity":
            conn.execute(
                text(
                    "UPDATE script_revisions SET binding_status = 'valid', blocks_release = FALSE "
                    "WHERE centre_id = :cid AND script_revision_id = :srid"
                ),
                {"cid": scope.centre_id, "srid": srev_id},
            )
        elif dec.decision_type == "mapping_override":
            if dec.mapping_edit is None or exam is None:
                raise InvalidInputError("mapping_edit and exam are required for mapping_override decisions")
            am_row = conn.execute(
                text(
                    "SELECT map_revision_id, script_id, version, map_json, override_history_json "
                    "FROM answer_map_revisions "
                    "WHERE centre_id = :cid AND script_revision_id = :srid AND is_current = TRUE"
                ),
                {"cid": scope.centre_id, "srid": srev_id},
            ).mappings().first()
            if am_row is None:
                raise InvalidInputError(f"No current answer_map_revision found for script '{srev_id}'")
            map_override_needed = True
            map_revision_row = dict(am_row)
        elif dec.decision_type == "dismiss":
            if bool(item_row["blocks_release"]):
                raise InvalidInputError("Cannot dismiss a release-blocking review item; resolve explicitly")
            new_status = "dismissed"

        updated_ver_row = conn.execute(
            text(
                "UPDATE review_items "
                "SET status = :st, blocks_release = :blk, version = version + 1, "
                "proposed_half_marks = COALESCE(:aw, proposed_half_marks), "
                "resolved_by = :actor, resolution_note = :rsn, updated_at = :now "
                "WHERE review_item_id = :rid AND centre_id = :cid AND version = :exp "
                "RETURNING version"
            ),
            {
                "st": new_status,
                "blk": new_blocks_release,
                "aw": awarded_hm,
                "actor": scope.actor_id,
                "rsn": dec.reason.strip(),
                "now": now,
                "rid": dec.review_item_id,
                "cid": scope.centre_id,
                "exp": expected_version,
            },
        ).first()
        if updated_ver_row is None:
            raise ConflictError(f"Concurrent update detected on review item '{dec.review_item_id}'")
        new_version = int(updated_ver_row[0])

        # Recompute script totals cleanly
        recomputed_total, _ = _recompute_script_totals_conn(
            conn,
            centre_id=scope.centre_id,
            script_revision_id=srev_id,
            rubric_revision_id=rrid,
            rubric=rubric,
        )

        # Keep script_revisions.blocks_release accurate against remaining open blockers
        open_blk = conn.execute(
            text(
                "SELECT COUNT(*) FROM review_items "
                "WHERE centre_id = :cid AND script_revision_id = :srid "
                "AND status = 'open' AND blocks_release = TRUE"
            ),
            {"cid": scope.centre_id, "srid": srev_id},
        ).scalar_one()
        if int(open_blk) > 0:
            conn.execute(
                text(
                    "UPDATE script_revisions SET blocks_release = TRUE "
                    "WHERE centre_id = :cid AND script_revision_id = :srid"
                ),
                {"cid": scope.centre_id, "srid": srev_id},
            )

        conn.execute(
            text(
                "INSERT INTO review_decisions "
                "(decision_id, centre_id, batch_id, script_revision_id, review_item_id, score_revision, "
                "question_id, criterion_id, decision_type, awarded_half_marks, expected_version, "
                "new_version, actor_id, reason, details_json) "
                "VALUES (:did, :cid, :bid, :srid, :rid, 'draft', :qid, :crid, :dtype, :aw, :ev, :nv, "
                ":actor, :rsn, CAST(:det AS jsonb))"
            ),
            {
                "did": decision_id,
                "cid": scope.centre_id,
                "bid": batch_id,
                "srid": srev_id,
                "rid": dec.review_item_id,
                "qid": qid,
                "crid": crid,
                "dtype": dec.decision_type,
                "aw": awarded_hm,
                "ev": expected_version,
                "nv": new_version,
                "actor": scope.actor_id,
                "rsn": dec.reason.strip(),
                "det": json.dumps(
                    {"recomputed_total_half_marks": recomputed_total, "invalidated_approvals": invalidated_count}
                ),
            },
        )
        conn.execute(
            text(
                "INSERT INTO audit_entries "
                "(audit_id, centre_id, actor_id, entity_type, entity_id, action, details_json) "
                "VALUES (:aid, :cid, :actor, 'review_item', :eid, 'apply_review_decision', CAST(:det AS jsonb))"
            ),
            {
                "aid": audit_id,
                "cid": scope.centre_id,
                "actor": scope.actor_id,
                "eid": dec.review_item_id,
                "det": json.dumps(
                    {
                        "decision_id": decision_id,
                        "decision_type": dec.decision_type,
                        "script_revision_id": srev_id,
                        "expected_version": expected_version,
                        "new_version": new_version,
                        "awarded_half_marks": awarded_hm,
                        "reason": dec.reason.strip(),
                        "invalidated_approvals": invalidated_count,
                    }
                ),
            },
        )

    if map_override_needed and map_revision_row is not None and dec.mapping_edit is not None and exam is not None:
        mrev = MapRevision(
            map_revision_id=str(map_revision_row["map_revision_id"]),
            script_revision_id=srev_id,
            script_id=str(map_revision_row["script_id"]),
            version=int(map_revision_row["version"]),
            answer_map=AnswerMap.from_dict(map_revision_row["map_json"]),
            override_history=tuple(dict(x) for x in (map_revision_row["override_history_json"] or [])),
        )
        override_rev = apply_mapping_override(
            mrev,
            dec.mapping_edit,
            scope.actor_id,
            exam=exam,
            scope=scope,
            db=db,
        )
        recomputed_total = override_rev.recomputed_total_half_marks
        invalidated_count += override_rev.invalidated_approvals

    return ReviewRevision(
        decision_id=decision_id,
        review_item_id=dec.review_item_id,
        script_revision_id=srev_id,
        decision_type=dec.decision_type,
        new_version=new_version,
        status=new_status,
        blocks_release=new_blocks_release,
        question_id=qid,
        criterion_id=crid,
        awarded_half_marks=awarded_hm,
        recomputed_total_half_marks=recomputed_total,
        invalidated_approvals=invalidated_count,
        actor_id=scope.actor_id,
        reason=dec.reason.strip(),
        audit_id=audit_id,
    )


# 3. lock_reviewed_scores
def lock_reviewed_scores(
    scope: Scope,
    selected_script_revisions: Sequence[str],
    tutor: str,
    *,
    db: DatabaseService,
    rubric: RubricDraft | None = None,
    batch_id: str | None = None,
) -> ApprovedScoreSet:
    """Require affirmative tutor approval of explicit ready script revisions and freeze scores + rubric; unselected scripts keep pending state."""
    _require_approval_role(scope, "approve and lock reviewed scores")
    tutor_id = tutor.strip()
    if not tutor_id:
        raise InvalidInputError("Tutor actor ID is required to lock scores")

    selected = [str(s).strip() for s in selected_script_revisions if str(s).strip()]
    if not selected:
        raise InvalidInputError("At least one script_revision_id must be selected for approval")
    if len(set(selected)) != len(selected):
        raise InvalidInputError("Duplicate script_revision_id in approval selection")

    approved_list: list[ApprovedScore] = []
    resolved_batch_id = batch_id or ""
    now = datetime.now(timezone.utc)

    with db.engine.begin() as conn:
        for srev_id in selected:
            sr_row = conn.execute(
                text(
                    "SELECT script_revision_id, centre_id, batch_id, script_id, is_current, "
                    "state, binding_status, blocks_release "
                    "FROM script_revisions WHERE script_revision_id = :srid FOR UPDATE"
                ),
                {"srid": srev_id},
            ).mappings().first()
            if sr_row is None:
                raise InvalidInputError(f"Unknown script_revision_id '{srev_id}'")
            if str(sr_row["centre_id"]) != scope.centre_id:
                raise Denied("Cannot approve script revision belonging to another centre")
            if not bool(sr_row["is_current"]):
                raise ConflictError(f"Script revision '{srev_id}' is superseded and cannot be approved")
            if str(sr_row["binding_status"]) != "valid" or bool(sr_row["blocks_release"]):
                raise PrerequisiteBlockedError(
                    f"Script revision '{srev_id}' has unresolved binding or release blockers"
                )
            if resolved_batch_id and str(sr_row["batch_id"]) != resolved_batch_id:
                raise InvalidInputError(f"Script '{srev_id}' belongs to another batch")
            resolved_batch_id = str(sr_row["batch_id"])

            open_reviews = conn.execute(
                text(
                    "SELECT COUNT(*) FROM review_items "
                    "WHERE centre_id = :cid AND script_revision_id = :srid AND status = 'open'"
                ),
                {"cid": scope.centre_id, "srid": srev_id},
            ).scalar_one()
            if int(open_reviews) > 0:
                raise PrerequisiteBlockedError(
                    f"Script revision '{srev_id}' still has {open_reviews} open review item(s)"
                )

            sd_row = conn.execute(
                text(
                    "SELECT rubric_revision_id, total_half_marks, max_half_marks, provisional, question_scores_json "
                    "FROM score_drafts WHERE centre_id = :cid AND script_revision_id = :srid "
                    "ORDER BY created_at DESC LIMIT 1"
                ),
                {"cid": scope.centre_id, "srid": srev_id},
            ).mappings().first()
            if sd_row is None:
                raise PrerequisiteBlockedError(f"No score draft found for '{srev_id}'; run Stage 07 first")

            rrid = str(sd_row["rubric_revision_id"])
            active_rubric = rubric
            if active_rubric is None:
                rub_row = conn.execute(
                    text("SELECT rubric_json FROM rubric_revisions WHERE rubric_revision_id = :rrid AND centre_id = :cid"),
                    {"rrid": rrid, "cid": scope.centre_id},
                ).first()
                if rub_row is None:
                    raise PrerequisiteBlockedError(f"Approved rubric '{rrid}' not found")
                active_rubric = RubricDraft.from_dict(rub_row[0])

            cd_rows = conn.execute(
                text(
                    "SELECT question_id, criterion_id, evidence_hash, criterion_hash, status, "
                    "awarded_half_marks, method, evidence_region_ids_json, rationale, review_reason "
                    "FROM criterion_drafts "
                    "WHERE centre_id = :cid AND script_revision_id = :srid AND rubric_revision_id = :rrid"
                ),
                {"cid": scope.centre_id, "srid": srev_id, "rrid": rrid},
            ).mappings().all()
            crit_meta = {c.criterion_id: c for q in active_rubric.questions for c in q.criteria}
            drafts = [
                CriterionDraft(
                    criterion_id=str(r["criterion_id"]),
                    question_id=str(r["question_id"]),
                    status=str(r["status"]),
                    awarded_half_marks=r["awarded_half_marks"],
                    max_half_marks=crit_meta[str(r["criterion_id"])].awarded_half_marks if str(r["criterion_id"]) in crit_meta else 0,
                    method=str(r["method"]),
                    evidence_region_ids=tuple(str(x) for x in (r["evidence_region_ids_json"] or [])),
                    rationale=str(r["rationale"] or ""),
                    review_reason=r["review_reason"],
                    alternative_group_id=crit_meta[str(r["criterion_id"])].alternative_group_id if str(r["criterion_id"]) in crit_meta else None,
                    criterion_hash=str(r["criterion_hash"] or ""),
                    evidence_hash=str(r["evidence_hash"] or ""),
                )
                for r in cd_rows
            ]
            val_issues = validate_criterion_drafts(drafts, active_rubric)
            if val_issues:
                raise PrerequisiteBlockedError(
                    f"Criterion validation failed for '{srev_id}': {val_issues[0].message}"
                )
            score_draft = aggregate_marks(drafts, active_rubric)
            if score_draft.provisional:
                raise PrerequisiteBlockedError(
                    f"Script revision '{srev_id}' still has provisional/unscored criteria: {list(score_draft.unresolved_question_ids)}"
                )

            max_ver = conn.execute(
                text(
                    "SELECT COALESCE(MAX(version), 0) FROM score_snapshots "
                    "WHERE centre_id = :cid AND script_revision_id = :srid"
                ),
                {"cid": scope.centre_id, "srid": srev_id},
            ).scalar_one()
            next_ver = int(max_ver) + 1
            score_revision = f"srev_{srev_id[-8:]}_v{next_ver}_{uuid.uuid4().hex[:6]}"
            approval_id = f"sapp_{uuid.uuid4().hex[:16]}"

            # Supersede any prior score_approvals / snapshots for this script revision
            _invalidate_script_approvals_conn(
                conn, centre_id=scope.centre_id, script_revision_id=srev_id, now=now
            )

            q_scores_dict = {k: v.to_dict() for k, v in score_draft.question_scores.items()}
            c_scores_dict = {
                d.criterion_id: {
                    "criterion_id": d.criterion_id,
                    "question_id": d.question_id,
                    "awarded_half_marks": int(d.awarded_half_marks or 0),
                    "max_half_marks": d.max_half_marks,
                    "method": d.method,
                    "rationale": d.rationale,
                }
                for d in drafts
            }

            conn.execute(
                text(
                    "INSERT INTO score_approvals "
                    "(approval_id, centre_id, script_revision_id, score_revision, total_half_marks, valid, approved_by) "
                    "VALUES (:aid, :cid, :srid, :srev, :tot, TRUE, :actor)"
                ),
                {
                    "aid": approval_id,
                    "cid": scope.centre_id,
                    "srid": srev_id,
                    "srev": score_revision,
                    "tot": score_draft.total_half_marks,
                    "actor": tutor_id,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO score_snapshots "
                    "(score_revision, centre_id, batch_id, script_revision_id, rubric_revision_id, version, "
                    "is_current, total_half_marks, max_half_marks, question_scores_json, criterion_scores_json, "
                    "rubric_snapshot_json, approved_by, approval_id, valid) "
                    "VALUES (:srev, :cid, :bid, :srid, :rrid, :ver, TRUE, :tot, :mx, CAST(:qs AS jsonb), "
                    "CAST(:cs AS jsonb), CAST(:rs AS jsonb), :actor, :aid, TRUE)"
                ),
                {
                    "srev": score_revision,
                    "cid": scope.centre_id,
                    "bid": resolved_batch_id,
                    "srid": srev_id,
                    "rrid": rrid,
                    "ver": next_ver,
                    "tot": score_draft.total_half_marks,
                    "mx": score_draft.max_half_marks,
                    "qs": json.dumps(q_scores_dict),
                    "cs": json.dumps(c_scores_dict),
                    "rs": json.dumps(active_rubric.to_dict()),
                    "actor": tutor_id,
                    "aid": approval_id,
                },
            )
            for d in drafts:
                conn.execute(
                    text(
                        "INSERT INTO criterion_decisions "
                        "(criterion_decision_id, centre_id, script_revision_id, score_revision, "
                        "question_id, criterion_id, awarded_half_marks, max_half_marks, actor_id, reason) "
                        "VALUES (:cdid, :cid, :srid, :srev, :qid, :crid, :aw, :mx, :actor, :rsn)"
                    ),
                    {
                        "cdid": f"cd_{uuid.uuid4().hex[:14]}",
                        "cid": scope.centre_id,
                        "srid": srev_id,
                        "srev": score_revision,
                        "qid": d.question_id,
                        "crid": d.criterion_id,
                        "aw": int(d.awarded_half_marks or 0),
                        "mx": d.max_half_marks,
                        "actor": tutor_id,
                        "rsn": "Approved in locked score revision",
                    },
                )
            conn.execute(
                text(
                    "UPDATE script_revisions SET state = :st WHERE centre_id = :cid AND script_revision_id = :srid"
                ),
                {"st": ScriptRevisionState.APPROVED.value, "cid": scope.centre_id, "srid": srev_id},
            )
            conn.execute(
                text(
                    "INSERT INTO audit_entries "
                    "(audit_id, centre_id, actor_id, entity_type, entity_id, action, details_json) "
                    "VALUES (:aid, :cid, :actor, 'score_snapshot', :eid, 'lock_reviewed_scores', CAST(:det AS jsonb))"
                ),
                {
                    "aid": f"aud_{uuid.uuid4().hex[:16]}",
                    "cid": scope.centre_id,
                    "actor": tutor_id,
                    "eid": score_revision,
                    "det": json.dumps(
                        {
                            "script_revision_id": srev_id,
                            "rubric_revision_id": rrid,
                            "total_half_marks": score_draft.total_half_marks,
                            "max_half_marks": score_draft.max_half_marks,
                            "approval_id": approval_id,
                        }
                    ),
                },
            )

            approved_list.append(
                ApprovedScore(
                    score_revision=score_revision,
                    approval_id=approval_id,
                    script_revision_id=srev_id,
                    script_id=str(sr_row["script_id"]),
                    rubric_revision_id=rrid,
                    version=next_ver,
                    total_half_marks=score_draft.total_half_marks,
                    max_half_marks=score_draft.max_half_marks,
                    question_scores=q_scores_dict,
                    criterion_scores=c_scores_dict,
                    approved_by=tutor_id,
                )
            )

    return ApprovedScoreSet(
        batch_id=resolved_batch_id,
        centre_id=scope.centre_id,
        approved_by=tutor_id,
        approved_scores=tuple(approved_list),
    )


# 4. plan_feedback
def plan_feedback(
    scores: ApprovedScore | Mapping[str, Any],
    evidence: Mapping[str, AnswerEvidence | Mapping[str, Any]],
    book_index: IndexRevision | None = None,
    *,
    rubric: RubricDraft | None = None,
    exam: ExamDraft | None = None,
) -> FeedbackPlan:
    """Build feedback plan strictly from approved deductions, distinguishing slips from conceptual gaps."""
    if isinstance(scores, ApprovedScore):
        srev_id = scores.script_revision_id
        sid = scores.script_id
        score_rev = scores.score_revision
        rrid = scores.rubric_revision_id
        total_hm = scores.total_half_marks
        max_hm = scores.max_half_marks
        q_scores = scores.question_scores
        c_scores = scores.criterion_scores
    else:
        srev_id = str(scores["script_revision_id"])
        sid = str(scores.get("script_id", ""))
        score_rev = str(scores["score_revision"])
        rrid = str(scores.get("rubric_revision_id", ""))
        total_hm = int(scores["total_half_marks"])
        max_hm = int(scores["max_half_marks"])
        q_scores = dict(scores["question_scores"])
        c_scores = dict(scores.get("criterion_scores", {}))

    q_rubric_map = {q.question_id: q for q in rubric.questions} if rubric is not None else {}
    q_exam_map = {q.question_id: q for q in exam.questions} if exam is not None else {}

    question_marks: dict[str, int] = {}
    items: list[FeedbackPlanItem] = []

    for qid, qmeta in sorted(q_scores.items()):
        aw = int(qmeta["awarded_half_marks"])
        mx = int(qmeta["max_half_marks"])
        question_marks[qid] = aw
        if aw >= mx:
            continue

        ev_raw = evidence.get(qid)
        if isinstance(ev_raw, AnswerEvidence):
            ev_status = ev_raw.status
            raw_text = ev_raw.raw_ocr_text
            flags = ev_raw.uncertainty_flags
        elif isinstance(ev_raw, Mapping):
            ev_status = str(ev_raw.get("status", "matched"))
            raw_text = str(ev_raw.get("raw_ocr_text", ev_raw.get("text", "")))
            flags = tuple(str(f) for f in ev_raw.get("uncertainty_flags", ()))
        else:
            ev_status = "missing"
            raw_text = ""
            flags = ()

        unreadable = (
            "?" in raw_text
            or "[unclear]" in raw_text.lower()
            or "[illegible]" in raw_text.lower()
            or any("unreadable" in f.lower() or "unclear" in f.lower() for f in flags)
        )
        deducted = mx - aw

        deducted_criteria: list[dict[str, Any]] = []
        for cid, cmeta in sorted(c_scores.items()):
            if str(cmeta.get("question_id")) != qid:
                continue
            c_aw = int(cmeta.get("awarded_half_marks", 0))
            c_mx = int(cmeta.get("max_half_marks", 0))
            if c_aw < c_mx:
                crit_def = (
                    next((c for c in q_rubric_map[qid].criteria if c.criterion_id == cid), None)
                    if qid in q_rubric_map
                    else None
                )
                deducted_criteria.append(
                    {
                        "criterion_id": cid,
                        "description": crit_def.description if crit_def else cid,
                        "awarded_half_marks": c_aw,
                        "max_half_marks": c_mx,
                        "method": cmeta.get("method", ""),
                    }
                )

        if unreadable and ev_status != "confirmed_blank":
            items.append(
                FeedbackPlanItem(
                    question_id=qid,
                    awarded_half_marks=aw,
                    max_half_marks=mx,
                    deducted_half_marks=deducted,
                    issue_kind="unreadable_pending",
                    diagnosis_pending=True,
                    pending_reason="Mark-changing evidence marked unreadable/unclear; diagnosis withheld pending clarity",
                    student_text_excerpt=raw_text[:200],
                    omitted_or_deducted_criteria=tuple(deducted_criteria),
                    proposed_citation=None,
                )
            )
            continue

        # Distinguish an observed slip (minor numerical/unit/arithmetic deduction with partial marks)
        # from a demonstrated conceptual gap (zero marks or core relationship omitted).
        is_slip = aw > 0 and deducted <= max(1, mx // 3)
        issue_kind = "slip" if is_slip else "conceptual_gap"

        proposed_ref: ProposedRef | None = None
        if book_index is not None:
            q_prompt = q_exam_map[qid].prompt if qid in q_exam_map else qid
            crit_desc = " ".join(c["description"] for c in deducted_criteria)
            sources = retrieve_revision_sources(
                book_index,
                crit_desc or q_prompt,
                q_prompt,
                top_k=1,
                min_score=0.2,
            )
            if sources:
                src = sources[0]
                proposed_ref = ProposedRef(
                    edition=book_index.edition,
                    section_id=src.section_id,
                    excerpt=src.excerpt,
                    pdf_page=src.pdf_page_start,
                    printed_page=src.printed_page_start,
                )

        items.append(
            FeedbackPlanItem(
                question_id=qid,
                awarded_half_marks=aw,
                max_half_marks=mx,
                deducted_half_marks=deducted,
                issue_kind=issue_kind,
                diagnosis_pending=False,
                pending_reason=None,
                student_text_excerpt=raw_text[:200],
                omitted_or_deducted_criteria=tuple(deducted_criteria),
                proposed_citation=proposed_ref,
            )
        )

    return FeedbackPlan(
        script_revision_id=srev_id,
        script_id=sid,
        score_revision=score_rev,
        rubric_revision_id=rrid,
        total_half_marks=total_hm,
        max_half_marks=max_hm,
        question_marks=question_marks,
        items=tuple(items),
        edition=book_index.edition if book_index is not None else None,
        index_revision_id=book_index.index_revision_id if book_index is not None else None,
    )


# 5. render_feedback
def render_feedback(
    plan: FeedbackPlan,
    provider: ProviderAdapter | None = None,
    *,
    scope: Scope | None = None,
    policy: GatewayPolicy | None = None,
    db: DatabaseService | None = None,
    storage: PrivateBlobStorage | None = None,
    mode: ExecutionMode = ExecutionMode.DRY_RUN,
    book_index: IndexRevision | None = None,
) -> FeedbackDraft:
    """Prefer rubric templates, attach verified same-edition citations, keep unreadable items pending, and gate paid rewrites."""
    rendered_items: list[FeedbackDraftItem] = []
    has_pending = False

    for item in plan.items:
        if item.diagnosis_pending:
            has_pending = True
            rendered_items.append(
                FeedbackDraftItem(
                    question_id=item.question_id,
                    issue_kind="unreadable_pending",
                    diagnosis_pending=True,
                    awarded_half_marks=item.awarded_half_marks,
                    max_half_marks=item.max_half_marks,
                    what_student_wrote="[Unreadable or unclear script excerpt]",
                    earned_and_lost=(
                        f"Approved score: {item.awarded_half_marks}/{item.max_half_marks} half-marks "
                        "(diagnosis withheld pending readable evidence)."
                    ),
                    practical_correction="Submit or inspect a clear scan before issuing concept diagnosis.",
                    pending_reason=item.pending_reason,
                    citation=None,
                )
            )
            continue

        wrote_desc = (
            f"Student response excerpt: \"{item.student_text_excerpt}\""
            if item.student_text_excerpt.strip()
            else "No matching response was recorded for this question (blank/omitted)."
        )
        missing_names = ", ".join(c["description"] for c in item.omitted_or_deducted_criteria) or "rubric criteria"
        label = "minor execution slip" if item.issue_kind == "slip" else "conceptual gap"
        earned_lost = (
            f"Earned {item.awarded_half_marks}/{item.max_half_marks} half-marks; "
            f"lost {item.deducted_half_marks} half-marks ({label}) on: {missing_names}."
        )
        correction = (
            f"Review units, signs, and substitution steps for: {missing_names}."
            if item.issue_kind == "slip"
            else f"Re-study and practice the core requirement: {missing_names}."
        )

        verified_cit: VerifiedRef | None = None
        if book_index is not None and item.proposed_citation is not None:
            ver = verify_book_reference(book_index, item.proposed_citation)
            if isinstance(ver, VerifiedRef):
                verified_cit = ver

        rendered_items.append(
            FeedbackDraftItem(
                question_id=item.question_id,
                issue_kind=item.issue_kind,
                diagnosis_pending=False,
                awarded_half_marks=item.awarded_half_marks,
                max_half_marks=item.max_half_marks,
                what_student_wrote=wrote_desc,
                earned_and_lost=earned_lost,
                practical_correction=correction,
                pending_reason=None,
                citation=verified_cit,
            )
        )

    summary_note = (
        f"Approved score: {plan.total_half_marks / 2:.1f} / {plan.max_half_marks / 2:.1f} marks "
        f"({plan.total_half_marks}/{plan.max_half_marks} half-marks)."
    )
    source_mode = "template"

    if (
        provider is not None
        and scope is not None
        and policy is not None
        and db is not None
        and storage is not None
        and mode != ExecutionMode.DRY_RUN
        and rendered_items
    ):
        req = ProviderRequest(
            stage="feedback:rewrite",
            request_claim=f"feedback_rewrite:{policy.run_id}:{plan.script_revision_id}:{plan.score_revision}",
            input_hashes={
                "score_revision": hashlib.sha256(plan.score_revision.encode("utf-8")).hexdigest(),
                "items_sha256": hashlib.sha256(
                    json.dumps([i.to_dict() for i in rendered_items], sort_keys=True).encode("utf-8")
                ).hexdigest(),
            },
            preprocessing_revision="fb-v1",
            provider_alias=provider.alias,
            model_name=policy.rate_card.model_name,
            prompt_revision="feedback-rewrite-v1",
            schema_revision="feedback-rewrite-schema-v1",
            payload={
                "total_half_marks": plan.total_half_marks,
                "max_half_marks": plan.max_half_marks,
                "summary_note": summary_note,
                "items": [i.to_dict() for i in rendered_items if not i.diagnosis_pending],
            },
            rubric_revision=plan.rubric_revision_id,
            script_id=plan.script_id or None,
            input_tokens_bound=800,
            output_tokens_bound=500,
            image_count_bound=0,
        )
        gw = run_provider_call(
            scope,
            req,
            mode,
            db=db,
            storage=storage,
            adapter=provider,
            policy=policy,
        )
        if gw.response_payload is not None and gw.status in {"cache_hit", "succeeded"}:
            if isinstance(gw.response_payload.get("summary_note"), str) and gw.response_payload["summary_note"].strip():
                summary_note = gw.response_payload["summary_note"].strip()
            source_mode = "gateway_rewrite"

    return FeedbackDraft(
        script_revision_id=plan.script_revision_id,
        script_id=plan.script_id,
        score_revision=plan.score_revision,
        total_half_marks=plan.total_half_marks,
        max_half_marks=plan.max_half_marks,
        question_marks=dict(plan.question_marks),
        summary_note=summary_note,
        items=tuple(rendered_items),
        source_mode=source_mode,
        has_unreadable_pending=has_pending,
    )


# 6. validate_feedback
def validate_feedback(
    draft: FeedbackDraft,
    score_set: ApprovedScore | Mapping[str, Any],
    index: IndexRevision | None = None,
) -> ValidatedFeedback:
    """Reject changed marks, unsupported diagnoses, diagnoses on unreadable pending items, and invalid citations."""
    issues: list[dict[str, Any]] = []

    if isinstance(score_set, ApprovedScore):
        exp_score_rev = score_set.score_revision
        exp_total = score_set.total_half_marks
        exp_max = score_set.max_half_marks
        exp_qscores = score_set.question_scores
    else:
        exp_score_rev = str(score_set["score_revision"])
        exp_total = int(score_set["total_half_marks"])
        exp_max = int(score_set["max_half_marks"])
        exp_qscores = dict(score_set.get("question_scores") or score_set["question_scores_json"])

    if draft.score_revision != exp_score_rev:
        issues.append({"code": "score_revision_mismatch", "message": f"Feedback pinned to '{draft.score_revision}', expected '{exp_score_rev}'"})
    if draft.total_half_marks != exp_total or draft.max_half_marks != exp_max:
        issues.append({"code": "changed_total_marks", "message": f"Feedback total {draft.total_half_marks}/{draft.max_half_marks} alters approved {exp_total}/{exp_max}"})

    for qid, qmeta in exp_qscores.items():
        exp_aw = int(qmeta["awarded_half_marks"])
        if qid in draft.question_marks and draft.question_marks[qid] != exp_aw:
            issues.append({"code": "changed_question_marks", "question_id": qid, "message": f"Question '{qid}' marks changed in feedback"})

    for item in draft.items:
        qmeta = exp_qscores.get(item.question_id)
        if qmeta is None:
            issues.append({"code": "unknown_question", "question_id": item.question_id, "message": f"Question '{item.question_id}' missing from approved score"})
            continue

        exp_aw = int(qmeta["awarded_half_marks"])
        exp_mx = int(qmeta["max_half_marks"])
        if item.awarded_half_marks != exp_aw or item.max_half_marks != exp_mx:
            issues.append({"code": "changed_item_marks", "question_id": item.question_id, "message": f"Item marks for '{item.question_id}' disagree with approved snapshot"})

        if item.diagnosis_pending:
            if item.issue_kind != "unreadable_pending" or item.citation is not None:
                issues.append({"code": "diagnosis_on_unreadable_evidence", "question_id": item.question_id, "message": "Unreadable pending item must not issue a diagnosis or citation"})
        else:
            if exp_aw >= exp_mx:
                issues.append({"code": "unsupported_deduction_diagnosis", "question_id": item.question_id, "message": f"Issued deduction feedback for full-mark question '{item.question_id}'"})
            if item.citation is not None and index is not None:
                ver = verify_book_reference(
                    index,
                    ProposedRef(
                        edition=item.citation.edition,
                        section_id=item.citation.section_id,
                        excerpt=item.citation.excerpt,
                        pdf_page=item.citation.pdf_page,
                        printed_page=item.citation.printed_page,
                    ),
                )
                if isinstance(ver, UnresolvedRef):
                    issues.append({"code": "invalid_citation", "question_id": item.question_id, "message": ver.reason})

    is_valid = len(issues) == 0
    return ValidatedFeedback(
        valid=is_valid,
        draft=draft,
        issues=tuple(issues),
        route_to_review=not is_valid,
    )


def save_feedback_draft_revision(
    db: DatabaseService,
    scope: Scope,
    validated: ValidatedFeedback,
) -> FeedbackRevision:
    """Persist initial or newly validated FeedbackDraft revision inside feedback_revisions."""
    draft = validated.draft
    with db.engine.begin() as conn:
        max_ver = conn.execute(
            text(
                "SELECT COALESCE(MAX(version), 0) FROM feedback_revisions "
                "WHERE centre_id = :cid AND script_revision_id = :srid AND score_revision = :srev"
            ),
            {"cid": scope.centre_id, "srid": draft.script_revision_id, "srev": draft.score_revision},
        ).scalar_one()
        next_ver = int(max_ver) + 1
        frev_id = f"frev_{draft.script_revision_id[-8:]}_v{next_ver}_{uuid.uuid4().hex[:6]}"
        val_status = "valid" if validated.valid else "invalid"

        conn.execute(
            text(
                "INSERT INTO feedback_revisions "
                "(feedback_revision_id, centre_id, script_revision_id, score_revision, version, valid, feedback_json) "
                "VALUES (:frid, :cid, :srid, :srev, :ver, TRUE, CAST(:fjson AS jsonb))"
            ),
            {
                "frid": frev_id,
                "cid": scope.centre_id,
                "srid": draft.script_revision_id,
                "srev": draft.score_revision,
                "ver": next_ver,
                "fjson": json.dumps(
                    {
                        **draft.to_dict(),
                        "validation_status": val_status,
                        "validation_issues": list(validated.issues),
                    }
                ),
            },
        )
    return FeedbackRevision(
        feedback_revision_id=frev_id,
        script_revision_id=draft.script_revision_id,
        score_revision=draft.score_revision,
        version=next_ver,
        valid=True,
        validation_status=val_status,
        draft=draft,
        issues=validated.issues,
    )


def _draft_from_feedback_json(raw: Mapping[str, Any]) -> FeedbackDraft:
    items = []
    for it in raw.get("items", []):
        cit_raw = it.get("citation")
        cit = (
            VerifiedRef(
                verified=bool(cit_raw.get("verified", True)),
                edition=str(cit_raw["edition"]),
                index_revision_id=str(cit_raw["index_revision_id"]),
                section_id=str(cit_raw["section_id"]),
                section_title=str(cit_raw.get("section_title", "")),
                pdf_page=int(cit_raw["pdf_page"]),
                printed_page=cit_raw.get("printed_page"),
                excerpt=str(cit_raw["excerpt"]),
            )
            if isinstance(cit_raw, Mapping)
            else None
        )
        items.append(
            FeedbackDraftItem(
                question_id=str(it["question_id"]),
                issue_kind=str(it["issue_kind"]),
                diagnosis_pending=bool(it.get("diagnosis_pending", False)),
                awarded_half_marks=int(it["awarded_half_marks"]),
                max_half_marks=int(it["max_half_marks"]),
                what_student_wrote=str(it.get("what_student_wrote", "")),
                earned_and_lost=str(it.get("earned_and_lost", "")),
                practical_correction=str(it.get("practical_correction", "")),
                pending_reason=it.get("pending_reason"),
                citation=cit,
            )
        )
    return FeedbackDraft(
        script_revision_id=str(raw["script_revision_id"]),
        script_id=str(raw.get("script_id", "")),
        score_revision=str(raw["score_revision"]),
        total_half_marks=int(raw["total_half_marks"]),
        max_half_marks=int(raw["max_half_marks"]),
        question_marks={str(k): int(v) for k, v in dict(raw.get("question_marks", {})).items()},
        summary_note=str(raw.get("summary_note", "")),
        items=tuple(items),
        source_mode=str(raw.get("source_mode", "template")),
        has_unreadable_pending=bool(raw.get("has_unreadable_pending", False)),
    )


# 7. apply_feedback_edit
def apply_feedback_edit(
    scope: Scope,
    script_revision: str,
    feedback_revision: str,
    edit: Mapping[str, Any],
    tutor: str,
    *,
    db: DatabaseService,
    score_set: ApprovedScore | Mapping[str, Any] | None = None,
    index: IndexRevision | None = None,
) -> FeedbackRevision:
    """Record a new feedback revision pinned to the exact score_revision, invalidate prior feedback approvals, and revalidate."""
    _require_approval_role(scope, "edit feedback")
    tutor_id = tutor.strip()
    if not tutor_id:
        raise InvalidInputError("Tutor actor ID is required for feedback edits")

    now = datetime.now(timezone.utc)

    with db.engine.begin() as conn:
        fr_row = conn.execute(
            text(
                "SELECT feedback_revision_id, centre_id, script_revision_id, score_revision, version, valid, feedback_json "
                "FROM feedback_revisions WHERE feedback_revision_id = :frid FOR UPDATE"
            ),
            {"frid": feedback_revision},
        ).mappings().first()
        if fr_row is None:
            raise InvalidInputError(f"Unknown feedback_revision_id '{feedback_revision}'")
        if str(fr_row["centre_id"]) != scope.centre_id:
            raise Denied("Cannot edit feedback belonging to another centre")
        if str(fr_row["script_revision_id"]) != script_revision:
            raise InvalidInputError("feedback_revision does not match script_revision")
        if not bool(fr_row["valid"]):
            raise ConflictError(f"Feedback revision '{feedback_revision}' is already superseded or invalidated")

        score_rev = str(fr_row["score_revision"])
        base_draft = _draft_from_feedback_json(fr_row["feedback_json"])

        if score_set is None:
            ss_row = conn.execute(
                text(
                    "SELECT score_revision, total_half_marks, max_half_marks, question_scores_json, valid "
                    "FROM score_snapshots WHERE centre_id = :cid AND score_revision = :srev"
                ),
                {"cid": scope.centre_id, "srev": score_rev},
            ).mappings().first()
            if ss_row is None or not bool(ss_row["valid"]):
                raise ConflictError(f"Pinned score_revision '{score_rev}' is invalid or missing")
            score_set = {
                "score_revision": ss_row["score_revision"],
                "total_half_marks": ss_row["total_half_marks"],
                "max_half_marks": ss_row["max_half_marks"],
                "question_scores": dict(ss_row["question_scores_json"]),
            }

        if "total_half_marks" in edit or "question_marks" in edit:
            raise InvalidInputError("Feedback edit cannot alter approved marks")

        summary_note = str(edit.get("summary_note") or base_draft.summary_note)
        item_edits: dict[str, Mapping[str, Any]] = {
            str(k): v for k, v in dict(edit.get("items", {})).items() if isinstance(v, Mapping)
        }
        updated_items: list[FeedbackDraftItem] = []
        for it in base_draft.items:
            patch = item_edits.get(it.question_id)
            if patch is None:
                updated_items.append(it)
                continue
            if "awarded_half_marks" in patch and int(patch["awarded_half_marks"]) != it.awarded_half_marks:
                raise InvalidInputError(f"Feedback edit cannot change awarded_half_marks for '{it.question_id}'")
            updated_items.append(
                FeedbackDraftItem(
                    question_id=it.question_id,
                    issue_kind=str(patch.get("issue_kind") or it.issue_kind),
                    diagnosis_pending=it.diagnosis_pending,
                    awarded_half_marks=it.awarded_half_marks,
                    max_half_marks=it.max_half_marks,
                    what_student_wrote=str(patch.get("what_student_wrote") or it.what_student_wrote),
                    earned_and_lost=str(patch.get("earned_and_lost") or it.earned_and_lost),
                    practical_correction=str(patch.get("practical_correction") or it.practical_correction),
                    pending_reason=it.pending_reason,
                    citation=it.citation,
                )
            )

        edited_draft = FeedbackDraft(
            script_revision_id=base_draft.script_revision_id,
            script_id=base_draft.script_id,
            score_revision=score_rev,
            total_half_marks=base_draft.total_half_marks,
            max_half_marks=base_draft.max_half_marks,
            question_marks=base_draft.question_marks,
            summary_note=summary_note,
            items=tuple(updated_items),
            source_mode="tutor_edited",
            has_unreadable_pending=base_draft.has_unreadable_pending,
        )
        validated = validate_feedback(edited_draft, score_set, index=index)
        val_status = "valid" if validated.valid else "invalid"

        # Mark old feedback revision superseded and invalidate any prior feedback approvals
        conn.execute(
            text(
                "UPDATE feedback_revisions SET valid = FALSE, invalidated_at = :now "
                "WHERE centre_id = :cid AND feedback_revision_id = :frid"
            ),
            {"now": now, "cid": scope.centre_id, "frid": feedback_revision},
        )
        conn.execute(
            text(
                "UPDATE feedback_approvals SET valid = FALSE, invalidated_at = :now "
                "WHERE centre_id = :cid AND script_revision_id = :srid AND valid = TRUE"
            ),
            {"now": now, "cid": scope.centre_id, "srid": script_revision},
        )

        max_ver = conn.execute(
            text(
                "SELECT COALESCE(MAX(version), 0) FROM feedback_revisions "
                "WHERE centre_id = :cid AND script_revision_id = :srid AND score_revision = :srev"
            ),
            {"cid": scope.centre_id, "srid": script_revision, "srev": score_rev},
        ).scalar_one()
        next_ver = int(max_ver) + 1
        new_frev_id = f"frev_{script_revision[-8:]}_v{next_ver}_{uuid.uuid4().hex[:6]}"

        conn.execute(
            text(
                "INSERT INTO feedback_revisions "
                "(feedback_revision_id, centre_id, script_revision_id, score_revision, version, valid, feedback_json) "
                "VALUES (:frid, :cid, :srid, :srev, :ver, TRUE, CAST(:fjson AS jsonb))"
            ),
            {
                "frid": new_frev_id,
                "cid": scope.centre_id,
                "srid": script_revision,
                "srev": score_rev,
                "ver": next_ver,
                "fjson": json.dumps(
                    {
                        **edited_draft.to_dict(),
                        "edited_by": tutor_id,
                        "prior_feedback_revision_id": feedback_revision,
                        "validation_status": val_status,
                        "validation_issues": list(validated.issues),
                    }
                ),
            },
        )
        conn.execute(
            text(
                "INSERT INTO audit_entries "
                "(audit_id, centre_id, actor_id, entity_type, entity_id, action, details_json) "
                "VALUES (:aid, :cid, :actor, 'feedback_revision', :eid, 'apply_feedback_edit', CAST(:det AS jsonb))"
            ),
            {
                "aid": f"aud_{uuid.uuid4().hex[:16]}",
                "cid": scope.centre_id,
                "actor": tutor_id,
                "eid": new_frev_id,
                "det": json.dumps(
                    {
                        "script_revision_id": script_revision,
                        "score_revision": score_rev,
                        "prior_feedback_revision_id": feedback_revision,
                        "version": next_ver,
                        "validation_status": val_status,
                    }
                ),
            },
        )

    return FeedbackRevision(
        feedback_revision_id=new_frev_id,
        script_revision_id=script_revision,
        score_revision=score_rev,
        version=next_ver,
        valid=True,
        validation_status=val_status,
        draft=edited_draft,
        issues=validated.issues,
    )


# 8. approve_feedback
def approve_feedback(
    scope: Scope,
    script_revision: str,
    score_revision: str,
    feedback_revision: str,
    tutor: str,
    *,
    db: DatabaseService,
) -> FeedbackApproval:
    """Require tutor approval bound to exact valid score and feedback revisions; reject stale approvals."""
    _require_approval_role(scope, "approve feedback")
    tutor_id = tutor.strip()
    if not tutor_id:
        raise InvalidInputError("Tutor actor ID is required to approve feedback")

    approval_id = f"fapp_{uuid.uuid4().hex[:16]}"
    now = datetime.now(timezone.utc)

    with db.engine.begin() as conn:
        sr_row = conn.execute(
            text(
                "SELECT centre_id, is_current, state, blocks_release "
                "FROM script_revisions WHERE script_revision_id = :srid FOR UPDATE"
            ),
            {"srid": script_revision},
        ).mappings().first()
        if sr_row is None:
            raise InvalidInputError(f"Unknown script_revision_id '{script_revision}'")
        if str(sr_row["centre_id"]) != scope.centre_id:
            raise Denied("Cannot approve feedback belonging to another centre")
        if not bool(sr_row["is_current"]) or bool(sr_row["blocks_release"]):
            raise ConflictError(f"Script revision '{script_revision}' is superseded or blocked")
        if str(sr_row["state"]) != ScriptRevisionState.APPROVED.value:
            raise ConflictError(
                f"Script revision '{script_revision}' must have approved scores before feedback approval (state={sr_row['state']})"
            )

        ss_row = conn.execute(
            text(
                "SELECT score_revision, is_current, valid FROM score_snapshots "
                "WHERE centre_id = :cid AND script_revision_id = :srid AND score_revision = :srev"
            ),
            {"cid": scope.centre_id, "srid": script_revision, "srev": score_revision},
        ).mappings().first()
        if ss_row is None or not bool(ss_row["valid"]) or not bool(ss_row["is_current"]):
            raise ConflictError(f"Stale or invalidated score_revision '{score_revision}'")

        sa_valid = conn.execute(
            text(
                "SELECT COUNT(*) FROM score_approvals "
                "WHERE centre_id = :cid AND script_revision_id = :srid AND score_revision = :srev AND valid = TRUE"
            ),
            {"cid": scope.centre_id, "srid": script_revision, "srev": score_revision},
        ).scalar_one()
        if int(sa_valid) == 0:
            raise ConflictError(f"Score approval for '{score_revision}' has been invalidated")

        fr_row = conn.execute(
            text(
                "SELECT feedback_revision_id, score_revision, version, valid, feedback_json "
                "FROM feedback_revisions "
                "WHERE centre_id = :cid AND script_revision_id = :srid AND feedback_revision_id = :frid"
            ),
            {"cid": scope.centre_id, "srid": script_revision, "frid": feedback_revision},
        ).mappings().first()
        if fr_row is None:
            raise InvalidInputError(f"Unknown feedback_revision_id '{feedback_revision}'")
        if not bool(fr_row["valid"]):
            raise ConflictError(f"Stale or invalidated feedback_revision '{feedback_revision}'")
        if str(fr_row["score_revision"]) != score_revision:
            raise ConflictError(
                f"Feedback revision '{feedback_revision}' is pinned to '{fr_row['score_revision']}', not '{score_revision}'"
            )
        fjson = dict(fr_row["feedback_json"] or {})
        if str(fjson.get("validation_status", "valid")) != "valid":
            raise InvalidInputError(f"Feedback revision '{feedback_revision}' failed validation and cannot be approved")

        # Reject if a newer valid feedback version exists for this score_revision
        latest_ver = conn.execute(
            text(
                "SELECT MAX(version) FROM feedback_revisions "
                "WHERE centre_id = :cid AND script_revision_id = :srid AND score_revision = :srev AND valid = TRUE"
            ),
            {"cid": scope.centre_id, "srid": script_revision, "srev": score_revision},
        ).scalar_one()
        fb_ver = int(fr_row["version"])
        if latest_ver is not None and fb_ver != int(latest_ver):
            raise ConflictError(
                f"Stale feedback revision '{feedback_revision}' (v{fb_ver}); latest valid is v{latest_ver}"
            )

        # Supersede any previous active feedback approval on this script_revision
        conn.execute(
            text(
                "UPDATE feedback_approvals SET valid = FALSE, invalidated_at = :now "
                "WHERE centre_id = :cid AND script_revision_id = :srid AND valid = TRUE"
            ),
            {"now": now, "cid": scope.centre_id, "srid": script_revision},
        )
        conn.execute(
            text(
                "INSERT INTO feedback_approvals "
                "(approval_id, centre_id, script_revision_id, score_revision, feedback_revision_id, valid, approved_by) "
                "VALUES (:aid, :cid, :srid, :srev, :frid, TRUE, :actor)"
            ),
            {
                "aid": approval_id,
                "cid": scope.centre_id,
                "srid": script_revision,
                "srev": score_revision,
                "frid": feedback_revision,
                "actor": tutor_id,
            },
        )
        conn.execute(
            text(
                "INSERT INTO audit_entries "
                "(audit_id, centre_id, actor_id, entity_type, entity_id, action, details_json) "
                "VALUES (:aid, :cid, :actor, 'feedback_approval', :eid, 'approve_feedback', CAST(:det AS jsonb))"
            ),
            {
                "aid": f"aud_{uuid.uuid4().hex[:16]}",
                "cid": scope.centre_id,
                "actor": tutor_id,
                "eid": approval_id,
                "det": json.dumps(
                    {
                        "script_revision_id": script_revision,
                        "score_revision": score_revision,
                        "feedback_revision_id": feedback_revision,
                        "feedback_version": fb_ver,
                    }
                ),
            },
        )

    return FeedbackApproval(
        approval_id=approval_id,
        script_revision_id=script_revision,
        score_revision=score_revision,
        feedback_revision_id=feedback_revision,
        feedback_version=fb_ver,
        approved_by=tutor_id,
        valid=True,
    )
