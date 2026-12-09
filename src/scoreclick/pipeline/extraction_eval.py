"""Stage 06A · Extraction acceptance test: gold reference, split isolation, comparison, and gate."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from sqlalchemy import text

from scoreclick.core.auth import Scope
from scoreclick.core.errors import InvalidInputError, PrerequisiteBlockedError
from scoreclick.db.engine import DatabaseService
from scoreclick.gateway import (
    ExecutionMode,
    GatewayPolicy,
    ProviderRequest,
    report_provider_usage,
    run_provider_call,
)
from scoreclick.pipeline.rubric import RubricDraft
from scoreclick.providers.base import ProviderAdapter
from scoreclick.storage.blobs import PrivateBlobStorage

ALLOWED_SPLITS = frozenset({"development", "holdout"})
ALLOWED_QUESTION_TYPES = frozenset({"mcq", "theory", "numerical", "equation", "diagram"})
FORBIDDEN_EXTRACTION_KEYS = frozenset(
    {"rubric", "rubric_revision", "answer_key", "key_mapping", "reference_labels", "holdout_labels"}
)


@dataclass(frozen=True, slots=True)
class ExtractionReferenceRecord:
    """Single tutor-annotated gold record from extraction-reference.jsonl."""

    exam_id: str
    script_id: str
    question_id: str
    region_ids: tuple[str, ...]
    question_type: str
    visible_text: str
    reading_order: tuple[str, ...]
    legibility: str  # clear | ambiguous | unreadable
    crossed_out: bool = False
    or_option: str | None = None
    student_ref: str | None = None
    page_numbers: tuple[int, ...] = ()
    equation_tokens: tuple[dict[str, str], ...] = ()
    diagram_links: tuple[dict[str, str], ...] = ()
    author_errors: tuple[str, ...] = ()
    unreadable_spans: tuple[str, ...] = ()
    crop_refs: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "exam_id": self.exam_id,
            "script_id": self.script_id,
            "question_id": self.question_id,
            "region_ids": list(self.region_ids),
            "question_type": self.question_type,
            "visible_text": self.visible_text,
            "reading_order": list(self.reading_order),
            "legibility": self.legibility,
            "crossed_out": self.crossed_out,
            "or_option": self.or_option,
            "student_ref": self.student_ref,
            "page_numbers": list(self.page_numbers),
            "equation_tokens": [dict(t) for t in self.equation_tokens],
            "diagram_links": [dict(d) for d in self.diagram_links],
            "author_errors": list(self.author_errors),
            "unreadable_spans": list(self.unreadable_spans),
            "crop_refs": list(self.crop_refs),
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> ExtractionReferenceRecord:
        qtype = str(raw.get("question_type", "theory")).strip().lower()
        if qtype not in ALLOWED_QUESTION_TYPES:
            raise InvalidInputError(f"Unsupported question_type in extraction reference: {qtype!r}")
        leg = str(raw.get("legibility", "clear")).strip().lower()
        if leg not in {"clear", "ambiguous", "unreadable"}:
            raise InvalidInputError(f"Unsupported legibility in extraction reference: {leg!r}")
        return cls(
            exam_id=str(raw["exam_id"]),
            script_id=str(raw["script_id"]),
            question_id=str(raw["question_id"]),
            region_ids=tuple(str(r) for r in raw.get("region_ids", [])),
            question_type=qtype,
            visible_text=str(raw.get("visible_text", "")),
            reading_order=tuple(str(r) for r in raw.get("reading_order", raw.get("region_ids", []))),
            legibility=leg,
            crossed_out=bool(raw.get("crossed_out", False)),
            or_option=raw.get("or_option"),
            student_ref=raw.get("student_ref"),
            page_numbers=tuple(int(p) for p in raw.get("page_numbers", [])),
            equation_tokens=tuple(dict(t) for t in raw.get("equation_tokens", [])),
            diagram_links=tuple(dict(d) for d in raw.get("diagram_links", [])),
            author_errors=tuple(str(x) for x in raw.get("author_errors", [])),
            unreadable_spans=tuple(str(x) for x in raw.get("unreadable_spans", [])),
            crop_refs=tuple(str(c) for c in raw.get("crop_refs", [])),
        )


@dataclass(frozen=True, slots=True)
class ExtractionGold:
    """Validated collection of tutor extraction annotations."""

    case_id: str
    records: tuple[ExtractionReferenceRecord, ...]

    @property
    def exam_ids(self) -> tuple[str, ...]:
        return tuple(sorted({r.exam_id for r in self.records}))

    @property
    def script_ids(self) -> tuple[str, ...]:
        return tuple(sorted({r.script_id for r in self.records}))


@dataclass(frozen=True, slots=True)
class ExtractionSplit:
    """Exam-level pinned development vs. holdout split with zero script overlap."""

    development_exam_ids: tuple[str, ...]
    holdout_exam_ids: tuple[str, ...]
    development_records: tuple[ExtractionReferenceRecord, ...]
    holdout_records: tuple[ExtractionReferenceRecord, ...]

    def get_tuning_records(self) -> tuple[ExtractionReferenceRecord, ...]:
        """Return ONLY development records; holdout labels stay outside tuning."""
        return self.development_records

    def get_records(self, split_name: str) -> tuple[ExtractionReferenceRecord, ...]:
        norm = split_name.strip().lower()
        if norm == "development":
            return self.development_records
        if norm == "holdout":
            return self.holdout_records
        raise InvalidInputError(f"Unknown extraction split: {split_name!r}")


@dataclass(frozen=True, slots=True)
class EvidenceRecord:
    """Extraction prediction produced by `read_visible_answer` (no rubric/key)."""

    exam_id: str
    script_id: str
    question_id: str
    question_type: str
    strategy: str
    verbatim_text: str
    region_coordinates: tuple[dict[str, Any], ...]
    page_numbers: tuple[int, ...]
    legibility: str
    alternatives: tuple[str, ...] = ()
    equation_tokens: tuple[dict[str, str], ...] = ()
    diagram_links: tuple[dict[str, str], ...] = ()
    unknown_observations: tuple[str, ...] = ()
    crossed_out: bool = False
    or_option: str | None = None
    student_ref: str | None = None
    flagged_for_review: bool = False
    review_reasons: tuple[str, ...] = ()
    paid_attempts: int = 0
    cost_micro_usd: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "exam_id": self.exam_id,
            "script_id": self.script_id,
            "question_id": self.question_id,
            "question_type": self.question_type,
            "strategy": self.strategy,
            "verbatim_text": self.verbatim_text,
            "region_coordinates": list(self.region_coordinates),
            "page_numbers": list(self.page_numbers),
            "legibility": self.legibility,
            "alternatives": list(self.alternatives),
            "equation_tokens": [dict(t) for t in self.equation_tokens],
            "diagram_links": [dict(d) for d in self.diagram_links],
            "unknown_observations": list(self.unknown_observations),
            "crossed_out": self.crossed_out,
            "or_option": self.or_option,
            "flagged_for_review": self.flagged_for_review,
            "review_reasons": list(self.review_reasons),
            "paid_attempts": self.paid_attempts,
            "cost_micro_usd": self.cost_micro_usd,
        }


@dataclass(frozen=True, slots=True)
class Discrepancy:
    """Single mismatch between tutor gold annotation and extraction prediction."""

    discrepancy_id: str
    exam_id: str
    script_id: str
    question_id: str
    question_type: str
    kind: str  # wrong_student_association | wrong_page_association | wrong_question_association | omitted_page_or_continuation | or_option_mismatch | text_token_mismatch | equation_token_mismatch | diagram_relationship_mismatch | unflagged_unreadable_span
    gold_excerpt: str
    predicted_excerpt: str
    region_coordinates: tuple[dict[str, Any], ...]
    was_flagged_before_adjudication: bool
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "discrepancy_id": self.discrepancy_id,
            "exam_id": self.exam_id,
            "script_id": self.script_id,
            "question_id": self.question_id,
            "question_type": self.question_type,
            "kind": self.kind,
            "gold_excerpt": self.gold_excerpt,
            "predicted_excerpt": self.predicted_excerpt,
            "region_coordinates": list(self.region_coordinates),
            "was_flagged_before_adjudication": self.was_flagged_before_adjudication,
            "detail": self.detail,
        }


@dataclass(frozen=True, slots=True)
class ImpactLabel:
    """Tutor adjudication outcome for one extraction discrepancy."""

    discrepancy_id: str
    script_id: str
    question_id: str
    kind: str
    status: str  # adjudicated | pending
    could_change_mark: bool | None
    could_change_feedback: bool | None
    flagged_before_adjudication: bool
    adjudicated_by: str
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "discrepancy_id": self.discrepancy_id,
            "script_id": self.script_id,
            "question_id": self.question_id,
            "kind": self.kind,
            "status": self.status,
            "could_change_mark": self.could_change_mark,
            "could_change_feedback": self.could_change_feedback,
            "flagged_before_adjudication": self.flagged_before_adjudication,
            "adjudicated_by": self.adjudicated_by,
            "notes": self.notes,
        }


@dataclass(frozen=True, slots=True)
class ImpactLabels:
    """Aggregated adjudication labels preserving pending disputes."""

    labels: tuple[ImpactLabel, ...]
    unflagged_critical_count: int
    flagged_error_count: int
    pending_disputes_count: int


@dataclass(frozen=True, slots=True)
class StrategyMetrics:
    """Evaluation metrics for one extraction strategy on the audited split."""

    strategy: str
    total_items: int
    denominators_by_type: dict[str, int]
    wrong_student_associations: int
    wrong_page_associations: int
    wrong_question_associations: int
    unflagged_critical_errors: int
    flagged_errors: int
    pending_disputes: int
    review_minutes: float
    rescan_recovery_count: int
    paid_attempts: int
    cost_micro_usd: int
    discrepancies: tuple[Discrepancy, ...]
    impact_labels: tuple[ImpactLabel, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "strategy": self.strategy,
            "total_items": self.total_items,
            "denominators_by_type": dict(self.denominators_by_type),
            "wrong_student_associations": self.wrong_student_associations,
            "wrong_page_associations": self.wrong_page_associations,
            "wrong_question_associations": self.wrong_question_associations,
            "unflagged_critical_errors": self.unflagged_critical_errors,
            "flagged_errors": self.flagged_errors,
            "pending_disputes": self.pending_disputes,
            "review_minutes": round(self.review_minutes, 2),
            "rescan_recovery_count": self.rescan_recovery_count,
            "paid_attempts": self.paid_attempts,
            "cost_micro_usd": self.cost_micro_usd,
            "discrepancy_count": len(self.discrepancies),
        }


@dataclass(frozen=True, slots=True)
class ExtractionReport:
    """Side-by-side comparison report across extraction strategies on identical complete scripts."""

    split_name: str
    mode: str
    script_count: int
    strategies: dict[str, StrategyMetrics]
    pilot_caveat: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "split_name": self.split_name,
            "mode": self.mode,
            "script_count": self.script_count,
            "strategies": {k: v.to_dict() for k, v in self.strategies.items()},
            "pilot_caveat": self.pilot_caveat,
        }


@dataclass(frozen=True, slots=True)
class AcceptancePolicy:
    """Tutor-agreed extraction acceptance gate policy."""

    primary_strategy: str = "paddleocr_plus_vision"
    max_tutor_review_minutes: float = 15.0
    min_samples_per_type: dict[str, int] = field(
        default_factory=lambda: {
            "mcq": 1,
            "theory": 1,
            "numerical": 1,
            "equation": 1,
            "diagram": 1,
        }
    )


@dataclass(frozen=True, slots=True)
class GateDecision:
    """Pass/Blocked extraction gate verdict prior to Stage 07 criterion grading."""

    passed: bool
    status: str  # pass | blocked
    strategy_checked: str
    blockers: tuple[str, ...]
    unverified_question_types: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "status": self.status,
            "strategy_checked": self.strategy_checked,
            "blockers": list(self.blockers),
            "unverified_question_types": list(self.unverified_question_types),
        }


# 1. load_extraction_reference
def load_extraction_reference(
    manifest: Any,
    labels_path: Path,
) -> ExtractionGold:
    """Import tutor extraction annotations from extraction-reference.jsonl."""
    ref_file = Path(labels_path)
    if not ref_file.is_file():
        raise PrerequisiteBlockedError(f"Extraction reference file not found: {ref_file}")

    records: list[ExtractionReferenceRecord] = []
    seen_keys: set[tuple[str, str, str]] = set()
    for line_no, raw_ln in enumerate(ref_file.read_text(encoding="utf-8").splitlines(), start=1):
        if not raw_ln.strip():
            continue
        try:
            obj = json.loads(raw_ln)
        except json.JSONDecodeError as exc:
            raise InvalidInputError(f"Invalid JSON in extraction reference line {line_no}") from exc
        if not isinstance(obj, dict):
            raise InvalidInputError(f"Extraction reference line {line_no} must be a JSON object")
        for req_key in ("exam_id", "script_id", "question_id"):
            if not obj.get(req_key):
                raise InvalidInputError(f"Missing '{req_key}' in extraction reference line {line_no}")
        rec = ExtractionReferenceRecord.from_dict(obj)
        key = (rec.exam_id, rec.script_id, rec.question_id)
        if key in seen_keys:
            raise InvalidInputError(f"Duplicate extraction reference key {key} at line {line_no}")
        seen_keys.add(key)
        records.append(rec)

    if not records:
        raise InvalidInputError("Extraction reference file contains no records")

    case_id = getattr(manifest, "exam_id", "extraction_case")
    return ExtractionGold(case_id=str(case_id), records=tuple(records))


# 2. create_extraction_split
def create_extraction_split(
    gold: ExtractionGold,
    assignments: Mapping[str, str],
) -> ExtractionSplit:
    """Pin an exam-level split, rejecting duplicate scripts crossing splits."""
    dev_exams: set[str] = set()
    hold_exams: set[str] = set()
    for exam_id, split_name in assignments.items():
        norm = split_name.strip().lower()
        if norm not in ALLOWED_SPLITS:
            raise InvalidInputError(f"Invalid split assignment '{split_name}' for exam '{exam_id}'")
        if norm == "development":
            dev_exams.add(exam_id)
        else:
            hold_exams.add(exam_id)

    overlap_exams = dev_exams & hold_exams
    if overlap_exams:
        raise InvalidInputError(f"Exams cannot appear in both splits: {sorted(overlap_exams)}")

    dev_records: list[ExtractionReferenceRecord] = []
    hold_records: list[ExtractionReferenceRecord] = []
    dev_scripts: set[str] = set()
    hold_scripts: set[str] = set()

    for rec in gold.records:
        if rec.exam_id in dev_exams:
            dev_records.append(rec)
            dev_scripts.add(rec.script_id)
        elif rec.exam_id in hold_exams:
            hold_records.append(rec)
            hold_scripts.add(rec.script_id)
        else:
            raise InvalidInputError(f"Exam '{rec.exam_id}' has no development/holdout split assignment")

    dup_scripts = dev_scripts & hold_scripts
    if dup_scripts:
        raise InvalidInputError(
            f"Duplicate scripts cannot cross development and holdout splits: {sorted(dup_scripts)}"
        )

    return ExtractionSplit(
        development_exam_ids=tuple(sorted(dev_exams)),
        holdout_exam_ids=tuple(sorted(hold_exams)),
        development_records=tuple(dev_records),
        holdout_records=tuple(hold_records),
    )


def _assert_rubric_and_label_blind(payload: Mapping[str, Any]) -> None:
    """Ensure extraction requests never contain rubrics, keys, gold labels, or holdout data."""
    lowered = {str(k).lower() for k in payload.keys()}
    forbidden = lowered & FORBIDDEN_EXTRACTION_KEYS
    if forbidden:
        raise InvalidInputError(
            f"Extraction payload violates isolation; forbidden keys present: {sorted(forbidden)}"
        )


LocalOcrReader = Callable[[Mapping[str, Any], Sequence[Mapping[str, Any]]], dict[str, Any]]


# 3. read_visible_answer
def read_visible_answer(
    question: Mapping[str, Any],
    crops: Sequence[Mapping[str, Any]],
    strategy: str,
    gateway: Any = None,
    *,
    scope: Scope | None = None,
    policy: GatewayPolicy | None = None,
    db: DatabaseService | None = None,
    storage: PrivateBlobStorage | None = None,
    adapter: ProviderAdapter | None = None,
    mode: ExecutionMode = ExecutionMode.REPLAY,
    local_ocr: LocalOcrReader | None = None,
) -> EvidenceRecord:
    """Read visible answer (rubric/key/gold blind) locally or via Stage 01A extraction gateway."""
    norm_strategy = strategy.strip().lower()
    if norm_strategy not in {"paddleocr_page", "paddleocr_plus_vision"}:
        raise InvalidInputError(f"Unsupported extraction strategy: {strategy!r}")

    exam_id = str(question.get("exam_id", ""))
    script_id = str(question.get("script_id", ""))
    question_id = str(question.get("question_id", ""))
    qtype = str(question.get("question_type", "theory")).lower()

    if local_ocr is not None:
        local_obs = local_ocr(question, crops)
    else:
        local_obs = {
            "verbatim_text": "\n".join(str(c.get("ocr_text", "")) for c in crops if c.get("ocr_text")).strip(),
            "legibility": str(question.get("legibility", "clear")),
            "alternatives": list(question.get("alternatives", [])),
            "equation_tokens": list(question.get("equation_tokens", [])),
            "diagram_links": list(question.get("diagram_links", [])),
            "unknown_observations": list(question.get("unknown_observations", [])),
            "crossed_out": bool(question.get("crossed_out", False)),
            "or_option": question.get("or_option"),
            "student_ref": question.get("student_ref"),
            "flagged_for_review": bool(question.get("flagged_for_review", False)),
            "review_reasons": list(question.get("review_reasons", [])),
        }

    coords = tuple(
        {
            "page_number": int(c.get("page_number", 1)),
            "bbox": list(c.get("bbox", [0.0, 0.0, 1.0, 1.0])),
            "region_id": str(c.get("region_id", "")),
        }
        for c in crops
    )
    pages = tuple(sorted({int(c.get("page_number", 1)) for c in crops}))

    paid_attempts = 0
    cost_micro_usd = 0
    needs_vision = norm_strategy == "paddleocr_plus_vision" and (
        qtype in {"equation", "diagram"}
        or local_obs.get("legibility") in {"ambiguous", "unreadable"}
        or bool(local_obs.get("unknown_observations"))
        or bool(question.get("force_vision"))
    )

    if needs_vision:
        crop_hashes = {
            f"crop_{i}": hashlib.sha256(
                json.dumps(c, sort_keys=True).encode("utf-8")
            ).hexdigest()
            for i, c in enumerate(crops)
        }
        payload = {
            "question_id": question_id,
            "question_type": qtype,
            "prompt": str(question.get("prompt", "")),
            "crop_refs": [str(c.get("crop_ref", "")) for c in crops if c.get("crop_ref")],
            "local_ocr_hint": str(local_obs.get("verbatim_text", "")),
            "task": "rubric_blind_visible_transcription",
        }
        _assert_rubric_and_label_blind(payload)

        if mode != ExecutionMode.DRY_RUN and scope is not None and policy is not None and db is not None and storage is not None and adapter is not None:
            req = ProviderRequest(
                stage="extraction",
                request_claim=f"ext06A:{exam_id}:{script_id}:{question_id}",
                input_hashes=crop_hashes or {"q": hashlib.sha256(question_id.encode()).hexdigest()},
                preprocessing_revision="prep_v1",
                provider_alias=policy.rate_card.provider_alias,
                model_name=policy.rate_card.model_name,
                prompt_revision="ext_06a_v1",
                schema_revision="ext_record_v1",
                payload=payload,
                rubric_revision=None,  # Explicitly blind to rubric!
                script_id=script_id,
                input_tokens_bound=300 + 800 * max(1, len(crops)),
                output_tokens_bound=300,
                image_count_bound=max(1, len(crops)),
            )
            call_fn = gateway if callable(gateway) else run_provider_call
            gw_res = call_fn(
                scope,
                req,
                mode,
                db=db,
                storage=storage,
                adapter=adapter,
                policy=policy,
            )
            if gw_res.status == "succeeded":
                paid_attempts = 1
                if gw_res.ledger_entry is not None:
                    cost_micro_usd = gw_res.ledger_entry.reported_cost_micro_usd
            if gw_res.response_payload:
                rp = gw_res.response_payload
                for k in (
                    "verbatim_text",
                    "legibility",
                    "alternatives",
                    "equation_tokens",
                    "diagram_links",
                    "unknown_observations",
                    "flagged_for_review",
                    "review_reasons",
                ):
                    if k in rp:
                        local_obs[k] = rp[k]
            elif gw_res.status in {"blocked", "uncertain", "failed"}:
                local_obs["flagged_for_review"] = True
                reasons = list(local_obs.get("review_reasons", []))
                reasons.append(f"vision_extraction_{gw_res.status}")
                local_obs["review_reasons"] = reasons

    leg = str(local_obs.get("legibility", "clear"))
    unknowns = list(local_obs.get("unknown_observations", []))
    flagged = bool(local_obs.get("flagged_for_review", False))
    reasons = list(local_obs.get("review_reasons", []))
    if leg in {"ambiguous", "unreadable"} or unknowns:
        flagged = True
        if leg == "unreadable" and not unknowns:
            unknowns.append("unreadable_span")

    return EvidenceRecord(
        exam_id=exam_id,
        script_id=script_id,
        question_id=question_id,
        question_type=qtype,
        strategy=norm_strategy,
        verbatim_text=str(local_obs.get("verbatim_text", "")),
        region_coordinates=coords,
        page_numbers=pages,
        legibility=leg,
        alternatives=tuple(str(x) for x in local_obs.get("alternatives", [])),
        equation_tokens=tuple(dict(t) for t in local_obs.get("equation_tokens", [])),
        diagram_links=tuple(dict(d) for d in local_obs.get("diagram_links", [])),
        unknown_observations=tuple(unknowns),
        crossed_out=bool(local_obs.get("crossed_out", False)),
        or_option=local_obs.get("or_option"),
        student_ref=local_obs.get("student_ref"),
        flagged_for_review=flagged,
        review_reasons=tuple(dict.fromkeys(str(r) for r in reasons)),
        paid_attempts=paid_attempts,
        cost_micro_usd=cost_micro_usd,
    )


def _norm_tokens(text_val: str) -> list[str]:
    return re.findall(r"[a-z0-9\+\-\*/=]+", text_val.lower())


def _make_disc_id(script_id: str, question_id: str, kind: str) -> str:
    seed = f"{script_id}:{question_id}:{kind}"
    return f"disc_{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:12]}"


# 4. compare_extraction
def compare_extraction(
    gold: Sequence[ExtractionReferenceRecord],
    predictions: Sequence[EvidenceRecord],
) -> list[Discrepancy]:
    """Compare associations, omitted pages/continuations, tokens, and diagram links."""
    pred_by_key = {(p.script_id, p.question_id): p for p in predictions}
    discrepancies: list[Discrepancy] = []

    for g in gold:
        p = pred_by_key.get((g.script_id, g.question_id))
        if p is None:
            discrepancies.append(
                Discrepancy(
                    discrepancy_id=_make_disc_id(g.script_id, g.question_id, "wrong_question_association"),
                    exam_id=g.exam_id,
                    script_id=g.script_id,
                    question_id=g.question_id,
                    question_type=g.question_type,
                    kind="wrong_question_association",
                    gold_excerpt=g.visible_text,
                    predicted_excerpt="",
                    region_coordinates=(),
                    was_flagged_before_adjudication=False,
                    detail=f"Missing prediction for ({g.script_id}, {g.question_id})",
                )
            )
            continue

        if g.student_ref and p.student_ref and g.student_ref != p.student_ref:
            discrepancies.append(
                Discrepancy(
                    discrepancy_id=_make_disc_id(g.script_id, g.question_id, "wrong_student_association"),
                    exam_id=g.exam_id,
                    script_id=g.script_id,
                    question_id=g.question_id,
                    question_type=g.question_type,
                    kind="wrong_student_association",
                    gold_excerpt=g.student_ref,
                    predicted_excerpt=p.student_ref,
                    region_coordinates=p.region_coordinates,
                    was_flagged_before_adjudication=p.flagged_for_review,
                    detail=f"Student mismatch: gold='{g.student_ref}', pred='{p.student_ref}'",
                )
            )

        if g.page_numbers and p.page_numbers:
            missing_pages = set(g.page_numbers) - set(p.page_numbers)
            extra_pages = set(p.page_numbers) - set(g.page_numbers)
            if missing_pages:
                discrepancies.append(
                    Discrepancy(
                        discrepancy_id=_make_disc_id(g.script_id, g.question_id, "omitted_page_or_continuation"),
                        exam_id=g.exam_id,
                        script_id=g.script_id,
                        question_id=g.question_id,
                        question_type=g.question_type,
                        kind="omitted_page_or_continuation",
                        gold_excerpt=f"pages {list(g.page_numbers)}",
                        predicted_excerpt=f"pages {list(p.page_numbers)}",
                        region_coordinates=p.region_coordinates,
                        was_flagged_before_adjudication=p.flagged_for_review,
                        detail=f"Omitted page(s) {sorted(missing_pages)} for {g.question_id}",
                    )
                )
            elif extra_pages:
                discrepancies.append(
                    Discrepancy(
                        discrepancy_id=_make_disc_id(g.script_id, g.question_id, "wrong_page_association"),
                        exam_id=g.exam_id,
                        script_id=g.script_id,
                        question_id=g.question_id,
                        question_type=g.question_type,
                        kind="wrong_page_association",
                        gold_excerpt=f"pages {list(g.page_numbers)}",
                        predicted_excerpt=f"pages {list(p.page_numbers)}",
                        region_coordinates=p.region_coordinates,
                        was_flagged_before_adjudication=p.flagged_for_review,
                        detail=f"Unexpected page(s) {sorted(extra_pages)} associated with {g.question_id}",
                    )
                )

        if g.or_option and p.or_option and g.or_option != p.or_option:
            discrepancies.append(
                Discrepancy(
                    discrepancy_id=_make_disc_id(g.script_id, g.question_id, "or_option_mismatch"),
                    exam_id=g.exam_id,
                    script_id=g.script_id,
                    question_id=g.question_id,
                    question_type=g.question_type,
                    kind="or_option_mismatch",
                    gold_excerpt=g.or_option,
                    predicted_excerpt=p.or_option,
                    region_coordinates=p.region_coordinates,
                    was_flagged_before_adjudication=p.flagged_for_review,
                    detail=f"OR option mismatch: gold={g.or_option}, pred={p.or_option}",
                )
            )

        if g.unreadable_spans and not p.flagged_for_review:
            discrepancies.append(
                Discrepancy(
                    discrepancy_id=_make_disc_id(g.script_id, g.question_id, "unflagged_unreadable_span"),
                    exam_id=g.exam_id,
                    script_id=g.script_id,
                    question_id=g.question_id,
                    question_type=g.question_type,
                    kind="unflagged_unreadable_span",
                    gold_excerpt=", ".join(g.unreadable_spans),
                    predicted_excerpt=p.verbatim_text,
                    region_coordinates=p.region_coordinates,
                    was_flagged_before_adjudication=False,
                    detail="Unreadable span in gold was not flagged for review",
                )
            )

        if g.question_type == "equation" and g.equation_tokens:
            if g.equation_tokens != p.equation_tokens:
                discrepancies.append(
                    Discrepancy(
                        discrepancy_id=_make_disc_id(g.script_id, g.question_id, "equation_token_mismatch"),
                        exam_id=g.exam_id,
                        script_id=g.script_id,
                        question_id=g.question_id,
                        question_type=g.question_type,
                        kind="equation_token_mismatch",
                        gold_excerpt=json.dumps(list(g.equation_tokens)),
                        predicted_excerpt=json.dumps(list(p.equation_tokens)),
                        region_coordinates=p.region_coordinates,
                        was_flagged_before_adjudication=p.flagged_for_review,
                        detail="Equation token sequence/roles differ from tutor gold",
                    )
                )
        elif g.question_type == "diagram" and g.diagram_links:
            gold_set = {json.dumps(d, sort_keys=True) for d in g.diagram_links}
            pred_set = {json.dumps(d, sort_keys=True) for d in p.diagram_links}
            if gold_set != pred_set:
                discrepancies.append(
                    Discrepancy(
                        discrepancy_id=_make_disc_id(g.script_id, g.question_id, "diagram_relationship_mismatch"),
                        exam_id=g.exam_id,
                        script_id=g.script_id,
                        question_id=g.question_id,
                        question_type=g.question_type,
                        kind="diagram_relationship_mismatch",
                        gold_excerpt=json.dumps(list(g.diagram_links)),
                        predicted_excerpt=json.dumps(list(p.diagram_links)),
                        region_coordinates=p.region_coordinates,
                        was_flagged_before_adjudication=p.flagged_for_review,
                        detail="Diagram label-to-target links or arrow directions differ from tutor gold",
                    )
                )
        elif _norm_tokens(g.visible_text) != _norm_tokens(p.verbatim_text):
            discrepancies.append(
                Discrepancy(
                    discrepancy_id=_make_disc_id(g.script_id, g.question_id, "text_token_mismatch"),
                    exam_id=g.exam_id,
                    script_id=g.script_id,
                    question_id=g.question_id,
                    question_type=g.question_type,
                    kind="text_token_mismatch",
                    gold_excerpt=g.visible_text,
                    predicted_excerpt=p.verbatim_text,
                    region_coordinates=p.region_coordinates,
                    was_flagged_before_adjudication=p.flagged_for_review,
                    detail="Visible text tokens differ from tutor gold",
                )
            )

    return discrepancies


# 5. adjudicate_extraction_impact
def adjudicate_extraction_impact(
    discrepancies: Sequence[Discrepancy],
    approved_rubric: RubricDraft | Mapping[str, Any] | None,
    tutor: str,
    *,
    decisions: Mapping[str, Mapping[str, Any]] | None = None,
) -> ImpactLabels:
    """Adjudicate whether each mismatch could change a mark/feedback; keep disputes pending."""
    tutor_id = tutor.strip()
    if not tutor_id:
        raise InvalidInputError("Tutor ID is required for extraction impact adjudication")

    rubric_q_ids: set[str] = set()
    if isinstance(approved_rubric, RubricDraft):
        rubric_q_ids = {q.question_id for q in approved_rubric.questions}
    elif isinstance(approved_rubric, Mapping):
        rubric_q_ids = {str(q.get("question_id")) for q in approved_rubric.get("questions", [])}

    labels: list[ImpactLabel] = []
    unflagged_critical = 0
    flagged_errors = 0
    pending_disputes = 0

    for d in discrepancies:
        dec = None
        if decisions:
            dec = (
                decisions.get(d.discrepancy_id)
                or decisions.get(f"{d.script_id}:{d.question_id}:{d.kind}")
                or decisions.get(f"{d.script_id}:{d.question_id}")
            )

        if dec is not None and str(dec.get("status", "adjudicated")).lower() == "pending":
            pending_disputes += 1
            labels.append(
                ImpactLabel(
                    discrepancy_id=d.discrepancy_id,
                    script_id=d.script_id,
                    question_id=d.question_id,
                    kind=d.kind,
                    status="pending",
                    could_change_mark=None,
                    could_change_feedback=None,
                    flagged_before_adjudication=d.was_flagged_before_adjudication,
                    adjudicated_by=tutor_id,
                    notes=str(dec.get("notes", "Disputed case kept pending")),
                )
            )
            continue

        if dec is not None:
            chg_mark = bool(dec.get("could_change_mark", False))
            chg_fb = bool(dec.get("could_change_feedback", False))
            notes = str(dec.get("notes", ""))
        else:
            # Association/omission/equation/diagram errors affecting rubric questions are mark-changing
            in_rubric = (not rubric_q_ids) or (d.question_id in rubric_q_ids)
            chg_mark = in_rubric and d.kind in {
                "wrong_student_association",
                "wrong_page_association",
                "wrong_question_association",
                "omitted_page_or_continuation",
                "or_option_mismatch",
                "equation_token_mismatch",
                "diagram_relationship_mismatch",
                "text_token_mismatch",
                "unflagged_unreadable_span",
            }
            chg_fb = chg_mark
            notes = "Auto-evaluated against approved rubric criteria"

        if d.was_flagged_before_adjudication:
            flagged_errors += 1
        elif chg_mark or chg_fb:
            unflagged_critical += 1

        labels.append(
            ImpactLabel(
                discrepancy_id=d.discrepancy_id,
                script_id=d.script_id,
                question_id=d.question_id,
                kind=d.kind,
                status="adjudicated",
                could_change_mark=chg_mark,
                could_change_feedback=chg_fb,
                flagged_before_adjudication=d.was_flagged_before_adjudication,
                adjudicated_by=tutor_id,
                notes=notes,
            )
        )

    return ImpactLabels(
        labels=tuple(labels),
        unflagged_critical_count=unflagged_critical,
        flagged_error_count=flagged_errors,
        pending_disputes_count=pending_disputes,
    )


# 6. evaluate_extraction_variants
def evaluate_extraction_variants(
    split: ExtractionSplit,
    strategies: Sequence[str],
    policy: GatewayPolicy,
    *,
    split_name: str = "development",
    mode: ExecutionMode = ExecutionMode.REPLAY,
    approved_rubric: RubricDraft | Mapping[str, Any] | None = None,
    tutor: str = "tutor_local",
    local_ocr_by_strategy: Mapping[str, LocalOcrReader] | None = None,
    adjudication_decisions: Mapping[str, Mapping[str, Any]] | None = None,
    review_minutes_by_strategy: Mapping[str, float] | None = None,
    rescan_recovery_by_strategy: Mapping[str, int] | None = None,
    scope: Scope | None = None,
    db: DatabaseService | None = None,
    storage: PrivateBlobStorage | None = None,
    adapter: ProviderAdapter | None = None,
) -> ExtractionReport:
    """Compare extraction strategies on identical complete scripts in the chosen split."""
    records = split.get_records(split_name)
    script_count = len({r.script_id for r in records})

    denominators: dict[str, int] = {}
    for r in records:
        denominators[r.question_type] = denominators.get(r.question_type, 0) + 1

    strategy_metrics: dict[str, StrategyMetrics] = {}

    for strat in strategies:
        strat_run_id = f"{policy.run_id}_{strat}"
        strat_policy = GatewayPolicy(
            run_id=strat_run_id,
            centre_id=policy.centre_id,
            max_paid_calls=policy.max_paid_calls,
            max_cost_micro_usd=policy.max_cost_micro_usd,
            rate_card=policy.rate_card,
            retry_allowance=policy.retry_allowance,
            window_id=policy.window_id,
            window_max_paid_calls=policy.window_max_paid_calls,
            window_max_cost_micro_usd=policy.window_max_cost_micro_usd,
        )
        local_reader = local_ocr_by_strategy.get(strat) if local_ocr_by_strategy else None
        predictions: list[EvidenceRecord] = []
        paid_attempts = 0
        cost_micro_usd = 0

        for rec in records:
            q_payload = {
                "exam_id": rec.exam_id,
                "script_id": rec.script_id,
                "question_id": rec.question_id,
                "question_type": rec.question_type,
                "student_ref": rec.student_ref,
                "or_option": rec.or_option,
                "crossed_out": rec.crossed_out,
                "legibility": rec.legibility,
                "equation_tokens": list(rec.equation_tokens),
                "diagram_links": list(rec.diagram_links),
                "unknown_observations": list(rec.unreadable_spans),
            }
            crops = [
                {
                    "region_id": rid,
                    "page_number": rec.page_numbers[0] if rec.page_numbers else 1,
                    "crop_ref": rec.crop_refs[idx] if idx < len(rec.crop_refs) else "",
                    "ocr_text": rec.visible_text if idx == 0 else "",
                }
                for idx, rid in enumerate(rec.region_ids or (f"{rec.question_id}_r1",))
            ]
            ev = read_visible_answer(
                q_payload,
                crops,
                strat,
                scope=scope,
                policy=strat_policy,
                db=db,
                storage=storage,
                adapter=adapter,
                mode=mode,
                local_ocr=local_reader,
            )
            predictions.append(ev)
            paid_attempts += ev.paid_attempts
            cost_micro_usd += ev.cost_micro_usd

        if db is not None and db.check_schema().status == "ok":
            usage = report_provider_usage(strat_run_id, db=db, centre_id=policy.centre_id)
            paid_attempts = usage.attempts
            cost_micro_usd = usage.reported_cost_micro_usd

        discrepancies = compare_extraction(records, predictions)
        impact = adjudicate_extraction_impact(
            discrepancies,
            approved_rubric,
            tutor,
            decisions=adjudication_decisions,
        )

        wrong_stu = sum(1 for d in discrepancies if d.kind == "wrong_student_association")
        wrong_pg = sum(
            1 for d in discrepancies if d.kind in {"wrong_page_association", "omitted_page_or_continuation"}
        )
        wrong_q = sum(1 for d in discrepancies if d.kind == "wrong_question_association")

        strategy_metrics[strat] = StrategyMetrics(
            strategy=strat,
            total_items=len(records),
            denominators_by_type=dict(denominators),
            wrong_student_associations=wrong_stu,
            wrong_page_associations=wrong_pg,
            wrong_question_associations=wrong_q,
            unflagged_critical_errors=impact.unflagged_critical_count,
            flagged_errors=impact.flagged_error_count,
            pending_disputes=impact.pending_disputes_count,
            review_minutes=float(
                review_minutes_by_strategy.get(strat, 0.0) if review_minutes_by_strategy else 0.0
            ),
            rescan_recovery_count=int(
                rescan_recovery_by_strategy.get(strat, 0) if rescan_recovery_by_strategy else 0
            ),
            paid_attempts=paid_attempts,
            cost_micro_usd=cost_micro_usd,
            discrepancies=tuple(discrepancies),
            impact_labels=impact.labels,
        )

    return ExtractionReport(
        split_name=split_name,
        mode=mode.value,
        script_count=script_count,
        strategies=strategy_metrics,
        pilot_caveat=(
            "A small holdout is a pilot checkpoint; insufficient coverage leaves a question type "
            "unverified and cannot establish a future population error rate."
        ),
    )


# 7. check_extraction_gate
def check_extraction_gate(
    report: ExtractionReport,
    acceptance_policy: AcceptancePolicy,
) -> GateDecision:
    """Enforce zero wrong associations and zero unflagged mark-changing errors."""
    strat = acceptance_policy.primary_strategy
    if strat not in report.strategies:
        return GateDecision(
            passed=False,
            status="blocked",
            strategy_checked=strat,
            blockers=(f"Primary strategy '{strat}' missing from extraction report",),
            unverified_question_types=tuple(sorted(ALLOWED_QUESTION_TYPES)),
        )

    m = report.strategies[strat]
    blockers: list[str] = []

    if m.wrong_student_associations > 0:
        blockers.append(f"Observed {m.wrong_student_associations} wrong student association(s)")
    if m.wrong_page_associations > 0:
        blockers.append(f"Observed {m.wrong_page_associations} wrong/omitted page association(s)")
    if m.wrong_question_associations > 0:
        blockers.append(f"Observed {m.wrong_question_associations} wrong question association(s)")
    if m.unflagged_critical_errors > 0:
        blockers.append(f"Observed {m.unflagged_critical_errors} unflagged mark-changing error(s)")
    if m.pending_disputes > 0:
        blockers.append(f"{m.pending_disputes} disputed discrepancy(ies) still pending adjudication")
    if m.review_minutes > acceptance_policy.max_tutor_review_minutes:
        blockers.append(
            f"Tutor review time {m.review_minutes:.1f}m exceeds cap {acceptance_policy.max_tutor_review_minutes:.1f}m"
        )

    unverified: list[str] = []
    for qtype, min_count in sorted(acceptance_policy.min_samples_per_type.items()):
        observed = m.denominators_by_type.get(qtype, 0)
        if observed < min_count:
            unverified.append(qtype)

    passed = len(blockers) == 0
    return GateDecision(
        passed=passed,
        status="pass" if passed else "blocked",
        strategy_checked=strat,
        blockers=tuple(blockers),
        unverified_question_types=tuple(unverified),
    )


def save_extraction_evaluation(
    db: DatabaseService,
    scope: Scope,
    report: ExtractionReport,
    gate: GateDecision,
    *,
    exam_id: str | None = None,
) -> str:
    """Persist Stage 06A extraction evaluation run and gate verdict in PostgreSQL."""
    eval_run_id = f"exteval_{uuid.uuid4().hex[:12]}"
    with db.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO extraction_evaluations "
                "(eval_run_id, centre_id, exam_id, split_name, mode, gate_passed, status, report_json) "
                "VALUES (:erid, :cid, :eid, :sname, :mode, :passed, :status, CAST(:rjson AS jsonb))"
            ),
            {
                "erid": eval_run_id,
                "cid": scope.centre_id,
                "eid": exam_id,
                "sname": report.split_name,
                "mode": report.mode,
                "passed": gate.passed,
                "status": gate.status,
                "rjson": json.dumps({"report": report.to_dict(), "gate": gate.to_dict()}),
            },
        )
    return eval_run_id
