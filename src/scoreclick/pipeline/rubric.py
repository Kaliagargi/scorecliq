"""Stage 03 · rubric approval: criteria drafting, tutor edits, validation, and approval."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import text

from scoreclick.core.auth import Scope
from scoreclick.core.domain import (
    APPROVAL_AND_RELEASE_ROLES,
    DEFAULT_EXAM_MAX_HALF_MARKS,
    ExamRevisionState,
)
from scoreclick.core.errors import ConflictError, Denied, InvalidInputError
from scoreclick.db.engine import DatabaseService
from scoreclick.pipeline.exam_intake import ExamDraft, KeyEntry, KeyMapping
from scoreclick.storage.blobs import PrivateBlobStorage

VALID_POLICIES = frozenset({"not_applicable", "required_half_mark", "mandatory", "advisory"})
VALID_FOLLOW_THROUGH_POLICIES = frozenset({"none", "method_only", "explicit_criteria"})

_UNIT_CUE_RE = re.compile(
    r"\b(calculate|find|determine|ohm|volt|ampere|watt|joule|newton|kg|m/s|cm|mm|unit|si\s+unit)\b",
    re.IGNORECASE,
)
_EQUATION_CUE_RE = re.compile(
    r"\b(equation|reaction|balance|electrolysis|chlor-alkali|precipitate|oxidation|reduction)\b|->|=",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class Criterion:
    """Single criterion-level marking point in integer half-mark units."""

    criterion_id: str
    question_id: str
    part_id: str | None
    description: str
    awarded_half_marks: int
    accepted_phrases: tuple[str, ...] = ()
    equivalent_meanings: tuple[str, ...] = ()
    required_relationships: tuple[str, ...] = ()
    omission_feedback: str = ""
    source_references: tuple[dict[str, Any], ...] = ()
    alternative_group_id: str | None = None
    follow_through_from: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "criterion_id": self.criterion_id,
            "question_id": self.question_id,
            "part_id": self.part_id,
            "description": self.description,
            "awarded_half_marks": self.awarded_half_marks,
            "accepted_phrases": list(self.accepted_phrases),
            "equivalent_meanings": list(self.equivalent_meanings),
            "required_relationships": list(self.required_relationships),
            "omission_feedback": self.omission_feedback,
            "source_references": list(self.source_references),
            "alternative_group_id": self.alternative_group_id,
            "follow_through_from": self.follow_through_from,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Criterion:
        return cls(
            criterion_id=str(raw["criterion_id"]),
            question_id=str(raw["question_id"]),
            part_id=raw.get("part_id"),
            description=str(raw.get("description", "")),
            awarded_half_marks=int(raw["awarded_half_marks"]),
            accepted_phrases=tuple(str(x) for x in raw.get("accepted_phrases", [])),
            equivalent_meanings=tuple(str(x) for x in raw.get("equivalent_meanings", [])),
            required_relationships=tuple(str(x) for x in raw.get("required_relationships", [])),
            omission_feedback=str(raw.get("omission_feedback", "")),
            source_references=tuple(dict(x) for x in raw.get("source_references", [])),
            alternative_group_id=raw.get("alternative_group_id"),
            follow_through_from=raw.get("follow_through_from"),
        )


@dataclass(frozen=True, slots=True)
class QuestionRubric:
    """Criteria and policies for a single question (or one OR option)."""

    question_id: str
    max_half_marks: int
    choice_group_id: str | None = None
    option_label: str | None = None
    part_maxima: dict[str, int] = field(default_factory=dict)
    criteria: tuple[Criterion, ...] = ()
    unit_policy: str = "not_applicable"
    state_symbol_policy: str = "not_applicable"
    follow_through_policy: str = "none"
    alternatives: tuple[str, ...] = ()
    assumptions: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "question_id": self.question_id,
            "max_half_marks": self.max_half_marks,
            "choice_group_id": self.choice_group_id,
            "option_label": self.option_label,
            "part_maxima": dict(self.part_maxima),
            "criteria": [c.to_dict() for c in self.criteria],
            "unit_policy": self.unit_policy,
            "state_symbol_policy": self.state_symbol_policy,
            "follow_through_policy": self.follow_through_policy,
            "alternatives": list(self.alternatives),
            "assumptions": list(self.assumptions),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> QuestionRubric:
        return cls(
            question_id=str(raw["question_id"]),
            max_half_marks=int(raw["max_half_marks"]),
            choice_group_id=raw.get("choice_group_id"),
            option_label=raw.get("option_label"),
            part_maxima={str(k): int(v) for k, v in raw.get("part_maxima", {}).items()},
            criteria=tuple(Criterion.from_dict(c) for c in raw.get("criteria", [])),
            unit_policy=str(raw.get("unit_policy", "not_applicable")),
            state_symbol_policy=str(raw.get("state_symbol_policy", "not_applicable")),
            follow_through_policy=str(raw.get("follow_through_policy", "none")),
            alternatives=tuple(str(x) for x in raw.get("alternatives", [])),
            assumptions=tuple(str(x) for x in raw.get("assumptions", [])),
        )


@dataclass(frozen=True, slots=True)
class RubricOpenIssue:
    """Explicit assumption or ambiguity requiring tutor resolution before approval."""

    issue_id: str
    question_id: str
    category: str
    description: str
    proposed_assumption: str
    resolved: bool = False
    resolution: str | None = None
    resolved_by: str | None = None
    resolved_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "issue_id": self.issue_id,
            "question_id": self.question_id,
            "category": self.category,
            "description": self.description,
            "proposed_assumption": self.proposed_assumption,
            "resolved": self.resolved,
            "resolution": self.resolution,
            "resolved_by": self.resolved_by,
            "resolved_at": self.resolved_at,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> RubricOpenIssue:
        return cls(
            issue_id=str(raw["issue_id"]),
            question_id=str(raw["question_id"]),
            category=str(raw["category"]),
            description=str(raw["description"]),
            proposed_assumption=str(raw.get("proposed_assumption", "")),
            resolved=bool(raw.get("resolved", False)),
            resolution=raw.get("resolution"),
            resolved_by=raw.get("resolved_by"),
            resolved_at=raw.get("resolved_at"),
        )


@dataclass(frozen=True, slots=True)
class RubricDraft:
    """Mutable-via-copy criterion draft awaiting tutor review and approval."""

    exam_id: str
    paper_document_id: str
    key_document_id: str
    questions: tuple[QuestionRubric, ...]
    open_issues: tuple[RubricOpenIssue, ...] = ()
    resolution_history: tuple[dict[str, Any], ...] = ()
    exam_revision_id: str | None = None
    expected_version: int = 0
    expected_total_half_marks: int = DEFAULT_EXAM_MAX_HALF_MARKS

    def to_dict(self) -> dict[str, Any]:
        return {
            "exam_id": self.exam_id,
            "exam_revision_id": self.exam_revision_id,
            "paper_document_id": self.paper_document_id,
            "key_document_id": self.key_document_id,
            "expected_version": self.expected_version,
            "expected_total_half_marks": self.expected_total_half_marks,
            "questions": [q.to_dict() for q in self.questions],
            "open_issues": [i.to_dict() for i in self.open_issues],
            "resolution_history": list(self.resolution_history),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> RubricDraft:
        return cls(
            exam_id=str(raw["exam_id"]),
            exam_revision_id=raw.get("exam_revision_id"),
            paper_document_id=str(raw["paper_document_id"]),
            key_document_id=str(raw["key_document_id"]),
            expected_version=int(raw.get("expected_version", 0)),
            expected_total_half_marks=int(
                raw.get("expected_total_half_marks", DEFAULT_EXAM_MAX_HALF_MARKS)
            ),
            questions=tuple(QuestionRubric.from_dict(q) for q in raw.get("questions", [])),
            open_issues=tuple(RubricOpenIssue.from_dict(i) for i in raw.get("open_issues", [])),
            resolution_history=tuple(dict(h) for h in raw.get("resolution_history", [])),
        )

    def to_review_template(self) -> dict[str, Any]:
        """Build the tutor-editable rubric-review.json template."""
        return {
            "exam_id": self.exam_id,
            "expected_version": self.expected_version,
            "resolved_issues": [
                {
                    "issue_id": item.issue_id,
                    "question_id": item.question_id,
                    "category": item.category,
                    "description": item.description,
                    "proposed_assumption": item.proposed_assumption,
                    "resolution": item.resolution or "",
                    "notes": "",
                }
                for item in self.open_issues
            ],
            "question_updates": {},
            "criterion_overrides": {},
        }


@dataclass(frozen=True, slots=True)
class RubricIssue:
    """Validation issue emitted by validate_rubric."""

    severity: str  # error | warning
    code: str
    message: str
    question_id: str | None = None
    criterion_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
            "question_id": self.question_id,
            "criterion_id": self.criterion_id,
        }


@dataclass(frozen=True, slots=True)
class RubricValidationReport:
    """Result of validating rubric capacities, policies, alternatives, and OR totals."""

    issues: tuple[RubricIssue, ...]
    question_totals: dict[str, int]
    min_path_half_marks: int
    max_path_half_marks: int
    criterion_count: int

    @property
    def has_errors(self) -> bool:
        return any(item.severity == "error" for item in self.issues)


@dataclass(frozen=True, slots=True)
class RubricRevision:
    """Committed immutable hash-addressed rubric revision."""

    rubric_revision_id: str
    centre_id: str
    exam_id: str
    exam_revision_id: str | None
    version: int
    state: str
    rubric_hash: str
    total_half_marks: int
    criterion_count: int
    approved_by: str
    approved_at: str
    blob_key: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "rubric_revision_id": self.rubric_revision_id,
            "centre_id": self.centre_id,
            "exam_id": self.exam_id,
            "exam_revision_id": self.exam_revision_id,
            "version": self.version,
            "state": self.state,
            "rubric_hash": self.rubric_hash,
            "total_half_marks": self.total_half_marks,
            "criterion_count": self.criterion_count,
            "approved_by": self.approved_by,
            "approved_at": self.approved_at,
            "blob_key": self.blob_key,
        }


def _split_value_points(answer_text: str, target_half_marks: int) -> list[tuple[str, int]]:
    """Split a key text into deterministic marking points summing to target_half_marks."""
    cleaned = answer_text.strip()
    if target_half_marks <= 0:
        return []
    if not cleaned:
        return [("Expected marking point (confirm against answer key)", target_half_marks)]

    raw_points = [p.strip() for p in re.split(r"\s*;\s*|\s*\|\s*", cleaned) if p.strip()]
    if len(raw_points) <= 1 or target_half_marks == 1:
        return [(cleaned, target_half_marks)]

    max_points = min(len(raw_points), target_half_marks)
    points = raw_points[:max_points]
    base, rem = divmod(target_half_marks, len(points))
    allocated: list[tuple[str, int]] = []
    for idx, pt in enumerate(points):
        units = base + (1 if idx < rem else 0)
        allocated.append((pt, units))
    return allocated


def _extract_phrases(text_val: str) -> tuple[str, ...]:
    tokens = [
        tok.strip()
        for tok in re.split(r"[,;/]+", text_val)
        if len(tok.strip()) >= 3
    ]
    return tuple(tokens[:5])


# 1. draft_criteria
def draft_criteria(
    exam_draft: ExamDraft,
    key_mapping: KeyMapping,
    *,
    exam_revision_id: str | None = None,
    expected_version: int = 0,
    expected_total_half_marks: int = DEFAULT_EXAM_MAX_HALF_MARKS,
) -> RubricDraft:
    """Propose weighted criteria, accepted phrases, omission feedback, and open assumptions."""
    by_q: dict[str, list[KeyEntry]] = {}
    by_part: dict[str, KeyEntry] = {}
    for entry in key_mapping.matched_entries:
        if entry.canonical_part_id:
            by_part[entry.canonical_part_id] = entry
        elif entry.canonical_question_id:
            by_q.setdefault(entry.canonical_question_id, []).append(entry)

    question_rubrics: list[QuestionRubric] = []
    open_issues: list[RubricOpenIssue] = []

    for q in exam_draft.questions:
        q_max = int(q.max_half_marks or 0)
        if q_max <= 0:
            raise InvalidInputError(
                f"Question '{q.question_id}' must have positive max_half_marks before drafting rubric"
            )

        criteria: list[Criterion] = []
        assumptions: list[str] = []
        alternatives: list[str] = []
        part_maxima: dict[str, int] = {}

        combined_text = q.prompt
        q_entries = by_q.get(q.question_id, [])
        if q_entries:
            combined_text = f"{combined_text} {' '.join(e.answer_text for e in q_entries)}"

        unit_policy = "advisory" if _UNIT_CUE_RE.search(combined_text) else "not_applicable"
        state_policy = "advisory" if _EQUATION_CUE_RE.search(combined_text) else "not_applicable"

        if q.parts:
            for part in q.parts:
                p_max = int(part.max_half_marks or 0)
                part_maxima[part.part_id] = p_max
                p_entry = by_part.get(part.part_id)
                source_refs: list[dict[str, Any]] = [r.to_dict() for r in part.source_regions]
                if p_entry is not None:
                    source_refs.append({"key_evidence": p_entry.evidence.to_dict()})
                    ans_text = p_entry.answer_text
                else:
                    ans_text = ""
                    open_issues.append(
                        RubricOpenIssue(
                            issue_id=f"ISS_{part.part_id}_MISSING_KEY",
                            question_id=q.question_id,
                            category="missing_key",
                            description=f"No matched answer-key entry for subpart '{part.part_id}'",
                            proposed_assumption=f"Award {p_max} half-marks based on tutor-supplied marking points",
                        )
                    )
                    assumptions.append(f"Missing answer-key entry for {part.part_id}")

                points = _split_value_points(ans_text, p_max)
                for idx, (pt_text, units) in enumerate(points, start=1):
                    cid = f"{part.part_id}.C{idx}"
                    criteria.append(
                        Criterion(
                            criterion_id=cid,
                            question_id=q.question_id,
                            part_id=part.part_id,
                            description=pt_text,
                            awarded_half_marks=units,
                            accepted_phrases=_extract_phrases(pt_text),
                            equivalent_meanings=(),
                            required_relationships=(),
                            omission_feedback=f"Missing or incomplete point for {part.part_id}: {pt_text}",
                            source_references=tuple(source_refs),
                        )
                    )
        else:
            source_refs = [r.to_dict() for r in q.source_regions]
            if q_entries:
                for ke in q_entries:
                    source_refs.append({"key_evidence": ke.evidence.to_dict()})
                ans_text = "; ".join(ke.answer_text for ke in q_entries if ke.answer_text).strip()
            else:
                ans_text = ""
                open_issues.append(
                    RubricOpenIssue(
                        issue_id=f"ISS_{q.question_id}_MISSING_KEY",
                        question_id=q.question_id,
                        category="missing_key",
                        description=f"No matched answer-key entry for '{q.question_id}'",
                        proposed_assumption=f"Award {q_max} half-marks based on tutor-supplied marking points",
                    )
                )
                assumptions.append(f"Missing answer-key entry for {q.question_id}")

            points = _split_value_points(ans_text, q_max)
            if len(points) == 1 and q_max >= 4 and q_entries:
                open_issues.append(
                    RubricOpenIssue(
                        issue_id=f"ISS_{q.question_id}_MARK_SPLIT",
                        question_id=q.question_id,
                        category="mark_split_assumption",
                        description=(
                            f"Question '{q.question_id}' ({q_max} half-marks) mapped to a single key block"
                        ),
                        proposed_assumption="Keep single criterion or split into step marks in review",
                    )
                )
                assumptions.append("Single-block mark split pending tutor confirmation")

            for idx, (pt_text, units) in enumerate(points, start=1):
                cid = f"{q.question_id}.C{idx}"
                criteria.append(
                    Criterion(
                        criterion_id=cid,
                        question_id=q.question_id,
                        part_id=None,
                        description=pt_text,
                        awarded_half_marks=units,
                        accepted_phrases=_extract_phrases(pt_text),
                        equivalent_meanings=(),
                        required_relationships=(),
                        omission_feedback=f"Missing or incomplete point for {q.question_id}: {pt_text}",
                        source_references=tuple(source_refs),
                    )
                )

        if unit_policy == "advisory" and q_max >= 4:
            open_issues.append(
                RubricOpenIssue(
                    issue_id=f"ISS_{q.question_id}_UNIT_POLICY",
                    question_id=q.question_id,
                    category="unit_policy",
                    description=f"Confirm unit penalty/credit policy for '{q.question_id}'",
                    proposed_assumption="Treat units as advisory unless tutor enables half-mark deduction",
                )
            )
            assumptions.append("Unit policy defaulted to advisory")

        if state_policy == "advisory":
            open_issues.append(
                RubricOpenIssue(
                    issue_id=f"ISS_{q.question_id}_STATE_SYMBOL",
                    question_id=q.question_id,
                    category="state_symbol_policy",
                    description=f"Confirm chemical state-symbol policy for '{q.question_id}'",
                    proposed_assumption="State symbols (s/l/g/aq) advisory unless explicitly scored",
                )
            )
            assumptions.append("State-symbol policy defaulted to advisory")

        question_rubrics.append(
            QuestionRubric(
                question_id=q.question_id,
                max_half_marks=q_max,
                choice_group_id=q.choice_group_id,
                option_label=q.option_label,
                part_maxima=part_maxima,
                criteria=tuple(criteria),
                unit_policy=unit_policy,
                state_symbol_policy=state_policy,
                follow_through_policy="none",
                alternatives=tuple(alternatives),
                assumptions=tuple(assumptions),
            )
        )

    return RubricDraft(
        exam_id=exam_draft.exam_id,
        exam_revision_id=exam_revision_id,
        paper_document_id=exam_draft.paper_document_id,
        key_document_id=key_mapping.key_document_id,
        expected_version=expected_version,
        expected_total_half_marks=expected_total_half_marks,
        questions=tuple(question_rubrics),
        open_issues=tuple(open_issues),
        resolution_history=(),
    )


# 2. apply_rubric_edits
def apply_rubric_edits(
    draft: RubricDraft,
    review_file: Path | dict[str, Any],
    tutor: str,
) -> RubricDraft:
    """Apply tutor resolutions/overrides, requiring explicit resolution of open issues."""
    tutor_id = tutor.strip()
    if not tutor_id:
        raise InvalidInputError("Tutor actor ID is required when applying rubric edits")

    if isinstance(review_file, Path):
        if not review_file.is_file():
            raise InvalidInputError(f"Rubric review file not found: {review_file}")
        try:
            review_data = json.loads(review_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise InvalidInputError(f"Invalid rubric review JSON: {type(exc).__name__}") from exc
    else:
        review_data = dict(review_file)

    if not isinstance(review_data, dict):
        raise InvalidInputError("Rubric review root must be a JSON object")

    now_iso = datetime.now(timezone.utc).isoformat()
    resolved_input = review_data.get("resolved_issues", [])
    resolved_map: dict[str, dict[str, Any]] = {}
    if isinstance(resolved_input, list):
        for entry in resolved_input:
            if isinstance(entry, dict) and entry.get("issue_id"):
                resolved_map[str(entry["issue_id"])] = entry
    elif isinstance(resolved_input, dict):
        for iid, entry in resolved_input.items():
            if isinstance(entry, dict):
                resolved_map[str(iid)] = entry
            elif isinstance(entry, str):
                resolved_map[str(iid)] = {"resolution": entry}

    new_history = list(draft.resolution_history)
    updated_issues: list[RubricOpenIssue] = []
    for issue in draft.open_issues:
        decision = resolved_map.get(issue.issue_id)
        if decision is not None and str(decision.get("resolution", "")).strip():
            res_text = str(decision["resolution"]).strip()
            updated_issues.append(
                RubricOpenIssue(
                    issue_id=issue.issue_id,
                    question_id=issue.question_id,
                    category=issue.category,
                    description=issue.description,
                    proposed_assumption=issue.proposed_assumption,
                    resolved=True,
                    resolution=res_text,
                    resolved_by=tutor_id,
                    resolved_at=now_iso,
                )
            )
            new_history.append(
                {
                    "issue_id": issue.issue_id,
                    "question_id": issue.question_id,
                    "resolution": res_text,
                    "notes": str(decision.get("notes", "")),
                    "resolved_by": tutor_id,
                    "resolved_at": now_iso,
                }
            )
        else:
            updated_issues.append(issue)

    q_updates = review_data.get("question_updates", {})
    c_overrides = review_data.get("criterion_overrides", {})

    updated_questions: list[QuestionRubric] = []
    for q in draft.questions:
        qup = q_updates.get(q.question_id, {}) if isinstance(q_updates, dict) else {}
        new_criteria_list: list[Criterion] = []
        if isinstance(qup, dict) and "criteria" in qup and isinstance(qup["criteria"], list):
            for raw_c in qup["criteria"]:
                new_criteria_list.append(Criterion.from_dict(raw_c))
        else:
            for c in q.criteria:
                ov = c_overrides.get(c.criterion_id, {}) if isinstance(c_overrides, dict) else {}
                if isinstance(ov, dict) and ov:
                    new_criteria_list.append(
                        Criterion(
                            criterion_id=c.criterion_id,
                            question_id=c.question_id,
                            part_id=ov.get("part_id", c.part_id),
                            description=str(ov.get("description", c.description)),
                            awarded_half_marks=int(ov.get("awarded_half_marks", c.awarded_half_marks)),
                            accepted_phrases=tuple(
                                str(x) for x in ov.get("accepted_phrases", c.accepted_phrases)
                            ),
                            equivalent_meanings=tuple(
                                str(x) for x in ov.get("equivalent_meanings", c.equivalent_meanings)
                            ),
                            required_relationships=tuple(
                                str(x) for x in ov.get("required_relationships", c.required_relationships)
                            ),
                            omission_feedback=str(ov.get("omission_feedback", c.omission_feedback)),
                            source_references=c.source_references,
                            alternative_group_id=ov.get("alternative_group_id", c.alternative_group_id),
                            follow_through_from=ov.get("follow_through_from", c.follow_through_from),
                        )
                    )
                else:
                    new_criteria_list.append(c)

        updated_questions.append(
            QuestionRubric(
                question_id=q.question_id,
                max_half_marks=int(qup.get("max_half_marks", q.max_half_marks)),
                choice_group_id=q.choice_group_id,
                option_label=q.option_label,
                part_maxima=q.part_maxima,
                criteria=tuple(new_criteria_list),
                unit_policy=str(qup.get("unit_policy", q.unit_policy)),
                state_symbol_policy=str(qup.get("state_symbol_policy", q.state_symbol_policy)),
                follow_through_policy=str(qup.get("follow_through_policy", q.follow_through_policy)),
                alternatives=tuple(str(x) for x in qup.get("alternatives", q.alternatives)),
                assumptions=q.assumptions,
            )
        )

    expected_ver = int(review_data.get("expected_version", draft.expected_version))
    return RubricDraft(
        exam_id=draft.exam_id,
        exam_revision_id=draft.exam_revision_id,
        paper_document_id=draft.paper_document_id,
        key_document_id=draft.key_document_id,
        expected_version=expected_ver,
        expected_total_half_marks=draft.expected_total_half_marks,
        questions=tuple(updated_questions),
        open_issues=tuple(updated_issues),
        resolution_history=tuple(new_history),
    )


def _achievable_half_marks(criteria: tuple[Criterion, ...]) -> tuple[int, dict[str, set[int]]]:
    """Compute effective capacity across non-alternative criteria and alternative groups."""
    non_alt = sum(c.awarded_half_marks for c in criteria if not c.alternative_group_id)
    alt_groups: dict[str, list[int]] = {}
    for c in criteria:
        if c.alternative_group_id:
            alt_groups.setdefault(c.alternative_group_id, []).append(c.awarded_half_marks)

    alt_totals: dict[str, set[int]] = {}
    alt_sum = 0
    for gid, vals in alt_groups.items():
        alt_totals[gid] = set(vals)
        alt_sum += max(vals) if vals else 0
    return non_alt + alt_sum, alt_totals


# 3. validate_rubric
def validate_rubric(draft: RubricDraft) -> RubricValidationReport:
    """Validate open issues, capacities, alternative groups, follow-through, policies, and OR totals."""
    issues: list[RubricIssue] = []
    seen_cids: set[str] = set()
    question_totals: dict[str, int] = {}
    total_criteria = 0

    for open_issue in draft.open_issues:
        if not open_issue.resolved:
            issues.append(
                RubricIssue(
                    severity="error",
                    code="unresolved_open_issue",
                    message=f"Open issue '{open_issue.issue_id}' requires tutor resolution: {open_issue.description}",
                    question_id=open_issue.question_id,
                )
            )

    mandatory_sum = 0
    choice_groups: dict[str, list[tuple[QuestionRubric, int]]] = {}

    for q in draft.questions:
        if q.unit_policy not in VALID_POLICIES:
            issues.append(
                RubricIssue(
                    severity="error",
                    code="invalid_unit_policy",
                    message=f"Invalid unit_policy '{q.unit_policy}' on '{q.question_id}'",
                    question_id=q.question_id,
                )
            )
        if q.state_symbol_policy not in VALID_POLICIES:
            issues.append(
                RubricIssue(
                    severity="error",
                    code="invalid_state_symbol_policy",
                    message=f"Invalid state_symbol_policy '{q.state_symbol_policy}' on '{q.question_id}'",
                    question_id=q.question_id,
                )
            )
        if q.follow_through_policy not in VALID_FOLLOW_THROUGH_POLICIES:
            issues.append(
                RubricIssue(
                    severity="error",
                    code="invalid_follow_through_policy",
                    message=f"Invalid follow_through_policy '{q.follow_through_policy}' on '{q.question_id}'",
                    question_id=q.question_id,
                )
            )

        q_cids = {c.criterion_id for c in q.criteria}
        for c in q.criteria:
            total_criteria += 1
            if c.criterion_id in seen_cids:
                issues.append(
                    RubricIssue(
                        severity="error",
                        code="duplicate_criterion_id",
                        message=f"Duplicate criterion ID '{c.criterion_id}'",
                        question_id=q.question_id,
                        criterion_id=c.criterion_id,
                    )
                )
            seen_cids.add(c.criterion_id)

            if c.awarded_half_marks <= 0:
                issues.append(
                    RubricIssue(
                        severity="error",
                        code="invalid_criterion_marks",
                        message=f"Criterion '{c.criterion_id}' must award > 0 half-marks",
                        question_id=q.question_id,
                        criterion_id=c.criterion_id,
                    )
                )

            if c.follow_through_from:
                if c.follow_through_from == c.criterion_id:
                    issues.append(
                        RubricIssue(
                            severity="error",
                            code="invalid_follow_through",
                            message=f"Criterion '{c.criterion_id}' cannot follow through from itself",
                            question_id=q.question_id,
                            criterion_id=c.criterion_id,
                        )
                    )
                elif c.follow_through_from not in q_cids:
                    issues.append(
                        RubricIssue(
                            severity="error",
                            code="invalid_follow_through",
                            message=f"Unknown follow_through_from '{c.follow_through_from}' on '{c.criterion_id}'",
                            question_id=q.question_id,
                            criterion_id=c.criterion_id,
                        )
                    )
                elif q.follow_through_policy == "none":
                    issues.append(
                        RubricIssue(
                            severity="error",
                            code="follow_through_policy_mismatch",
                            message=f"Criterion '{c.criterion_id}' sets follow_through_from while follow_through_policy is 'none'",
                            question_id=q.question_id,
                            criterion_id=c.criterion_id,
                        )
                    )

        achievable, alt_groups = _achievable_half_marks(q.criteria)
        for gid, vals in alt_groups.items():
            if len(vals) > 1:
                issues.append(
                    RubricIssue(
                        severity="error",
                        code="unequal_alternative_credit_group",
                        message=f"Alternative-credit group '{gid}' in '{q.question_id}' has unequal marks: {sorted(vals)}",
                        question_id=q.question_id,
                    )
                )

        if achievable != q.max_half_marks:
            issues.append(
                RubricIssue(
                    severity="error",
                    code="question_capacity_mismatch",
                    message=(
                        f"Question '{q.question_id}' criteria total {achievable} half-marks, "
                        f"expected {q.max_half_marks}"
                    ),
                    question_id=q.question_id,
                )
            )

        if q.part_maxima:
            for part_id, p_max in q.part_maxima.items():
                part_criteria = tuple(c for c in q.criteria if c.part_id == part_id)
                p_achievable, _ = _achievable_half_marks(part_criteria)
                if p_achievable != p_max:
                    issues.append(
                        RubricIssue(
                            severity="error",
                            code="part_capacity_mismatch",
                            message=f"Subpart '{part_id}' criteria total {p_achievable} half-marks, expected {p_max}",
                            question_id=q.question_id,
                        )
                    )

        question_totals[q.question_id] = achievable
        if q.choice_group_id:
            choice_groups.setdefault(q.choice_group_id, []).append((q, achievable))
        else:
            mandatory_sum += achievable

    min_choice = 0
    max_choice = 0
    for gid, options in sorted(choice_groups.items()):
        if len(options) < 2:
            issues.append(
                RubricIssue(
                    severity="error",
                    code="broken_internal_choice",
                    message=f"Internal-choice group '{gid}' has fewer than 2 options",
                )
            )
        totals = [tot for _q, tot in options]
        if len(set(totals)) > 1:
            issues.append(
                RubricIssue(
                    severity="error",
                    code="unequal_internal_choice_totals",
                    message=f"Internal-choice group '{gid}' options have unequal rubric totals: {totals}",
                )
            )
        min_choice += min(totals) if totals else 0
        max_choice += max(totals) if totals else 0

    min_path = mandatory_sum + min_choice
    max_path = mandatory_sum + max_choice
    if min_path != draft.expected_total_half_marks or max_path != draft.expected_total_half_marks:
        issues.append(
            RubricIssue(
                severity="error",
                code="rubric_total_mismatch",
                message=(
                    f"Rubric legal path totals [{min_path}, {max_path}] do not match "
                    f"expected {draft.expected_total_half_marks} half-marks"
                ),
            )
        )

    return RubricValidationReport(
        issues=tuple(issues),
        question_totals=question_totals,
        min_path_half_marks=min_path,
        max_path_half_marks=max_path,
        criterion_count=total_criteria,
    )


# 4. approve_rubric
def approve_rubric(
    scope: Scope,
    draft: RubricDraft,
    expected_version: int,
    *,
    db: DatabaseService,
    storage: PrivateBlobStorage | None = None,
) -> RubricRevision:
    """Commit an immutable hash-addressed rubric revision using optimistic concurrency."""
    if scope.granted_role not in APPROVAL_AND_RELEASE_ROLES:
        raise Denied("Only owner or tutor can approve a rubric revision")
    if expected_version < 0:
        raise InvalidInputError("expected_version must be >= 0")

    report = validate_rubric(draft)
    if report.has_errors:
        first_err = next(i for i in report.issues if i.severity == "error")
        raise InvalidInputError(f"Rubric validation failed ({first_err.code}): {first_err.message}")

    canonical_payload = {
        "centre_id": scope.centre_id,
        "exam_id": draft.exam_id,
        "exam_revision_id": draft.exam_revision_id,
        "paper_document_id": draft.paper_document_id,
        "key_document_id": draft.key_document_id,
        "expected_total_half_marks": draft.expected_total_half_marks,
        "questions": [q.to_dict() for q in draft.questions],
    }
    canonical_bytes = json.dumps(canonical_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    rubric_hash = hashlib.sha256(canonical_bytes).hexdigest()
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()

    with db.engine.begin() as conn:
        existing_rows = conn.execute(
            text(
                "SELECT rubric_revision_id, version FROM rubric_revisions "
                "WHERE centre_id = :cid AND exam_id = :eid "
                "ORDER BY version DESC FOR UPDATE"
            ),
            {"cid": scope.centre_id, "eid": draft.exam_id},
        ).all()
        current_version = int(existing_rows[0][1]) if existing_rows else 0
        if current_version != expected_version:
            raise ConflictError(
                f"Optimistic concurrency conflict: expected rubric version {expected_version}, "
                f"found {current_version}"
            )

        new_version = current_version + 1
        rubric_revision_id = f"rub_{draft.exam_id}_v{new_version}_{rubric_hash[:12]}"

        conn.execute(
            text(
                "UPDATE rubric_revisions SET state = :superseded "
                "WHERE centre_id = :cid AND exam_id = :eid AND state = :approved"
            ),
            {
                "superseded": ExamRevisionState.SUPERSEDED.value,
                "approved": ExamRevisionState.APPROVED.value,
                "cid": scope.centre_id,
                "eid": draft.exam_id,
            },
        )

        conn.execute(
            text(
                "INSERT INTO rubric_revisions "
                "(rubric_revision_id, centre_id, exam_id, exam_revision_id, version, state, "
                "rubric_hash, total_half_marks, rubric_json, resolution_history_json, "
                "approved_by, approved_at) "
                "VALUES (:rrid, :cid, :eid, :erid, :ver, :state, :rhash, :total, "
                "CAST(:rjson AS jsonb), CAST(:hjson AS jsonb), :actor, :at)"
            ),
            {
                "rrid": rubric_revision_id,
                "cid": scope.centre_id,
                "eid": draft.exam_id,
                "erid": draft.exam_revision_id,
                "ver": new_version,
                "state": ExamRevisionState.APPROVED.value,
                "rhash": rubric_hash,
                "total": report.max_path_half_marks,
                "rjson": canonical_bytes.decode("utf-8"),
                "hjson": json.dumps(list(draft.resolution_history)),
                "actor": scope.actor_id,
                "at": now,
            },
        )

        if draft.exam_revision_id:
            conn.execute(
                text(
                    "UPDATE exam_revisions SET state = :approved "
                    "WHERE exam_revision_id = :erid AND centre_id = :cid"
                ),
                {
                    "approved": ExamRevisionState.APPROVED.value,
                    "erid": draft.exam_revision_id,
                    "cid": scope.centre_id,
                },
            )

        conn.execute(
            text(
                "INSERT INTO audit_entries "
                "(audit_id, centre_id, actor_id, entity_type, entity_id, action, details_json) "
                "VALUES (:aid, :cid, :actor, 'rubric_revision', :eid, 'approve_rubric', CAST(:djson AS jsonb))"
            ),
            {
                "aid": f"aud_{uuid.uuid4().hex}",
                "cid": scope.centre_id,
                "actor": scope.actor_id,
                "eid": rubric_revision_id,
                "djson": json.dumps(
                    {
                        "exam_id": draft.exam_id,
                        "version": new_version,
                        "rubric_hash": rubric_hash,
                        "criterion_count": report.criterion_count,
                        "total_half_marks": report.max_path_half_marks,
                    }
                ),
            },
        )

    blob_key: str | None = None
    if storage is not None:
        blob_key = f"rubrics/{draft.exam_id}/v{new_version}_{rubric_hash[:12]}.json"
        storage.write_bytes(scope, blob_key, canonical_bytes)

    return RubricRevision(
        rubric_revision_id=rubric_revision_id,
        centre_id=scope.centre_id,
        exam_id=draft.exam_id,
        exam_revision_id=draft.exam_revision_id,
        version=new_version,
        state=ExamRevisionState.APPROVED.value,
        rubric_hash=rubric_hash,
        total_half_marks=report.max_path_half_marks,
        criterion_count=report.criterion_count,
        approved_by=scope.actor_id,
        approved_at=now_iso,
        blob_key=blob_key,
    )
