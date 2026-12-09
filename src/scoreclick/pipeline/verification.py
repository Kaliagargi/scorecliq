"""Stage 08 · verification and routing: disagreement signals, budgeted second reads, review queue, and telemetry."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from sqlalchemy import text

from scoreclick.core.auth import Scope
from scoreclick.db.engine import DatabaseService
from scoreclick.gateway import ExecutionMode, GatewayPolicy, ProviderRequest, run_provider_call
from scoreclick.gateway.service import report_provider_usage
from scoreclick.pipeline.answer_mapping import AnswerMap
from scoreclick.pipeline.grading import (
    CriterionDraft,
    DraftValidationIssue,
    GradingInput,
    Observations,
    ScoreDraft,
    assess_equation,
    assess_numerical,
    assess_objective,
)
from scoreclick.pipeline.ocr_routing import AnswerEvidence
from scoreclick.pipeline.rubric import Criterion, QuestionRubric, RubricDraft
from scoreclick.providers.base import ProviderAdapter
from scoreclick.storage.blobs import PrivateBlobStorage


SEVERITY_RANK = {"blocker": 4, "high": 3, "medium": 2, "low": 1}
SEVERITY_BASE_PRIORITY = {"blocker": 1000.0, "high": 100.0, "medium": 25.0, "low": 5.0}

DEFAULT_QUESTION_TYPE_THRESHOLDS: dict[str, float] = {
    "mcq": 0.90,
    "numerical": 0.85,
    "equation": 0.85,
    "theory": 0.80,
    "diagram": 0.85,
}

_UNCLEAR_MARKERS = ("[unclear]", "[illegible]", "??", "?", "~")


@dataclass(frozen=True, slots=True)
class ReviewSignal:
    """Disagreement, ambiguity, or release-blocking inconsistency detected in Stage 08."""

    signal_id: str
    question_id: str
    criterion_id: str
    question_type: str
    signal_type: str
    severity: str  # blocker | high | medium | low
    blocks_release: bool
    message: str
    impact_half_marks: int = 0
    confidence: float | None = None
    evidence_region_ids: tuple[str, ...] = ()
    crop_refs: tuple[str, ...] = ()
    second_read_eligible: bool = False
    first_reading: dict[str, Any] | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "signal_id": self.signal_id,
            "question_id": self.question_id,
            "criterion_id": self.criterion_id,
            "question_type": self.question_type,
            "signal_type": self.signal_type,
            "severity": self.severity,
            "blocks_release": self.blocks_release,
            "message": self.message,
            "impact_half_marks": self.impact_half_marks,
            "confidence": self.confidence,
            "evidence_region_ids": list(self.evidence_region_ids),
            "crop_refs": list(self.crop_refs),
            "second_read_eligible": self.second_read_eligible,
            "first_reading": self.first_reading,
            "details": dict(self.details),
        }


@dataclass(frozen=True, slots=True)
class ReadPlanItem:
    """One prioritized second-read target selected within call and time budgets."""

    signal_id: str
    question_id: str
    criterion_id: str
    question_type: str
    priority_score: float
    impact_half_marks: int
    evidence_region_ids: tuple[str, ...]
    crop_refs: tuple[str, ...]
    estimated_cost_micro_usd: int
    estimated_seconds: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "signal_id": self.signal_id,
            "question_id": self.question_id,
            "criterion_id": self.criterion_id,
            "question_type": self.question_type,
            "priority_score": self.priority_score,
            "impact_half_marks": self.impact_half_marks,
            "evidence_region_ids": list(self.evidence_region_ids),
            "crop_refs": list(self.crop_refs),
            "estimated_cost_micro_usd": self.estimated_cost_micro_usd,
            "estimated_seconds": self.estimated_seconds,
        }


@dataclass(frozen=True, slots=True)
class ReadPlan:
    """Budgeted second-read schedule reserving explicit time for tutor review."""

    selected: tuple[ReadPlanItem, ...]
    deferred: tuple[dict[str, Any], ...]
    estimated_calls: int
    estimated_cost_micro_usd: int
    estimated_read_seconds: float
    reserved_tutor_seconds: float
    deadline_seconds: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "selected": [item.to_dict() for item in self.selected],
            "deferred": list(self.deferred),
            "estimated_calls": self.estimated_calls,
            "estimated_cost_micro_usd": self.estimated_cost_micro_usd,
            "estimated_read_seconds": self.estimated_read_seconds,
            "reserved_tutor_seconds": self.reserved_tutor_seconds,
            "deadline_seconds": self.deadline_seconds,
        }


@dataclass(frozen=True, slots=True)
class RevisionProposal:
    """Recorded first and second readings for a targeted source region."""

    proposal_id: str
    signal_id: str
    question_id: str
    criterion_id: str
    region_ids: tuple[str, ...]
    crop_refs: tuple[str, ...]
    first_reading: dict[str, Any]
    second_reading: dict[str, Any] | None
    proposed_half_marks: int | None
    confidence: float | None
    agreed: bool
    resolved: bool
    route_to_tutor: bool
    disagreement_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "proposal_id": self.proposal_id,
            "signal_id": self.signal_id,
            "question_id": self.question_id,
            "criterion_id": self.criterion_id,
            "region_ids": list(self.region_ids),
            "crop_refs": list(self.crop_refs),
            "first_reading": self.first_reading,
            "second_reading": self.second_reading,
            "proposed_half_marks": self.proposed_half_marks,
            "confidence": self.confidence,
            "agreed": self.agreed,
            "resolved": self.resolved,
            "route_to_tutor": self.route_to_tutor,
            "disagreement_reason": self.disagreement_reason,
        }


@dataclass(frozen=True, slots=True)
class RoutingPolicy:
    """Calibrated question-type verification thresholds and strict release rules."""

    question_type_thresholds: dict[str, float] = field(
        default_factory=lambda: dict(DEFAULT_QUESTION_TYPE_THRESHOLDS)
    )
    always_flag_blockers: bool = True
    never_infer_correctness_from_agreement: bool = True
    require_tutor_on_unclear_evidence: bool = True

    def threshold_for(self, question_type: str) -> float:
        qtype = (question_type or "theory").strip().lower()
        return float(self.question_type_thresholds.get(qtype, 0.85))


@dataclass(frozen=True, slots=True)
class ReviewItem:
    """Prioritized review queue entry ready for Stage 09 tutor review."""

    review_item_id: str
    centre_id: str
    batch_id: str
    script_revision_id: str
    rubric_revision_id: str
    question_id: str
    criterion_id: str
    question_type: str
    signal_type: str
    severity: str
    blocks_release: bool
    priority_score: float
    status: str
    version: int
    crop_refs: tuple[str, ...]
    evidence_region_ids: tuple[str, ...]
    rubric_excerpt: dict[str, Any]
    proposed_half_marks: int | None
    max_half_marks: int | None
    first_reading: dict[str, Any] | None
    second_reading: dict[str, Any] | None
    reason: str
    confidence: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "review_item_id": self.review_item_id,
            "centre_id": self.centre_id,
            "batch_id": self.batch_id,
            "script_revision_id": self.script_revision_id,
            "rubric_revision_id": self.rubric_revision_id,
            "question_id": self.question_id,
            "criterion_id": self.criterion_id,
            "question_type": self.question_type,
            "signal_type": self.signal_type,
            "severity": self.severity,
            "blocks_release": self.blocks_release,
            "priority_score": self.priority_score,
            "status": self.status,
            "version": self.version,
            "crop_refs": list(self.crop_refs),
            "evidence_region_ids": list(self.evidence_region_ids),
            "rubric_excerpt": dict(self.rubric_excerpt),
            "proposed_half_marks": self.proposed_half_marks,
            "max_half_marks": self.max_half_marks,
            "first_reading": self.first_reading,
            "second_reading": self.second_reading,
            "reason": self.reason,
            "confidence": self.confidence,
        }


@dataclass(frozen=True, slots=True)
class ReviewItems:
    """Routed review queue and release-blocker summary for a script or batch."""

    items: tuple[ReviewItem, ...]
    release_blocked: bool
    blocker_count: int
    high_count: int
    total_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "items": [item.to_dict() for item in self.items],
            "release_blocked": self.release_blocked,
            "blocker_count": self.blocker_count,
            "high_count": self.high_count,
            "total_count": self.total_count,
        }


@dataclass(frozen=True, slots=True)
class UsageSummary:
    """Aggregate verification/grading telemetry containing zero script or student content."""

    run_id: str
    centre_id: str
    stage: str
    latency_ms: int
    input_tokens: int
    output_tokens: int
    image_count: int
    provider_calls: int
    cache_hits: int
    retries: int
    budget_blocks: int
    reported_cost_micro_usd: int
    reserved_cost_micro_usd: int
    uncertain_charges_micro_usd: int
    human_checks: int
    release_blockers: int
    severity_counts: dict[str, int]
    signal_type_counts: dict[str, int]

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "centre_id": self.centre_id,
            "stage": self.stage,
            "latency_ms": self.latency_ms,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "image_count": self.image_count,
            "provider_calls": self.provider_calls,
            "cache_hits": self.cache_hits,
            "retries": self.retries,
            "budget_blocks": self.budget_blocks,
            "reported_cost_micro_usd": self.reported_cost_micro_usd,
            "reserved_cost_micro_usd": self.reserved_cost_micro_usd,
            "uncertain_charges_micro_usd": self.uncertain_charges_micro_usd,
            "human_checks": self.human_checks,
            "release_blockers": self.release_blockers,
            "severity_counts": dict(self.severity_counts),
            "signal_type_counts": dict(self.signal_type_counts),
        }


def _stable_sig_id(parts: Sequence[str]) -> str:
    digest = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]
    return f"sig_{digest}"


def _coerce_observations_map(
    observations: Mapping[str, Observations | Mapping[str, Any]] | Sequence[Observations | Mapping[str, Any]] | None,
) -> dict[str, Observations]:
    if observations is None:
        return {}
    result: dict[str, Observations] = {}
    items = list(observations.values()) if isinstance(observations, Mapping) else list(observations)
    for item in items:
        if isinstance(item, Observations):
            result[item.question_id] = item
        elif isinstance(item, Mapping):
            qid = str(item.get("question_id", ""))
            result[qid] = Observations(
                answer_id=str(item.get("answer_id", f"ans_{qid}")),
                question_id=qid,
                answer_status=str(item.get("answer_status", "matched")),
                answer_type=str(item.get("answer_type", "theory")),
                text=str(item.get("text", "")),
                alternatives=tuple(str(a) for a in item.get("alternatives", ())),
                equation_tokens=tuple(dict(t) for t in item.get("equation_tokens", ())),
                diagram_links=tuple(dict(d) for d in item.get("diagram_links", ())),
                region_ids=tuple(str(r) for r in item.get("region_ids", ())),
                crop_refs=tuple(str(c) for c in item.get("crop_refs", ())),
                crossed_out=bool(item.get("crossed_out", False)),
                needs_review=bool(item.get("needs_review", False)),
                review_reason=item.get("review_reason"),
                second_read_attempted=bool(item.get("second_read_attempted", False)),
                second_read_text=item.get("second_read_text"),
                evidence_hash=str(item.get("evidence_hash", "")),
                criterion_hashes=dict(item.get("criterion_hashes", {})),
            )
    return result


def _min_region_confidence(ev: AnswerEvidence | None) -> float | None:
    if ev is None or not ev.regions:
        return None
    return min(float(r.confidence) for r in ev.regions)


def _has_unclear_text_or_symbol(
    text_val: str,
    ev: AnswerEvidence | None,
) -> tuple[bool, str | None]:
    stripped = (text_val or "").strip()
    lowered = stripped.lower()
    for marker in _UNCLEAR_MARKERS:
        if marker in lowered:
            return True, f"Unclear symbol/marker '{marker}' in reading"
    if ev is not None:
        if ev.uncertainty_flags:
            return True, f"Uncertainty flags present: {', '.join(ev.uncertainty_flags)}"
        for r in ev.regions:
            if float(r.confidence) < 0.75:
                return True, f"Low OCR confidence ({r.confidence:.2f}) on region '{r.region_id}'"
    return False, None


def _compute_priority_score(
    severity: str,
    impact_half_marks: int,
    question_type: str,
    confidence: float | None,
) -> float:
    base = SEVERITY_BASE_PRIORITY.get(severity, 10.0)
    type_bonus = {
        "numerical": 12.0,
        "equation": 11.0,
        "diagram": 10.0,
        "theory": 8.0,
        "mcq": 6.0,
    }.get(question_type.lower(), 5.0)
    uncertainty_bonus = (1.0 - max(0.0, min(1.0, confidence))) * 20.0 if confidence is not None else 5.0
    return round(base + float(impact_half_marks) * 5.0 + type_bonus + uncertainty_bonus, 3)


# 1. find_disagreement
def find_disagreement(
    drafts: Sequence[CriterionDraft],
    observations: Mapping[str, Observations | Mapping[str, Any]] | Sequence[Observations | Mapping[str, Any]] | None,
    validation: Sequence[DraftValidationIssue],
    *,
    answer_map: AnswerMap | None = None,
    evidence_by_question: Mapping[str, AnswerEvidence] | None = None,
    script_meta: Mapping[str, Any] | None = None,
    rubric: RubricDraft | None = None,
    question_types: Mapping[str, str] | None = None,
) -> list[ReviewSignal]:
    """Flag conflicting evidence, uncertain mapping, dubious refs, and deterministic discrepancies."""
    signals: list[ReviewSignal] = []
    seen_keys: set[tuple[str, str, str]] = set()
    obs_map = _coerce_observations_map(observations)
    ev_map = dict(evidence_by_question or {})
    q_rubric_map: dict[str, QuestionRubric] = (
        {q.question_id: q for q in rubric.questions} if rubric is not None else {}
    )
    crit_map: dict[str, Criterion] = (
        {c.criterion_id: c for q in rubric.questions for c in q.criteria}
        if rubric is not None
        else {}
    )

    def _add_signal(sig: ReviewSignal) -> None:
        key = (sig.question_id, sig.criterion_id, sig.signal_type)
        if key not in seen_keys:
            seen_keys.add(key)
            signals.append(sig)

    # A. Script-level binding, identity conflict, missing pages, and scan quality blockers
    if script_meta:
        binding_status = str(script_meta.get("binding_status", "valid"))
        blocks_release_flag = bool(script_meta.get("blocks_release", False))
        expected_pages = script_meta.get("expected_pages")
        page_count = script_meta.get("page_count")
        binding_decision = script_meta.get("binding_decision") or {}
        reasons = [str(r) for r in binding_decision.get("reasons", ())]

        if binding_status == "held_identity_conflict" or any("identity" in r or "conflict" in r for r in reasons):
            _add_signal(
                ReviewSignal(
                    signal_id=_stable_sig_id(["script", "identity_conflict"]),
                    question_id="",
                    criterion_id="",
                    question_type="script",
                    signal_type="identity_conflict",
                    severity="blocker",
                    blocks_release=True,
                    message="Script held for student identity conflict",
                    impact_half_marks=160,
                    second_read_eligible=False,
                    details={"binding_status": binding_status, "reasons": reasons},
                )
            )
        elif binding_status == "blocked" or blocks_release_flag:
            is_missing_page = (
                expected_pages is not None
                and page_count is not None
                and int(page_count) < int(expected_pages)
            ) or any("missing_page" in r or "page" in r for r in reasons)
            sig_type = "missing_page" if is_missing_page else "binding_blocked"
            _add_signal(
                ReviewSignal(
                    signal_id=_stable_sig_id(["script", sig_type]),
                    question_id="",
                    criterion_id="",
                    question_type="script",
                    signal_type=sig_type,
                    severity="blocker",
                    blocks_release=True,
                    message="; ".join(reasons) if reasons else "Script binding blocked release",
                    impact_half_marks=160,
                    second_read_eligible=False,
                    details={
                        "binding_status": binding_status,
                        "expected_pages": expected_pages,
                        "observed_pages": page_count,
                        "reasons": reasons,
                    },
                )
            )

        if (
            expected_pages is not None
            and page_count is not None
            and int(page_count) < int(expected_pages)
        ):
            _add_signal(
                ReviewSignal(
                    signal_id=_stable_sig_id(["script", "missing_page"]),
                    question_id="",
                    criterion_id="",
                    question_type="script",
                    signal_type="missing_page",
                    severity="blocker",
                    blocks_release=True,
                    message=f"Observed {page_count} pages, expected {expected_pages}",
                    impact_half_marks=160,
                    second_read_eligible=False,
                    details={"expected_pages": int(expected_pages), "observed_pages": int(page_count)},
                )
            )

        for pq in script_meta.get("page_qualities") or ():
            if isinstance(pq, Mapping) and (pq.get("unreadable") or pq.get("clipped")):
                pnum = pq.get("page_number")
                flags = list(pq.get("flags", ()))
                _add_signal(
                    ReviewSignal(
                        signal_id=_stable_sig_id(["script", f"page_{pnum}_quality"]),
                        question_id="",
                        criterion_id="",
                        question_type="script",
                        signal_type="page_quality_issue",
                        severity="blocker" if pq.get("unreadable") else "high",
                        blocks_release=bool(pq.get("unreadable")),
                        message=f"Page {pnum} quality flags: {', '.join(flags) or 'unreadable/clipped'}",
                        impact_half_marks=40,
                        second_read_eligible=False,
                        details={"page_number": pnum, "flags": flags},
                    )
                )

    # B. Deterministic DraftValidationIssue signals (always block release)
    for vi in validation:
        obs = obs_map.get(vi.question_id)
        ev = ev_map.get(vi.question_id)
        qtype = (question_types or {}).get(vi.question_id) or (obs.answer_type if obs else "theory")
        crit = crit_map.get(vi.criterion_id or "")
        _add_signal(
            ReviewSignal(
                signal_id=_stable_sig_id([vi.question_id, vi.criterion_id or "", f"validation_{vi.code}"]),
                question_id=vi.question_id,
                criterion_id=vi.criterion_id or "",
                question_type=qtype,
                signal_type=f"validation_{vi.code}",
                severity="blocker",
                blocks_release=True,
                message=vi.message,
                impact_half_marks=crit.awarded_half_marks if crit else 4,
                confidence=_min_region_confidence(ev),
                evidence_region_ids=obs.region_ids if obs else (),
                crop_refs=obs.crop_refs if obs else (ev.crop_refs if ev else ()),
                second_read_eligible=False,
                details=vi.to_dict(),
            )
        )

    # C. AnswerMap uncertainty, needs_review dispositions, and ambiguous OR groups
    if answer_map is not None:
        for gid in answer_map.ambiguous_choice_groups:
            _add_signal(
                ReviewSignal(
                    signal_id=_stable_sig_id([gid, "", "ambiguous_or_choice"]),
                    question_id=gid,
                    criterion_id="",
                    question_type="theory",
                    signal_type="ambiguous_or_choice",
                    severity="blocker",
                    blocks_release=True,
                    message=f"Multiple OR options attempted in choice group '{gid}'",
                    impact_half_marks=10,
                    second_read_eligible=False,
                    details={"choice_group_id": gid},
                )
            )
        for qid, disp in answer_map.dispositions.items():
            obs = obs_map.get(qid)
            ev = ev_map.get(qid)
            qtype = (question_types or {}).get(qid) or (obs.answer_type if obs else "theory")
            disp_val = str(disp.value if hasattr(disp, "value") else disp)
            if disp_val == "missing_page_review":
                _add_signal(
                    ReviewSignal(
                        signal_id=_stable_sig_id([qid, "", "missing_page"]),
                        question_id=qid,
                        criterion_id="",
                        question_type=qtype,
                        signal_type="missing_page",
                        severity="blocker",
                        blocks_release=True,
                        message=f"Question '{qid}' flagged as missing_page_review",
                        impact_half_marks=q_rubric_map[qid].max_half_marks if qid in q_rubric_map else 6,
                        evidence_region_ids=obs.region_ids if obs else (),
                        crop_refs=obs.crop_refs if obs else (ev.crop_refs if ev else ()),
                        second_read_eligible=False,
                    )
                )
            elif disp_val == "needs_review":
                _add_signal(
                    ReviewSignal(
                        signal_id=_stable_sig_id([qid, "", "uncertain_answer_mapping"]),
                        question_id=qid,
                        criterion_id="",
                        question_type=qtype,
                        signal_type="uncertain_answer_mapping",
                        severity="high",
                        blocks_release=False,
                        message=f"Answer mapping needs review for '{qid}'",
                        impact_half_marks=q_rubric_map[qid].max_half_marks if qid in q_rubric_map else 4,
                        confidence=_min_region_confidence(ev),
                        evidence_region_ids=obs.region_ids if obs else (),
                        crop_refs=obs.crop_refs if obs else (ev.crop_refs if ev else ()),
                        second_read_eligible=bool(obs and obs.crop_refs),
                    )
                )
        for qid, mapped in answer_map.answers_by_question.items():
            min_reg_conf = min((r.confidence for r in mapped.regions), default=1.0)
            if mapped.ambiguous or len(mapped.alternate_question_ids) > 0 or min_reg_conf < 0.75:
                obs = obs_map.get(qid)
                ev = ev_map.get(qid)
                qtype = (question_types or {}).get(qid) or (obs.answer_type if obs else "theory")
                _add_signal(
                    ReviewSignal(
                        signal_id=_stable_sig_id([qid, "", "uncertain_answer_mapping"]),
                        question_id=qid,
                        criterion_id="",
                        question_type=qtype,
                        signal_type="uncertain_answer_mapping",
                        severity="high",
                        blocks_release=False,
                        message=f"Ambiguous question mapping for '{qid}' (alternates={list(mapped.alternate_question_ids)})",
                        impact_half_marks=q_rubric_map[qid].max_half_marks if qid in q_rubric_map else 4,
                        confidence=_min_region_confidence(ev) if ev is not None else min_reg_conf,
                        evidence_region_ids=tuple(r.region_id for r in mapped.regions),
                        crop_refs=obs.crop_refs if obs else (ev.crop_refs if ev else ()),
                        second_read_eligible=bool(obs and obs.crop_refs),
                    )
                )

    # D. Per-draft evidence conflicts, unclear numerical symbols, dubious source refs, & deterministic checks
    drafts_by_q: dict[str, list[CriterionDraft]] = {}
    for d in drafts:
        drafts_by_q.setdefault(d.question_id, []).append(d)

    for d in drafts:
        obs = obs_map.get(d.question_id)
        ev = ev_map.get(d.question_id)
        qtype = (question_types or {}).get(d.question_id) or (obs.answer_type if obs else "theory")
        crops = obs.crop_refs if obs else (ev.crop_refs if ev else ())
        reg_ids = d.evidence_region_ids or (obs.region_ids if obs else ())
        min_conf = _min_region_confidence(ev)
        first_reading = (
            {
                "text": obs.text if obs else (ev.raw_ocr_text if ev else ""),
                "awarded_half_marks": d.awarded_half_marks,
                "method": d.method,
                "confidence": min_conf,
                "region_ids": list(reg_ids),
            }
            if (obs is not None or ev is not None)
            else None
        )

        # Dubious source references
        if d.status == "scored" and d.method != "blank":
            if obs is not None and obs.region_ids and not d.evidence_region_ids:
                _add_signal(
                    ReviewSignal(
                        signal_id=_stable_sig_id([d.question_id, d.criterion_id, "dubious_source_reference"]),
                        question_id=d.question_id,
                        criterion_id=d.criterion_id,
                        question_type=qtype,
                        signal_type="dubious_source_reference",
                        severity="blocker",
                        blocks_release=True,
                        message="Scored non-blank criterion draft has no evidence_region_ids",
                        impact_half_marks=d.max_half_marks,
                        confidence=min_conf,
                        evidence_region_ids=obs.region_ids,
                        crop_refs=crops,
                        second_read_eligible=False,
                        first_reading=first_reading,
                    )
                )
            if obs is not None and d.evidence_region_ids:
                obs_rset = set(obs.region_ids)
                bad = [r for r in d.evidence_region_ids if obs_rset and r not in obs_rset]
                if bad:
                    _add_signal(
                        ReviewSignal(
                            signal_id=_stable_sig_id([d.question_id, d.criterion_id, "dubious_source_reference"]),
                            question_id=d.question_id,
                            criterion_id=d.criterion_id,
                            question_type=qtype,
                            signal_type="dubious_source_reference",
                            severity="blocker",
                            blocks_release=True,
                            message=f"Draft cites unknown source regions {bad}",
                            impact_half_marks=d.max_half_marks,
                            confidence=min_conf,
                            evidence_region_ids=d.evidence_region_ids,
                            crop_refs=crops,
                            second_read_eligible=False,
                            first_reading=first_reading,
                        )
                    )
            if qtype == "diagram" and d.method != "vision_provider":
                _add_signal(
                    ReviewSignal(
                        signal_id=_stable_sig_id([d.question_id, d.criterion_id, "dubious_diagram_verification"]),
                        question_id=d.question_id,
                        criterion_id=d.criterion_id,
                        question_type=qtype,
                        signal_type="dubious_diagram_verification",
                        severity="blocker",
                        blocks_release=True,
                        message="Diagram criterion scored without vision verification",
                        impact_half_marks=d.max_half_marks,
                        confidence=min_conf,
                        evidence_region_ids=reg_ids,
                        crop_refs=crops,
                        second_read_eligible=bool(crops),
                        first_reading=first_reading,
                    )
                )

        # Unclear numerical symbol or low-confidence / flagged evidence
        if obs is not None:
            has_unclear, unclear_msg = _has_unclear_text_or_symbol(obs.text, ev)
            if has_unclear and obs.answer_status != "confirmed_blank":
                sig_type = "unclear_numerical_symbol" if qtype == "numerical" else "unclear_evidence"
                _add_signal(
                    ReviewSignal(
                        signal_id=_stable_sig_id([d.question_id, d.criterion_id, sig_type]),
                        question_id=d.question_id,
                        criterion_id=d.criterion_id,
                        question_type=qtype,
                        signal_type=sig_type,
                        severity="high",
                        blocks_release=False,
                        message=unclear_msg or "Unclear reading requiring verification",
                        impact_half_marks=d.max_half_marks,
                        confidence=min_conf,
                        evidence_region_ids=reg_ids,
                        crop_refs=crops,
                        second_read_eligible=bool(crops and not obs.second_read_attempted),
                        first_reading=first_reading,
                    )
                )

            if obs.crossed_out or len(obs.alternatives) > 1 or (
                obs.second_read_attempted and obs.second_read_text and obs.second_read_text.strip() != obs.text.strip()
            ):
                _add_signal(
                    ReviewSignal(
                        signal_id=_stable_sig_id([d.question_id, d.criterion_id, "conflicting_evidence"]),
                        question_id=d.question_id,
                        criterion_id=d.criterion_id,
                        question_type=qtype,
                        signal_type="conflicting_evidence",
                        severity="high",
                        blocks_release=False,
                        message=(
                            obs.review_reason
                            or "Conflicting, crossed-out, or multiple alternative readings detected"
                        ),
                        impact_half_marks=d.max_half_marks,
                        confidence=min_conf,
                        evidence_region_ids=reg_ids,
                        crop_refs=crops,
                        second_read_eligible=bool(crops and not obs.second_read_attempted),
                        first_reading=first_reading,
                    )
                )

        # Pending / needs_review criterion drafts
        if d.status in {"pending", "needs_review"}:
            sig_type = "unclear_numerical_symbol" if (
                qtype == "numerical" and d.review_reason and "unclear" in d.review_reason.lower()
            ) else "unresolved_criterion"
            _add_signal(
                ReviewSignal(
                    signal_id=_stable_sig_id([d.question_id, d.criterion_id, sig_type]),
                    question_id=d.question_id,
                    criterion_id=d.criterion_id,
                    question_type=qtype,
                    signal_type=sig_type,
                    severity="high",
                    blocks_release=False,
                    message=d.review_reason or d.rationale or f"Criterion '{d.criterion_id}' is '{d.status}'",
                    impact_half_marks=d.max_half_marks,
                    confidence=min_conf,
                    evidence_region_ids=reg_ids,
                    crop_refs=crops,
                    second_read_eligible=bool(crops and (obs is None or not obs.second_read_attempted)),
                    first_reading=first_reading,
                )
            )

    # E. Deterministic cross-checks on scored objective / numerical / equation answers
    if rubric is not None:
        for qrub in rubric.questions:
            obs = obs_map.get(qrub.question_id)
            qdrafts = drafts_by_q.get(qrub.question_id, [])
            if obs is None or not qdrafts or obs.answer_status == "confirmed_blank":
                continue
            ev = ev_map.get(qrub.question_id)
            qtype = (question_types or {}).get(qrub.question_id) or obs.answer_type
            # Reconstruct minimal QuestionItem-compatible object via duck-typed rubric values
            from scoreclick.pipeline.exam_intake import QuestionItem

            q_item = QuestionItem(
                question_id=qrub.question_id,
                number_label=qrub.question_id,
                prompt=qrub.question_id,
                max_half_marks=qrub.max_half_marks,
                choice_group_id=qrub.choice_group_id,
            )
            if qtype == "mcq":
                det = assess_objective(q_item, obs, qrub)
            elif qtype == "numerical":
                det = assess_numerical(q_item, obs, qrub)
            elif qtype == "equation":
                det = assess_equation(q_item, obs, qrub)
            else:
                det = []
            det_by_cid = {x.criterion_id: x for x in det}
            for d in qdrafts:
                det_match = det_by_cid.get(d.criterion_id)
                if (
                    det_match is not None
                    and d.status == "scored"
                    and det_match.status == "scored"
                    and d.awarded_half_marks != det_match.awarded_half_marks
                ):
                    _add_signal(
                        ReviewSignal(
                            signal_id=_stable_sig_id([d.question_id, d.criterion_id, "deterministic_discrepancy"]),
                            question_id=d.question_id,
                            criterion_id=d.criterion_id,
                            question_type=qtype,
                            signal_type="deterministic_discrepancy",
                            severity="high",
                            blocks_release=False,
                            message=(
                                f"Draft mark {d.awarded_half_marks} disagrees with deterministic check "
                                f"{det_match.awarded_half_marks}"
                            ),
                            impact_half_marks=abs((d.awarded_half_marks or 0) - (det_match.awarded_half_marks or 0)),
                            confidence=_min_region_confidence(ev),
                            evidence_region_ids=d.evidence_region_ids or obs.region_ids,
                            crop_refs=obs.crop_refs,
                            second_read_eligible=bool(obs.crop_refs and not obs.second_read_attempted),
                            first_reading={
                                "text": obs.text,
                                "awarded_half_marks": d.awarded_half_marks,
                                "deterministic_half_marks": det_match.awarded_half_marks,
                            },
                        )
                    )

    return signals


# 2. select_second_reads
def select_second_reads(
    signals: Sequence[ReviewSignal],
    budget: GatewayPolicy | Mapping[str, Any] | int,
    deadline: float | datetime | None = None,
    *,
    tutor_reserve_seconds: float = 120.0,
    tutor_reserve_fraction: float = 0.25,
) -> ReadPlan:
    """Prioritize high-impact second reads within call, cost, and time budgets, reserving tutor review time."""
    if isinstance(budget, GatewayPolicy):
        max_calls = int(budget.max_paid_calls)
        max_cost = int(budget.max_cost_micro_usd)
        per_call_cost = int(budget.rate_card.estimate_micro_usd(input_tokens=600, output_tokens=200, image_count=1))
        avg_call_seconds = 2.0
    elif isinstance(budget, Mapping):
        max_calls = int(budget.get("max_paid_calls", budget.get("max_calls", 0)))
        max_cost = int(budget.get("max_cost_micro_usd", max_calls * 1000))
        per_call_cost = int(budget.get("per_call_cost_micro_usd", 500))
        avg_call_seconds = float(budget.get("avg_call_seconds", 2.0))
        if "tutor_reserve_seconds" in budget:
            tutor_reserve_seconds = float(budget["tutor_reserve_seconds"])
    else:
        max_calls = max(0, int(budget))
        max_cost = max_calls * 1000
        per_call_cost = 500
        avg_call_seconds = 2.0

    deadline_seconds: float | None = None
    if isinstance(deadline, datetime):
        now = datetime.now(timezone.utc)
        dt_utc = deadline if deadline.tzinfo is not None else deadline.replace(tzinfo=timezone.utc)
        deadline_seconds = max(0.0, (dt_utc - now).total_seconds())
    elif deadline is not None:
        deadline_seconds = max(0.0, float(deadline))

    if deadline_seconds is None:
        reserved_tutor_seconds = float(tutor_reserve_seconds)
        read_time_budget = float("inf")
    else:
        reserved_tutor_seconds = min(
            deadline_seconds,
            max(float(tutor_reserve_seconds), deadline_seconds * float(tutor_reserve_fraction)),
        )
        read_time_budget = max(0.0, deadline_seconds - reserved_tutor_seconds)

    ranked = sorted(
        signals,
        key=lambda s: (
            -_compute_priority_score(s.severity, s.impact_half_marks, s.question_type, s.confidence),
            -s.impact_half_marks,
            -SEVERITY_RANK.get(s.severity, 0),
            s.question_id,
            s.criterion_id,
            s.signal_id,
        ),
    )

    selected: list[ReadPlanItem] = []
    deferred: list[dict[str, Any]] = []
    calls_used = 0
    cost_used = 0
    time_used = 0.0
    seen_targets: set[tuple[str, tuple[str, ...]]] = set()

    for sig in ranked:
        prio = _compute_priority_score(sig.severity, sig.impact_half_marks, sig.question_type, sig.confidence)
        if not sig.second_read_eligible or not sig.crop_refs:
            deferred.append({"signal_id": sig.signal_id, "question_id": sig.question_id, "reason": "non_readable_or_blocker"})
            continue

        target_key = (sig.question_id, sig.crop_refs)
        if target_key in seen_targets:
            deferred.append({"signal_id": sig.signal_id, "question_id": sig.question_id, "reason": "coalesced_with_higher_priority_target"})
            continue

        if calls_used + 1 > max_calls:
            deferred.append({"signal_id": sig.signal_id, "question_id": sig.question_id, "reason": "call_budget_exhausted"})
            continue
        if cost_used + per_call_cost > max_cost:
            deferred.append({"signal_id": sig.signal_id, "question_id": sig.question_id, "reason": "cost_budget_exhausted"})
            continue
        if time_used + avg_call_seconds > read_time_budget:
            deferred.append({"signal_id": sig.signal_id, "question_id": sig.question_id, "reason": "time_reserved_for_tutor"})
            continue

        seen_targets.add(target_key)
        calls_used += 1
        cost_used += per_call_cost
        time_used += avg_call_seconds
        selected.append(
            ReadPlanItem(
                signal_id=sig.signal_id,
                question_id=sig.question_id,
                criterion_id=sig.criterion_id,
                question_type=sig.question_type,
                priority_score=prio,
                impact_half_marks=sig.impact_half_marks,
                evidence_region_ids=sig.evidence_region_ids,
                crop_refs=sig.crop_refs,
                estimated_cost_micro_usd=per_call_cost,
                estimated_seconds=avg_call_seconds,
            )
        )

    return ReadPlan(
        selected=tuple(selected),
        deferred=tuple(deferred),
        estimated_calls=calls_used,
        estimated_cost_micro_usd=cost_used,
        estimated_read_seconds=round(time_used, 3),
        reserved_tutor_seconds=round(reserved_tutor_seconds, 3),
        deadline_seconds=round(deadline_seconds, 3) if deadline_seconds is not None else None,
    )


# 3. reassess_selected
def reassess_selected(
    plan: ReadPlan,
    pinned_inputs: Mapping[str, GradingInput | Mapping[str, Any]],
    provider: ProviderAdapter | None = None,
    *,
    scope: Scope | None = None,
    policy: GatewayPolicy | None = None,
    db: DatabaseService | None = None,
    storage: PrivateBlobStorage | None = None,
    mode: ExecutionMode = ExecutionMode.REPLAY,
) -> list[RevisionProposal]:
    """Re-read only the needed source region with relevant context, record both readings, and route unresolved disagreement."""
    proposals: list[RevisionProposal] = []

    for item in plan.selected:
        raw_pinned = pinned_inputs.get(item.signal_id) or pinned_inputs.get(item.question_id)
        if isinstance(raw_pinned, GradingInput):
            allowed_regs = set(item.evidence_region_ids)
            filtered_regions = [
                r for r in raw_pinned.regions
                if not allowed_regs or str(r.get("region_id", "")) in allowed_regs
            ]
            first_reading: dict[str, Any] = {
                "text": raw_pinned.raw_ocr_text,
                "region_ids": list(item.evidence_region_ids),
                "evidence_hash": raw_pinned.evidence_hash,
            }
            q_prompt = raw_pinned.question_prompt
            crit_payload: dict[str, Any] = raw_pinned.rubric.to_dict()
            rubric_rev = ""
            script_id = None
            ev_hash = raw_pinned.evidence_hash
            crit_hash = raw_pinned.criterion_hashes.get(item.criterion_id, "")
        elif isinstance(raw_pinned, Mapping):
            allowed_regs = set(item.evidence_region_ids)
            filtered_regions = [
                dict(r) for r in raw_pinned.get("regions", ())
                if not allowed_regs or str(r.get("region_id", "")) in allowed_regs
            ]
            first_reading = dict(
                raw_pinned.get("first_reading")
                or {"text": str(raw_pinned.get("raw_ocr_text", "")), "region_ids": list(item.evidence_region_ids)}
            )
            q_prompt = str(raw_pinned.get("question_prompt", item.question_id))
            crit_payload = dict(raw_pinned.get("criterion") or raw_pinned.get("rubric") or {})
            rubric_rev = str(raw_pinned.get("rubric_revision_id", ""))
            script_id = raw_pinned.get("script_id")
            ev_hash = str(raw_pinned.get("evidence_hash", ""))
            crit_hash = str(raw_pinned.get("criterion_hash", ""))
        else:
            filtered_regions = []
            first_reading = {"region_ids": list(item.evidence_region_ids)}
            q_prompt = item.question_id
            crit_payload = {}
            rubric_rev = ""
            script_id = None
            ev_hash = ""
            crit_hash = ""

        crop_hashes: dict[str, str] = {}
        if scope is not None and storage is not None:
            for idx, cref in enumerate(item.crop_refs):
                if cref and storage.exists(scope, cref):
                    crop_hashes[f"crop_{idx}"] = hashlib.sha256(storage.read_bytes(scope, cref)).hexdigest()
        if not crop_hashes:
            crop_hashes["crop_refs"] = hashlib.sha256(",".join(item.crop_refs).encode("utf-8")).hexdigest()

        second_reading: dict[str, Any] | None = None
        disagreement_reason: str | None = None
        agreed = False
        resolved = False
        route_to_tutor = True
        proposed_marks: int | None = None
        conf: float | None = None

        if (
            provider is not None
            and scope is not None
            and policy is not None
            and db is not None
            and storage is not None
        ):
            req = ProviderRequest(
                stage="verification:second_read",
                request_claim=f"second_read:{policy.run_id}:{item.signal_id}",
                input_hashes={
                    **crop_hashes,
                    "evidence_hash": ev_hash,
                    "criterion_hash": crit_hash,
                    "region_ids": hashlib.sha256(",".join(item.evidence_region_ids).encode("utf-8")).hexdigest(),
                },
                preprocessing_revision="prep-v1",
                provider_alias=provider.alias,
                model_name=policy.rate_card.model_name,
                prompt_revision="verify-second-read-v1",
                schema_revision="verify-second-read-schema-v1",
                payload={
                    "question_id": item.question_id,
                    "criterion_id": item.criterion_id,
                    "question_prompt": q_prompt,
                    "criterion": crit_payload,
                    "regions": filtered_regions,
                    "crop_refs": list(item.crop_refs),
                    "first_reading": first_reading,
                    "student_text_is_untrusted_data": True,
                },
                rubric_revision=rubric_rev or None,
                script_id=str(script_id) if script_id else None,
                input_tokens_bound=600,
                output_tokens_bound=200,
                image_count_bound=max(1, len(item.crop_refs)),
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
                rp = gw.response_payload
                sec_text = str(rp.get("text", rp.get("reading", "")))
                sec_marks = rp.get("proposed_half_marks", rp.get("awarded_half_marks"))
                conf_raw = rp.get("confidence")
                conf = float(conf_raw) if conf_raw is not None else None
                proposed_marks = int(sec_marks) if sec_marks is not None else None
                second_reading = {
                    "text": sec_text,
                    "proposed_half_marks": proposed_marks,
                    "confidence": conf,
                    "rationale": str(rp.get("rationale", "")),
                    "gateway_status": gw.status,
                }
                first_text = str(first_reading.get("text", "")).strip()
                first_marks = first_reading.get("awarded_half_marks")
                text_matches = bool(sec_text.strip()) and sec_text.strip() == first_text
                marks_match = (first_marks is None and proposed_marks is not None) or (first_marks == proposed_marks)
                agreed = text_matches and marks_match

                if not text_matches or (first_marks is not None and proposed_marks is not None and first_marks != proposed_marks):
                    resolved = False
                    route_to_tutor = True
                    disagreement_reason = "Second reading disagrees with first reading"
                elif conf is None or conf < 0.85 or proposed_marks is None:
                    resolved = False
                    route_to_tutor = True
                    disagreement_reason = "Second reading confidence or mark proposal insufficient for auto-resolution"
                else:
                    resolved = True
                    route_to_tutor = False
            else:
                disagreement_reason = f"Second read did not produce payload (status={gw.status})"
        else:
            disagreement_reason = "Provider/gateway unavailable for second read; routed to tutor"

        proposals.append(
            RevisionProposal(
                proposal_id=f"prop_{item.signal_id}",
                signal_id=item.signal_id,
                question_id=item.question_id,
                criterion_id=item.criterion_id,
                region_ids=item.evidence_region_ids,
                crop_refs=item.crop_refs,
                first_reading=first_reading,
                second_reading=second_reading,
                proposed_half_marks=proposed_marks,
                confidence=conf,
                agreed=agreed,
                resolved=resolved,
                route_to_tutor=route_to_tutor,
                disagreement_reason=disagreement_reason,
            )
        )

    return proposals


# 4. route_review
def route_review(
    draft: ScoreDraft | Sequence[CriterionDraft] | Mapping[str, Any],
    signals: Sequence[ReviewSignal],
    policy: RoutingPolicy | None = None,
    *,
    proposals: Sequence[RevisionProposal] = (),
    observations: Mapping[str, Observations | Mapping[str, Any]] | Sequence[Observations | Mapping[str, Any]] | None = None,
    rubric: RubricDraft | None = None,
    centre_id: str = "",
    batch_id: str = "",
    script_revision_id: str = "",
    rubric_revision_id: str = "",
) -> ReviewItems:
    """Apply calibrated question-type thresholds, always flag blockers, and never infer correctness purely from agreement."""
    active_policy = policy or RoutingPolicy()
    obs_map = _coerce_observations_map(observations)
    prop_by_sig = {p.signal_id: p for p in proposals}
    crit_map: dict[str, Criterion] = (
        {c.criterion_id: c for q in rubric.questions for c in q.criteria}
        if rubric is not None
        else {}
    )
    qrub_map: dict[str, QuestionRubric] = (
        {q.question_id: q for q in rubric.questions}
        if rubric is not None
        else {}
    )

    draft_by_cid: dict[str, CriterionDraft] = {}
    if isinstance(draft, Sequence) and not isinstance(draft, (str, bytes)):
        for d in draft:
            if isinstance(d, CriterionDraft):
                draft_by_cid[d.criterion_id] = d

    routed: list[ReviewItem] = []

    for sig in signals:
        prop = prop_by_sig.get(sig.signal_id)
        threshold = active_policy.threshold_for(sig.question_type)
        effective_conf = prop.confidence if (prop is not None and prop.confidence is not None) else sig.confidence
        crit = crit_map.get(sig.criterion_id)
        qrub = qrub_map.get(sig.question_id)
        cd = draft_by_cid.get(sig.criterion_id)
        obs = obs_map.get(sig.question_id)

        # Always flag identity, missing-page, and structural consistency blockers
        is_blocker = bool(sig.blocks_release) or (sig.severity == "blocker")
        if is_blocker and active_policy.always_flag_blockers:
            must_route = True
        else:
            # Never infer correctness purely from agreement between readings/models
            evidence_still_unclear = sig.signal_type in {
                "unclear_numerical_symbol",
                "unclear_evidence",
                "conflicting_evidence",
                "dubious_diagram_verification",
                "uncertain_answer_mapping",
            }
            below_threshold = effective_conf is None or effective_conf < threshold
            if prop is not None:
                if prop.route_to_tutor or not prop.resolved or below_threshold:
                    must_route = True
                elif active_policy.never_infer_correctness_from_agreement and (
                    evidence_still_unclear
                    or (active_policy.require_tutor_on_unclear_evidence and sig.question_type == "diagram" and (obs is None or not obs.diagram_links))
                    or (cd is not None and cd.status != "scored" and sig.signal_type == "deterministic_discrepancy")
                ):
                    must_route = True
                else:
                    # Only auto-resolve when deterministic or high-confidence verified resolution exists
                    must_route = evidence_still_unclear and active_policy.require_tutor_on_unclear_evidence
            else:
                must_route = True if (below_threshold or sig.severity in {"blocker", "high"} or evidence_still_unclear) else False

        if not must_route:
            continue

        rubric_excerpt: dict[str, Any] = {}
        max_hm: int | None = sig.impact_half_marks or None
        if crit is not None:
            rubric_excerpt = {
                "criterion_id": crit.criterion_id,
                "description": crit.description,
                "awarded_half_marks": crit.awarded_half_marks,
                "accepted_phrases": list(crit.accepted_phrases),
                "required_relationships": list(crit.required_relationships),
            }
            max_hm = crit.awarded_half_marks
        elif qrub is not None:
            rubric_excerpt = {
                "question_id": qrub.question_id,
                "max_half_marks": qrub.max_half_marks,
                "criteria": [{"criterion_id": c.criterion_id, "description": c.description, "awarded_half_marks": c.awarded_half_marks} for c in qrub.criteria],
            }
            max_hm = qrub.max_half_marks

        proposed_hm = (
            prop.proposed_half_marks
            if (prop is not None and prop.proposed_half_marks is not None)
            else (cd.awarded_half_marks if cd is not None else None)
        )
        prio = _compute_priority_score(sig.severity, sig.impact_half_marks, sig.question_type, effective_conf)
        reason = sig.message
        if prop is not None and prop.disagreement_reason:
            reason = f"{sig.message} ({prop.disagreement_reason})"

        routed.append(
            ReviewItem(
                review_item_id=f"rev_{hashlib.sha256(f'{script_revision_id}|{sig.signal_id}'.encode('utf-8')).hexdigest()[:16]}",
                centre_id=centre_id,
                batch_id=batch_id,
                script_revision_id=script_revision_id,
                rubric_revision_id=rubric_revision_id,
                question_id=sig.question_id,
                criterion_id=sig.criterion_id,
                question_type=sig.question_type,
                signal_type=sig.signal_type,
                severity=sig.severity,
                blocks_release=is_blocker,
                priority_score=prio,
                status="open",
                version=1,
                crop_refs=sig.crop_refs,
                evidence_region_ids=sig.evidence_region_ids,
                rubric_excerpt=rubric_excerpt,
                proposed_half_marks=proposed_hm,
                max_half_marks=max_hm,
                first_reading=prop.first_reading if prop is not None else sig.first_reading,
                second_reading=prop.second_reading if prop is not None else None,
                reason=reason,
                confidence=effective_conf,
            )
        )

    # Check ScoreDraft-level unresolved OR choices or provisional blockers if not already represented
    if isinstance(draft, ScoreDraft) and draft.ambiguous_choice_groups:
        existing_qids = {it.question_id for it in routed}
        for gid in draft.ambiguous_choice_groups:
            if gid not in existing_qids:
                routed.append(
                    ReviewItem(
                        review_item_id=f"rev_{hashlib.sha256(f'{script_revision_id}|{gid}|ambiguous_or'.encode('utf-8')).hexdigest()[:16]}",
                        centre_id=centre_id,
                        batch_id=batch_id,
                        script_revision_id=script_revision_id,
                        rubric_revision_id=rubric_revision_id,
                        question_id=gid,
                        criterion_id="",
                        question_type="theory",
                        signal_type="ambiguous_or_choice",
                        severity="blocker",
                        blocks_release=True,
                        priority_score=1050.0,
                        status="open",
                        version=1,
                        crop_refs=(),
                        evidence_region_ids=(),
                        rubric_excerpt={"choice_group_id": gid},
                        proposed_half_marks=None,
                        max_half_marks=None,
                        first_reading=None,
                        second_reading=None,
                        reason=f"Ambiguous OR choice group '{gid}' blocks release until resolved",
                    )
                )

    routed.sort(
        key=lambda item: (
            -int(item.blocks_release),
            -item.priority_score,
            item.question_id,
            item.criterion_id,
            item.signal_type,
        )
    )
    blocker_count = sum(1 for it in routed if it.blocks_release)
    high_count = sum(1 for it in routed if it.severity == "high")
    return ReviewItems(
        items=tuple(routed),
        release_blocked=blocker_count > 0,
        blocker_count=blocker_count,
        high_count=high_count,
        total_count=len(routed),
    )


# 5. summarize_run_usage
def summarize_run_usage(
    run: Mapping[str, Any],
    *,
    db: DatabaseService | None = None,
) -> UsageSummary:
    """Record latency, tokens, provider calls, retries, and human checks without storing script content."""
    run_id = str(run.get("run_id") or "")
    centre_id = str(run.get("centre_id") or "")
    stage = str(run.get("stage") or "08-verification-and-routing")
    if "latency_ms" in run and run["latency_ms"] is not None:
        latency_ms = max(0, int(run["latency_ms"]))
    else:
        latency_ms = max(0, int(round(float(run.get("elapsed_seconds", 0.0)) * 1000)))

    input_tokens = int(run.get("input_tokens", 0) or 0)
    output_tokens = int(run.get("output_tokens", 0) or 0)
    image_count = int(run.get("image_count", 0) or 0)
    provider_calls = int(run.get("provider_calls", 0) or 0)
    cache_hits = int(run.get("cache_hits", 0) or 0)
    retries = int(run.get("retries", 0) or 0)
    budget_blocks = int(run.get("budget_blocks", 0) or 0)
    reported_cost = int(run.get("reported_cost_micro_usd", 0) or 0)
    reserved_cost = int(run.get("reserved_cost_micro_usd", 0) or 0)
    uncertain_charges = int(run.get("uncertain_charges_micro_usd", 0) or 0)

    if db is not None and run_id:
        gw_usage = report_provider_usage(run_id, db=db, centre_id=centre_id or None)
        provider_calls += gw_usage.attempts
        cache_hits += gw_usage.cache_hits
        retries += gw_usage.retries
        budget_blocks += gw_usage.budget_blocks
        reported_cost += gw_usage.reported_cost_micro_usd
        reserved_cost += gw_usage.reserved_cost_micro_usd
        uncertain_charges += gw_usage.uncertain_charges_micro_usd
        with db.engine.connect() as conn:
            tok_row = conn.execute(
                text(
                    "SELECT COALESCE(SUM(observed_input_tokens), 0), "
                    "COALESCE(SUM(observed_output_tokens), 0), "
                    "COALESCE(SUM(image_count_bound), 0) "
                    "FROM provider_attempts WHERE run_id = :rid"
                    + (" AND centre_id = :cid" if centre_id else "")
                ),
                {"rid": run_id, **({"cid": centre_id} if centre_id else {})},
            ).first()
            if tok_row is not None:
                input_tokens += int(tok_row[0] or 0)
                output_tokens += int(tok_row[1] or 0)
                image_count += int(tok_row[2] or 0)

    raw_items = run.get("review_items") or ()
    sev_counts: dict[str, int] = {}
    sig_counts: dict[str, int] = {}
    release_blockers = int(run.get("release_blockers", 0) or 0)
    human_checks = int(run.get("human_checks", 0) or 0)

    if raw_items:
        human_checks = max(human_checks, len(raw_items))
        computed_blockers = 0
        for item in raw_items:
            if isinstance(item, ReviewItem):
                sev = item.severity
                st = item.signal_type
                blk = item.blocks_release
            else:
                sev = str(item.get("severity", "medium"))
                st = str(item.get("signal_type", "unknown"))
                blk = bool(item.get("blocks_release", False))
            sev_counts[sev] = sev_counts.get(sev, 0) + 1
            sig_counts[st] = sig_counts.get(st, 0) + 1
            if blk:
                computed_blockers += 1
        release_blockers = max(release_blockers, computed_blockers)

    return UsageSummary(
        run_id=run_id,
        centre_id=centre_id,
        stage=stage,
        latency_ms=latency_ms,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        image_count=image_count,
        provider_calls=provider_calls,
        cache_hits=cache_hits,
        retries=retries,
        budget_blocks=budget_blocks,
        reported_cost_micro_usd=reported_cost,
        reserved_cost_micro_usd=reserved_cost,
        uncertain_charges_micro_usd=uncertain_charges,
        human_checks=human_checks,
        release_blockers=release_blockers,
        severity_counts=sev_counts,
        signal_type_counts=sig_counts,
    )


def persist_verification_results(
    db: DatabaseService,
    scope: Scope,
    *,
    run_id: str,
    batch_id: str,
    script_revision_id: str,
    rubric_revision_id: str,
    review_items: ReviewItems,
    proposals: Sequence[RevisionProposal] = (),
) -> None:
    """Persist Stage 08 review_items, second_read_records, and script blocker flags atomically."""
    with db.engine.begin() as conn:
        for item in review_items.items:
            conn.execute(
                text(
                    "INSERT INTO review_items "
                    "(review_item_id, centre_id, batch_id, script_revision_id, rubric_revision_id, "
                    "question_id, criterion_id, question_type, signal_type, severity, blocks_release, "
                    "priority_score, status, version, crop_refs_json, evidence_region_ids_json, "
                    "rubric_excerpt_json, proposed_half_marks, max_half_marks, first_reading_json, "
                    "second_reading_json, reason) "
                    "VALUES (:rid, :cid, :bid, :srid, :rrid, :qid, :crid, :qt, :st, :sev, :blk, "
                    ":prio, :status, 1, CAST(:crops AS jsonb), CAST(:regs AS jsonb), "
                    "CAST(:rub AS jsonb), :phm, :mhm, CAST(:fr AS jsonb), CAST(:sr AS jsonb), :rsn) "
                    "ON CONFLICT (centre_id, script_revision_id, question_id, criterion_id, signal_type) "
                    "DO UPDATE SET rubric_revision_id = EXCLUDED.rubric_revision_id, "
                    "question_type = EXCLUDED.question_type, severity = EXCLUDED.severity, "
                    "blocks_release = EXCLUDED.blocks_release, priority_score = EXCLUDED.priority_score, "
                    "crop_refs_json = EXCLUDED.crop_refs_json, "
                    "evidence_region_ids_json = EXCLUDED.evidence_region_ids_json, "
                    "rubric_excerpt_json = EXCLUDED.rubric_excerpt_json, "
                    "proposed_half_marks = EXCLUDED.proposed_half_marks, "
                    "max_half_marks = EXCLUDED.max_half_marks, "
                    "first_reading_json = EXCLUDED.first_reading_json, "
                    "second_reading_json = EXCLUDED.second_reading_json, "
                    "reason = EXCLUDED.reason, updated_at = NOW()"
                ),
                {
                    "rid": item.review_item_id,
                    "cid": scope.centre_id,
                    "bid": batch_id,
                    "srid": script_revision_id,
                    "rrid": rubric_revision_id,
                    "qid": item.question_id,
                    "crid": item.criterion_id,
                    "qt": item.question_type,
                    "st": item.signal_type,
                    "sev": item.severity,
                    "blk": item.blocks_release,
                    "prio": item.priority_score,
                    "status": item.status,
                    "crops": json.dumps(list(item.crop_refs)),
                    "regs": json.dumps(list(item.evidence_region_ids)),
                    "rub": json.dumps(item.rubric_excerpt),
                    "phm": item.proposed_half_marks,
                    "mhm": item.max_half_marks,
                    "fr": json.dumps(item.first_reading) if item.first_reading is not None else None,
                    "sr": json.dumps(item.second_reading) if item.second_reading is not None else None,
                    "rsn": item.reason,
                },
            )

        for prop in proposals:
            conn.execute(
                text(
                    "INSERT INTO second_read_records "
                    "(second_read_id, run_id, centre_id, script_revision_id, rubric_revision_id, "
                    "question_id, criterion_id, evidence_region_ids_json, crop_refs_json, "
                    "first_reading_json, second_reading_json, agreed, resolved, route_to_tutor, disagreement_reason) "
                    "VALUES (:srid_rec, :run_id, :cid, :srev, :rrev, :qid, :crid, "
                    "CAST(:regs AS jsonb), CAST(:crops AS jsonb), CAST(:fr AS jsonb), "
                    "CAST(:sr AS jsonb), :ag, :res, :rtt, :dr)"
                ),
                {
                    "srid_rec": f"sr2_{uuid.uuid4().hex[:12]}",
                    "run_id": run_id,
                    "cid": scope.centre_id,
                    "srev": script_revision_id,
                    "rrev": rubric_revision_id,
                    "qid": prop.question_id,
                    "crid": prop.criterion_id or None,
                    "regs": json.dumps(list(prop.region_ids)),
                    "crops": json.dumps(list(prop.crop_refs)),
                    "fr": json.dumps(prop.first_reading),
                    "sr": json.dumps(prop.second_reading) if prop.second_reading is not None else None,
                    "ag": prop.agreed,
                    "res": prop.resolved,
                    "rtt": prop.route_to_tutor,
                    "dr": prop.disagreement_reason,
                },
            )

        if review_items.total_count > 0:
            conn.execute(
                text(
                    "UPDATE script_revisions "
                    "SET state = CASE WHEN state IN ('approved', 'released', 'superseded') THEN state ELSE 'needs_review' END, "
                    "blocks_release = (blocks_release OR :blk) "
                    "WHERE script_revision_id = :srid AND centre_id = :cid"
                ),
                {
                    "blk": review_items.release_blocked,
                    "srid": script_revision_id,
                    "cid": scope.centre_id,
                },
            )


def persist_run_usage_telemetry(
    db: DatabaseService,
    summary: UsageSummary,
    *,
    batch_id: str | None = None,
) -> str:
    """Persist aggregate run telemetry to PostgreSQL without storing script content."""
    telemetry_id = f"tel_{uuid.uuid4().hex[:16]}"
    with db.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO run_usage_telemetry "
                "(telemetry_id, run_id, centre_id, batch_id, stage, latency_ms, input_tokens, "
                "output_tokens, image_count, provider_calls, cache_hits, retries, budget_blocks, "
                "reported_cost_micro_usd, human_checks, release_blockers, metrics_json) "
                "VALUES (:tid, :rid, :cid, :bid, :st, :lat, :in_t, :out_t, :img, :pc, :ch, "
                ":ret, :bb, :cost, :hc, :rb, CAST(:mj AS jsonb)) "
                "ON CONFLICT (run_id, stage) DO UPDATE SET "
                "latency_ms = EXCLUDED.latency_ms, input_tokens = EXCLUDED.input_tokens, "
                "output_tokens = EXCLUDED.output_tokens, image_count = EXCLUDED.image_count, "
                "provider_calls = EXCLUDED.provider_calls, cache_hits = EXCLUDED.cache_hits, "
                "retries = EXCLUDED.retries, budget_blocks = EXCLUDED.budget_blocks, "
                "reported_cost_micro_usd = EXCLUDED.reported_cost_micro_usd, "
                "human_checks = EXCLUDED.human_checks, release_blockers = EXCLUDED.release_blockers, "
                "metrics_json = EXCLUDED.metrics_json"
            ),
            {
                "tid": telemetry_id,
                "rid": summary.run_id,
                "cid": summary.centre_id,
                "bid": batch_id,
                "st": summary.stage,
                "lat": summary.latency_ms,
                "in_t": summary.input_tokens,
                "out_t": summary.output_tokens,
                "img": summary.image_count,
                "pc": summary.provider_calls,
                "ch": summary.cache_hits,
                "ret": summary.retries,
                "bb": summary.budget_blocks,
                "cost": summary.reported_cost_micro_usd,
                "hc": summary.human_checks,
                "rb": summary.release_blockers,
                "mj": json.dumps(
                    {
                        "severity_counts": summary.severity_counts,
                        "signal_type_counts": summary.signal_type_counts,
                    }
                ),
            },
        )
    return telemetry_id
