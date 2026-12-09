"""Stage 07 · criterion grading: input assembly, evidence reading, assessors, validation, and scoring."""

from __future__ import annotations

import ast
import hashlib
import json
import math
import operator
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from sqlalchemy import text

from scoreclick.core.auth import Scope
from scoreclick.core.domain import DEFAULT_EXAM_MAX_HALF_MARKS
from scoreclick.core.errors import InvalidInputError
from scoreclick.db.engine import DatabaseService
from scoreclick.gateway import ExecutionMode, GatewayPolicy, ProviderRequest, run_provider_call
from scoreclick.pipeline.answer_mapping import AnswerMap
from scoreclick.pipeline.exam_intake import QuestionItem
from scoreclick.pipeline.extraction_eval import EvidenceRecord
from scoreclick.pipeline.ocr_routing import AnswerEvidence
from scoreclick.pipeline.rubric import Criterion, QuestionRubric, RubricDraft
from scoreclick.providers.base import ProviderAdapter
from scoreclick.storage.blobs import PrivateBlobStorage


@dataclass(frozen=True, slots=True)
class GradingInput:
    """Identity-free grading payload treating all student text strictly as untrusted data."""

    answer_id: str
    question_id: str
    question_prompt: str
    question_max_half_marks: int
    rubric: QuestionRubric
    answer_status: str
    answer_type: str
    raw_ocr_text: str
    crop_refs: tuple[str, ...]
    regions: tuple[dict[str, Any], ...]
    alternatives: tuple[str, ...] = ()
    equation_tokens: tuple[dict[str, str], ...] = ()
    diagram_links: tuple[dict[str, str], ...] = ()
    crossed_out: bool = False
    student_text_is_untrusted_data: bool = True
    evidence_hash: str = ""
    criterion_hashes: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Observations:
    """Authoritative observations consumed by question-type assessors."""

    answer_id: str
    question_id: str
    answer_status: str
    answer_type: str
    text: str
    alternatives: tuple[str, ...]
    equation_tokens: tuple[dict[str, str], ...]
    diagram_links: tuple[dict[str, str], ...]
    region_ids: tuple[str, ...]
    crop_refs: tuple[str, ...]
    crossed_out: bool
    needs_review: bool
    review_reason: str | None
    second_read_attempted: bool
    second_read_text: str | None
    evidence_hash: str
    criterion_hashes: dict[str, str]


@dataclass(frozen=True, slots=True)
class CriterionDraft:
    """Proposed half-mark decision for one rubric criterion."""

    criterion_id: str
    question_id: str
    status: str  # scored | pending | needs_review
    awarded_half_marks: int | None
    max_half_marks: int
    method: str  # local_rule | semantic_provider | vision_provider | tutor_review | blank
    evidence_region_ids: tuple[str, ...] = ()
    rationale: str = ""
    review_reason: str | None = None
    alternative_group_id: str | None = None
    criterion_hash: str = ""
    evidence_hash: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "criterion_id": self.criterion_id,
            "question_id": self.question_id,
            "status": self.status,
            "awarded_half_marks": self.awarded_half_marks,
            "max_half_marks": self.max_half_marks,
            "method": self.method,
            "evidence_region_ids": list(self.evidence_region_ids),
            "rationale": self.rationale,
            "review_reason": self.review_reason,
            "alternative_group_id": self.alternative_group_id,
            "criterion_hash": self.criterion_hash,
            "evidence_hash": self.evidence_hash,
        }


@dataclass(frozen=True, slots=True)
class DraftValidationIssue:
    """Validation error on proposed CriterionDraft items."""

    code: str
    message: str
    question_id: str
    criterion_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "question_id": self.question_id,
            "criterion_id": self.criterion_id,
        }


@dataclass(frozen=True, slots=True)
class QuestionScore:
    """Aggregated deterministic score for a single question."""

    question_id: str
    choice_group_id: str | None
    awarded_half_marks: int
    max_half_marks: int
    provisional: bool
    unresolved_criteria: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "question_id": self.question_id,
            "choice_group_id": self.choice_group_id,
            "awarded_half_marks": self.awarded_half_marks,
            "max_half_marks": self.max_half_marks,
            "provisional": self.provisional,
            "unresolved_criteria": list(self.unresolved_criteria),
        }


@dataclass(frozen=True, slots=True)
class ScoreDraft:
    """Deterministic script-level score draft respecting OR choices and exam cap."""

    total_half_marks: int
    max_half_marks: int
    provisional: bool
    unresolved_question_ids: tuple[str, ...]
    question_scores: dict[str, QuestionScore]
    ambiguous_choice_groups: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_half_marks": self.total_half_marks,
            "max_half_marks": self.max_half_marks,
            "provisional": self.provisional,
            "unresolved_question_ids": list(self.unresolved_question_ids),
            "ambiguous_choice_groups": list(self.ambiguous_choice_groups),
            "question_scores": {k: v.to_dict() for k, v in self.question_scores.items()},
        }


def _hash_obj(obj: Any) -> str:
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


# 1. build_grading_input
def build_grading_input(
    question: QuestionItem,
    rubric: QuestionRubric,
    answer: AnswerEvidence | EvidenceRecord | Mapping[str, Any],
    pages: Sequence[Any] = (),
    *,
    scope: Scope | None = None,
    storage: PrivateBlobStorage | None = None,
) -> GradingInput:
    """Assemble grading input with crops, context, and rubric; treat text as data and omit identity."""
    if isinstance(answer, AnswerEvidence):
        answer_id = answer.answer_id
        status = answer.status
        atype = answer.answer_type
        raw_text = answer.raw_ocr_text
        crop_refs = answer.crop_refs
        regions = tuple(r.to_dict() for r in answer.regions)
        alternatives: tuple[str, ...] = ()
        eq_tokens: tuple[dict[str, str], ...] = ()
        diag_links: tuple[dict[str, str], ...] = ()
        crossed_out = False
    elif isinstance(answer, EvidenceRecord):
        answer_id = f"ans_{_hash_obj({'q': question.question_id, 't': answer.verbatim_text})[:16]}"
        status = "needs_review" if answer.flagged_for_review else "matched"
        atype = answer.question_type
        raw_text = answer.verbatim_text
        crop_refs = ()
        regions = tuple(answer.region_coordinates)
        alternatives = answer.alternatives
        eq_tokens = answer.equation_tokens
        diag_links = answer.diagram_links
        crossed_out = answer.crossed_out
    else:
        answer_id = str(answer.get("answer_id") or f"ans_{question.question_id}")
        status = str(answer.get("status", "matched"))
        atype = str(answer.get("answer_type", "theory"))
        raw_text = str(answer.get("raw_ocr_text", answer.get("verbatim_text", "")))
        crop_refs = tuple(str(c) for c in answer.get("crop_refs", []))
        regions = tuple(dict(r) for r in answer.get("regions", []))
        alternatives = tuple(str(a) for a in answer.get("alternatives", []))
        eq_tokens = tuple(dict(t) for t in answer.get("equation_tokens", []))
        diag_links = tuple(dict(d) for d in answer.get("diagram_links", []))
        crossed_out = bool(answer.get("crossed_out", False))

    if scope is not None and storage is not None:
        for cref in crop_refs:
            if cref and storage.exists(scope, cref):
                _ = storage.read_bytes(scope, cref)

    ev_hash = _hash_obj(
        {
            "status": status,
            "text": raw_text,
            "alternatives": list(alternatives),
            "regions": list(regions),
            "crop_refs": list(crop_refs),
            "equation_tokens": list(eq_tokens),
            "diagram_links": list(diag_links),
            "crossed_out": crossed_out,
        }
    )
    crit_hashes = {c.criterion_id: _hash_obj(c.to_dict()) for c in rubric.criteria}

    return GradingInput(
        answer_id=answer_id,
        question_id=question.question_id,
        question_prompt=question.prompt,
        question_max_half_marks=int(question.max_half_marks or rubric.max_half_marks),
        rubric=rubric,
        answer_status=status,
        answer_type=atype,
        raw_ocr_text=raw_text,
        crop_refs=crop_refs,
        regions=regions,
        alternatives=alternatives,
        equation_tokens=eq_tokens,
        diagram_links=diag_links,
        crossed_out=crossed_out,
        student_text_is_untrusted_data=True,
        evidence_hash=ev_hash,
        criterion_hashes=crit_hashes,
    )


def select_unchanged_criteria(
    prior_drafts: Sequence[CriterionDraft],
    grading_input: GradingInput,
) -> tuple[list[CriterionDraft], list[Criterion]]:
    """Invalidate only criteria whose evidence_hash or criterion_hash changed."""
    reusable: list[CriterionDraft] = []
    reusable_ids: set[str] = set()
    for d in prior_drafts:
        if (
            d.question_id == grading_input.question_id
            and d.evidence_hash == grading_input.evidence_hash
            and d.criterion_hash == grading_input.criterion_hashes.get(d.criterion_id)
        ):
            reusable.append(d)
            reusable_ids.add(d.criterion_id)
    stale_criteria = [c for c in grading_input.rubric.criteria if c.criterion_id not in reusable_ids]
    return reusable, stale_criteria


# 2. read_answer_evidence
def read_answer_evidence(
    grading_input: GradingInput,
    provider: ProviderAdapter | None = None,
    *,
    scope: Scope | None = None,
    policy: GatewayPolicy | None = None,
    db: DatabaseService | None = None,
    storage: PrivateBlobStorage | None = None,
    mode: ExecutionMode = ExecutionMode.REPLAY,
) -> Observations:
    """Consume versioned extraction evidence; run targeted second read when alternatives affect marks."""
    region_ids = tuple(str(r.get("region_id", "")) for r in grading_input.regions if r.get("region_id"))
    text_val = grading_input.raw_ocr_text
    alternatives = grading_input.alternatives
    needs_review = grading_input.answer_status in {"needs_review", "missing", "unreadable"}
    review_reason: str | None = (
        f"Extraction status '{grading_input.answer_status}'" if needs_review else None
    )
    second_read_attempted = False
    second_read_text: str | None = None

    has_plausible_alt = len(alternatives) > 0 and any(a != text_val for a in alternatives)
    if (
        has_plausible_alt
        and provider is not None
        and scope is not None
        and policy is not None
        and db is not None
        and storage is not None
        and mode != ExecutionMode.DRY_RUN
    ):
        second_read_attempted = True
        req = ProviderRequest(
            stage="grading",
            request_claim=f"2ndread:{grading_input.answer_id}",
            input_hashes={"evidence": grading_input.evidence_hash},
            preprocessing_revision="prep_v1",
            provider_alias=policy.rate_card.provider_alias,
            model_name=policy.rate_card.model_name,
            prompt_revision="second_read_v1",
            schema_revision="second_read_reply_v1",
            payload={
                "answer_id": grading_input.answer_id,
                "question_id": grading_input.question_id,
                "crop_refs": list(grading_input.crop_refs),
                "candidate_readings": [text_val, *alternatives],
            },
            rubric_revision=None,
            input_tokens_bound=500 + 800 * max(1, len(grading_input.crop_refs)),
            output_tokens_bound=150,
            image_count_bound=max(1, len(grading_input.crop_refs)),
        )
        gw_res = run_provider_call(
            scope,
            req,
            mode,
            db=db,
            storage=storage,
            adapter=provider,
            policy=policy,
        )
        if gw_res.status == "succeeded" and gw_res.response_payload:
            resolved = gw_res.response_payload.get("resolved_text")
            if isinstance(resolved, str) and resolved.strip():
                second_read_text = resolved.strip()
                text_val = second_read_text
                if gw_res.response_payload.get("unresolved"):
                    needs_review = True
                    review_reason = "Second read still ambiguous; route to tutor"
            else:
                needs_review = True
                review_reason = "Second read inconclusive; route to tutor"
        else:
            needs_review = True
            review_reason = f"Targeted second read {gw_res.status}; route to tutor"
    elif has_plausible_alt and not second_read_attempted:
        needs_review = True
        review_reason = "Plausible alternative readings could change mark; route to tutor"

    return Observations(
        answer_id=grading_input.answer_id,
        question_id=grading_input.question_id,
        answer_status=grading_input.answer_status,
        answer_type=grading_input.answer_type,
        text=text_val,
        alternatives=alternatives,
        equation_tokens=grading_input.equation_tokens,
        diagram_links=grading_input.diagram_links,
        region_ids=region_ids,
        crop_refs=grading_input.crop_refs,
        crossed_out=grading_input.crossed_out,
        needs_review=needs_review,
        review_reason=review_reason,
        second_read_attempted=second_read_attempted,
        second_read_text=second_read_text,
        evidence_hash=grading_input.evidence_hash,
        criterion_hashes=grading_input.criterion_hashes,
    )


_OPT_EXTRACT_RE = re.compile(r"\b(?:option\s*)?\(?([A-Da-d])\)?\b")
_Q_PREFIX_STRIP_RE = re.compile(r"^(?:(?:Q\.?|Question|Ans(?:wer)?\.?)\s*\d+[A-Za-z]?\s*[:\.\)\-]?\s*)", re.IGNORECASE)


# 3. assess_objective
def assess_objective(
    question: QuestionItem,
    observations: Observations,
    rubric: QuestionRubric,
) -> list[CriterionDraft]:
    """Compare marked option against accepted option set; route multiple/unclear selections."""
    drafts: list[CriterionDraft] = []
    if observations.answer_status == "confirmed_blank":
        return [
            CriterionDraft(
                criterion_id=c.criterion_id,
                question_id=question.question_id,
                status="scored",
                awarded_half_marks=0,
                max_half_marks=c.awarded_half_marks,
                method="blank",
                rationale="Question confirmed blank",
                alternative_group_id=c.alternative_group_id,
                criterion_hash=observations.criterion_hashes.get(c.criterion_id, ""),
                evidence_hash=observations.evidence_hash,
            )
            for c in rubric.criteria
        ]

    if observations.crossed_out or observations.needs_review:
        return [
            CriterionDraft(
                criterion_id=c.criterion_id,
                question_id=question.question_id,
                status="needs_review",
                awarded_half_marks=None,
                max_half_marks=c.awarded_half_marks,
                method="tutor_review",
                evidence_region_ids=observations.region_ids,
                rationale="Objective response flagged or crossed out",
                review_reason=observations.review_reason or "Crossed out or unreadable option",
                alternative_group_id=c.alternative_group_id,
                criterion_hash=observations.criterion_hashes.get(c.criterion_id, ""),
                evidence_hash=observations.evidence_hash,
            )
            for c in rubric.criteria
        ]

    cleaned = _Q_PREFIX_STRIP_RE.sub("", observations.text.strip()).strip()
    found_opts = sorted({m.upper() for m in _OPT_EXTRACT_RE.findall(cleaned)})

    for c in rubric.criteria:
        accepted_opts = {
            m.upper()
            for phrase in (c.accepted_phrases or (c.description,))
            for m in _OPT_EXTRACT_RE.findall(phrase)
        }
        if not accepted_opts:
            # Also check single standalone letter in description/phrase
            for phrase in (c.accepted_phrases or (c.description,)):
                tok = phrase.strip().upper()
                if tok in {"A", "B", "C", "D"}:
                    accepted_opts.add(tok)

        if len(found_opts) != 1 or not accepted_opts:
            drafts.append(
                CriterionDraft(
                    criterion_id=c.criterion_id,
                    question_id=question.question_id,
                    status="needs_review",
                    awarded_half_marks=None,
                    max_half_marks=c.awarded_half_marks,
                    method="tutor_review",
                    evidence_region_ids=observations.region_ids,
                    rationale=f"Detected options {found_opts}; cannot resolve deterministically",
                    review_reason="Multiple or unclear objective selections",
                    alternative_group_id=c.alternative_group_id,
                    criterion_hash=observations.criterion_hashes.get(c.criterion_id, ""),
                    evidence_hash=observations.evidence_hash,
                )
            )
        elif found_opts[0] in accepted_opts:
            drafts.append(
                CriterionDraft(
                    criterion_id=c.criterion_id,
                    question_id=question.question_id,
                    status="scored",
                    awarded_half_marks=c.awarded_half_marks,
                    max_half_marks=c.awarded_half_marks,
                    method="local_rule",
                    evidence_region_ids=observations.region_ids,
                    rationale=f"Selected option ({found_opts[0]}) matches accepted key",
                    alternative_group_id=c.alternative_group_id,
                    criterion_hash=observations.criterion_hashes.get(c.criterion_id, ""),
                    evidence_hash=observations.evidence_hash,
                )
            )
        else:
            drafts.append(
                CriterionDraft(
                    criterion_id=c.criterion_id,
                    question_id=question.question_id,
                    status="scored",
                    awarded_half_marks=0,
                    max_half_marks=c.awarded_half_marks,
                    method="local_rule",
                    evidence_region_ids=observations.region_ids,
                    rationale=f"Selected option ({found_opts[0]}) not in accepted {sorted(accepted_opts)}",
                    alternative_group_id=c.alternative_group_id,
                    criterion_hash=observations.criterion_hashes.get(c.criterion_id, ""),
                    evidence_hash=observations.evidence_hash,
                )
            )
    return drafts


_NEGATION_WINDOW_RE = re.compile(
    r"\b(not|never|no|neither|nor|cannot|can't|doesn't|does\s+not|is\s+not|aren't|inversely)\b",
    re.IGNORECASE,
)


def _has_local_negation(text_lower: str, phrase_lower: str) -> bool:
    idx = text_lower.find(phrase_lower)
    if idx < 0:
        return False
    prefix = text_lower[max(0, idx - 32) : idx]
    return bool(_NEGATION_WINDOW_RE.search(prefix))


# 4. assess_theory
def assess_theory(
    question: QuestionItem,
    observations: Observations,
    rubric: QuestionRubric,
    *,
    semantic_evaluator: Any | None = None,
) -> list[CriterionDraft]:
    """Local phrase/relationship matching with negation/contradiction checks; never award on keywords alone."""
    if observations.answer_status == "confirmed_blank":
        return [
            CriterionDraft(
                criterion_id=c.criterion_id,
                question_id=question.question_id,
                status="scored",
                awarded_half_marks=0,
                max_half_marks=c.awarded_half_marks,
                method="blank",
                rationale="Question confirmed blank",
                alternative_group_id=c.alternative_group_id,
                criterion_hash=observations.criterion_hashes.get(c.criterion_id, ""),
                evidence_hash=observations.evidence_hash,
            )
            for c in rubric.criteria
        ]

    if observations.crossed_out or observations.needs_review:
        return [
            CriterionDraft(
                criterion_id=c.criterion_id,
                question_id=question.question_id,
                status="needs_review",
                awarded_half_marks=None,
                max_half_marks=c.awarded_half_marks,
                method="tutor_review",
                evidence_region_ids=observations.region_ids,
                rationale="Crossed-out or ambiguous theory response",
                review_reason=observations.review_reason or "Crossed out or unreadable text",
                alternative_group_id=c.alternative_group_id,
                criterion_hash=observations.criterion_hashes.get(c.criterion_id, ""),
                evidence_hash=observations.evidence_hash,
            )
            for c in rubric.criteria
        ]

    text_lower = observations.text.lower()
    drafts: list[CriterionDraft] = []

    for c in rubric.criteria:
        phrases = [p.strip().lower() for p in c.accepted_phrases if p.strip()]
        equivs = [e.strip().lower() for e in c.equivalent_meanings if e.strip()]
        rels = [r.strip().lower() for r in c.required_relationships if r.strip()]

        matched_phrases = [p for p in phrases if p in text_lower]
        matched_equivs = [e for e in equivs if e in text_lower]
        negated = any(_has_local_negation(text_lower, p) for p in matched_phrases)
        rels_supported = all(r in text_lower and not _has_local_negation(text_lower, r) for r in rels)

        # Keyword coverage alone neither awards nor denies a criterion:
        # Apply clear criteria locally ONLY when phrases/equivalents AND required relationships are cleanly supported.
        if (
            not negated
            and (
                (phrases and len(matched_phrases) == len(phrases) and rels_supported)
                or (matched_equivs and rels_supported)
            )
        ):
            drafts.append(
                CriterionDraft(
                    criterion_id=c.criterion_id,
                    question_id=question.question_id,
                    status="scored",
                    awarded_half_marks=c.awarded_half_marks,
                    max_half_marks=c.awarded_half_marks,
                    method="local_rule",
                    evidence_region_ids=observations.region_ids,
                    rationale="Accepted phrases/meaning and required relationships supported without negation",
                    alternative_group_id=c.alternative_group_id,
                    criterion_hash=observations.criterion_hashes.get(c.criterion_id, ""),
                    evidence_hash=observations.evidence_hash,
                )
            )
        elif semantic_evaluator is not None:
            sem_res = semantic_evaluator(question, observations, c)
            drafts.append(sem_res)
        else:
            reason = (
                "Negation or contradiction detected near matched phrase"
                if negated
                else "Zero or partial keyword matches require semantic evaluation or tutor review"
            )
            drafts.append(
                CriterionDraft(
                    criterion_id=c.criterion_id,
                    question_id=question.question_id,
                    status="pending",
                    awarded_half_marks=None,
                    max_half_marks=c.awarded_half_marks,
                    method="tutor_review",
                    evidence_region_ids=observations.region_ids,
                    rationale=reason,
                    review_reason=reason,
                    alternative_group_id=c.alternative_group_id,
                    criterion_hash=observations.criterion_hashes.get(c.criterion_id, ""),
                    evidence_hash=observations.evidence_hash,
                )
            )

    return drafts


_SAFE_BINOPS: dict[type[ast.operator], Any] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
}
_SAFE_UNARYOPS: dict[type[ast.unaryop], Any] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def safe_eval_arithmetic(expr: str) -> float | None:
    """Safely evaluate numeric arithmetic expressions via AST (never Python eval)."""
    cleaned = expr.strip().replace("^", "**").replace("×", "*").replace("÷", "/")
    if not cleaned or len(cleaned) > 120:
        return None
    try:
        tree = ast.parse(cleaned, mode="eval")
    except SyntaxError:
        return None

    def _eval(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.UnaryOp) and type(node.op) in _SAFE_UNARYOPS:
            return float(_SAFE_UNARYOPS[type(node.op)](_eval(node.operand)))
        if isinstance(node, ast.BinOp) and type(node.op) in _SAFE_BINOPS:
            left = _eval(node.left)
            right = _eval(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > 12:
                raise ValueError("Exponent too large")
            return float(_SAFE_BINOPS[type(node.op)](left, right))
        raise ValueError("Disallowed AST node")

    try:
        res = _eval(tree)
        return res if math.isfinite(res) else None
    except Exception:
        return None


_UNIT_CANONICAL: dict[str, tuple[str, float]] = {
    "ohm": ("ohm", 1.0),
    "ohms": ("ohm", 1.0),
    "ω": ("ohm", 1.0),
    "kohm": ("ohm", 1000.0),
    "v": ("volt", 1.0),
    "volt": ("volt", 1.0),
    "volts": ("volt", 1.0),
    "mv": ("volt", 0.001),
    "a": ("ampere", 1.0),
    "amp": ("ampere", 1.0),
    "ampere": ("ampere", 1.0),
    "amperes": ("ampere", 1.0),
    "ma": ("ampere", 0.001),
    "w": ("watt", 1.0),
    "watt": ("watt", 1.0),
    "watts": ("watt", 1.0),
    "kw": ("watt", 1000.0),
    "j": ("joule", 1.0),
    "joule": ("joule", 1.0),
    "kj": ("joule", 1000.0),
    "m": ("meter", 1.0),
    "cm": ("meter", 0.01),
    "mm": ("meter", 0.001),
    "m/s": ("m/s", 1.0),
}


def compare_quantity_with_unit(
    student_val: float,
    student_unit: str | None,
    expected_val: float,
    expected_unit: str | None,
    *,
    rel_tol: float = 0.02,
) -> tuple[bool, bool]:
    """Compare numeric value and SI-compatible units -> (value_matches, unit_matches)."""
    s_u = _UNIT_CANONICAL.get((student_unit or "").strip().lower())
    e_u = _UNIT_CANONICAL.get((expected_unit or "").strip().lower())

    if s_u and e_u:
        if s_u[0] != e_u[0]:
            return False, False
        s_base = student_val * s_u[1]
        e_base = expected_val * e_u[1]
        return math.isclose(s_base, e_base, rel_tol=rel_tol, abs_tol=1e-6), True

    val_ok = math.isclose(student_val, expected_val, rel_tol=rel_tol, abs_tol=1e-6)
    if not expected_unit:
        return val_ok, True
    unit_ok = bool(student_unit and student_unit.strip().lower() == expected_unit.strip().lower())
    return val_ok, unit_ok


_NUM_VAL_UNIT_RE = re.compile(
    r"([-+]?\d+(?:\.\d+)?)\s*(ohms?|ω|kohm|volts?|mv|amperes?|amps?|ma|watts?|kw|joules?|kj|m/s|cm|mm|v|a|w|j|m)?\b",
    re.IGNORECASE,
)


# 5. assess_numerical
def assess_numerical(
    question: QuestionItem,
    observations: Observations,
    rubric: QuestionRubric,
) -> list[CriterionDraft]:
    """Evaluate numerical setup, substitution, parsed arithmetic, units, and follow-through."""
    if observations.answer_status == "confirmed_blank":
        return [
            CriterionDraft(
                criterion_id=c.criterion_id,
                question_id=question.question_id,
                status="scored",
                awarded_half_marks=0,
                max_half_marks=c.awarded_half_marks,
                method="blank",
                rationale="Question confirmed blank",
                alternative_group_id=c.alternative_group_id,
                criterion_hash=observations.criterion_hashes.get(c.criterion_id, ""),
                evidence_hash=observations.evidence_hash,
            )
            for c in rubric.criteria
        ]

    if observations.crossed_out or observations.needs_review:
        return [
            CriterionDraft(
                criterion_id=c.criterion_id,
                question_id=question.question_id,
                status="needs_review",
                awarded_half_marks=None,
                max_half_marks=c.awarded_half_marks,
                method="tutor_review",
                evidence_region_ids=observations.region_ids,
                rationale="Numerical response flagged or crossed out",
                review_reason=observations.review_reason or "Ambiguous numerical symbols/units",
                alternative_group_id=c.alternative_group_id,
                criterion_hash=observations.criterion_hashes.get(c.criterion_id, ""),
                evidence_hash=observations.evidence_hash,
            )
            for c in rubric.criteria
        ]

    lines = [ln.strip() for ln in observations.text.splitlines() if ln.strip()]
    student_text_low = observations.text.lower()

    # Check arithmetic steps like `R = 10 / 2 = 5` or `10 / 2 = 5`
    parsed_equations: list[tuple[float | None, float | None, str | None]] = []
    for ln in lines:
        if "=" in ln:
            parts = [p.strip() for p in ln.split("=")]
            if len(parts) >= 2:
                rhs_match = _NUM_VAL_UNIT_RE.search(parts[-1])
                rhs_val = float(rhs_match.group(1)) if rhs_match else None
                rhs_unit = rhs_match.group(2) if rhs_match else None
                lhs_expr = re.sub(r"^[A-Za-z_]+\s*", "", parts[-2])
                lhs_val = safe_eval_arithmetic(lhs_expr)
                parsed_equations.append((lhs_val, rhs_val, rhs_unit))

    all_nums_units = [
        (float(m.group(1)), m.group(2))
        for m in _NUM_VAL_UNIT_RE.finditer(observations.text)
    ]

    drafts_by_id: dict[str, CriterionDraft] = {}
    drafts_ordered: list[CriterionDraft] = []

    for c in rubric.criteria:
        desc_low = c.description.lower()
        target_phrases = [p.strip().lower() for p in c.accepted_phrases if p.strip()]

        # 1. Formula / setup criterion
        if "formula" in desc_low or "setup" in desc_low or any("=" in p and not re.search(r"\d", p) for p in target_phrases):
            ok = any(p.replace(" ", "") in student_text_low.replace(" ", "") for p in target_phrases)
            draft = CriterionDraft(
                criterion_id=c.criterion_id,
                question_id=question.question_id,
                status="scored" if ok else "pending",
                awarded_half_marks=c.awarded_half_marks if ok else None,
                max_half_marks=c.awarded_half_marks,
                method="local_rule" if ok else "tutor_review",
                evidence_region_ids=observations.region_ids,
                rationale="Formula/setup matched" if ok else "Formula not matched locally",
                review_reason=None if ok else "Verify formula/setup",
                alternative_group_id=c.alternative_group_id,
                criterion_hash=observations.criterion_hashes.get(c.criterion_id, ""),
                evidence_hash=observations.evidence_hash,
            )
            drafts_by_id[c.criterion_id] = draft
            drafts_ordered.append(draft)
            continue

        # 2. Expected numerical value (+ optional unit) from criterion phrases/description
        exp_match = None
        for src_txt in (*c.accepted_phrases, c.description):
            m = _NUM_VAL_UNIT_RE.search(src_txt)
            if m:
                exp_match = (float(m.group(1)), m.group(2))
                break

        if exp_match is not None:
            exp_val, exp_unit = exp_match
            matched_val = False
            matched_unit = False
            for s_val, s_unit in all_nums_units:
                v_ok, u_ok = compare_quantity_with_unit(s_val, s_unit, exp_val, exp_unit)
                if v_ok:
                    matched_val = True
                    if u_ok:
                        matched_unit = True
                        break

            # Check follow-through when upstream criterion failed and rubric permits follow-through
            follow_through_ok = False
            if (
                not matched_val
                and c.follow_through_from
                and rubric.follow_through_policy != "none"
            ):
                upstream = drafts_by_id.get(c.follow_through_from)
                if upstream is not None and (upstream.awarded_half_marks or 0) < upstream.max_half_marks:
                    # Student computed consistent arithmetic from their own substituted expression
                    follow_through_ok = any(
                        lhs is not None and rhs is not None and math.isclose(lhs, rhs, rel_tol=0.02, abs_tol=1e-6)
                        for lhs, rhs, _u in parsed_equations
                    )

            if matched_val and (matched_unit or rubric.unit_policy != "required_half_mark"):
                awarded = c.awarded_half_marks
                rationale = "Numerical value and unit verified locally"
                status = "scored"
                method = "local_rule"
                rev_reason = None
            elif matched_val and not matched_unit and rubric.unit_policy == "required_half_mark":
                awarded = max(0, c.awarded_half_marks - 1)
                rationale = "Numerical value correct; 1 half-mark withheld for missing/wrong unit"
                status = "scored"
                method = "local_rule"
                rev_reason = None
            elif follow_through_ok:
                awarded = c.awarded_half_marks
                rationale = f"Follow-through arithmetic consistent from {c.follow_through_from}"
                status = "scored"
                method = "local_rule"
                rev_reason = None
            else:
                awarded = 0
                rationale = f"Expected {exp_val} {exp_unit or ''} not found in parsed steps"
                status = "scored"
                method = "local_rule"
                rev_reason = None

            draft = CriterionDraft(
                criterion_id=c.criterion_id,
                question_id=question.question_id,
                status=status,
                awarded_half_marks=awarded,
                max_half_marks=c.awarded_half_marks,
                method=method,
                evidence_region_ids=observations.region_ids,
                rationale=rationale,
                review_reason=rev_reason,
                alternative_group_id=c.alternative_group_id,
                criterion_hash=observations.criterion_hashes.get(c.criterion_id, ""),
                evidence_hash=observations.evidence_hash,
            )
            drafts_by_id[c.criterion_id] = draft
            drafts_ordered.append(draft)
            continue

        # Fallback: pending review
        draft = CriterionDraft(
            criterion_id=c.criterion_id,
            question_id=question.question_id,
            status="pending",
            awarded_half_marks=None,
            max_half_marks=c.awarded_half_marks,
            method="tutor_review",
            evidence_region_ids=observations.region_ids,
            rationale="Numerical criterion requires semantic/tutor inspection",
            review_reason="Unparsed numerical criterion",
            alternative_group_id=c.alternative_group_id,
            criterion_hash=observations.criterion_hashes.get(c.criterion_id, ""),
            evidence_hash=observations.evidence_hash,
        )
        drafts_by_id[c.criterion_id] = draft
        drafts_ordered.append(draft)

    return drafts_ordered


_ARROW_SPLIT_RE = re.compile(r"\s*(?:->|→|⇌|=>|=)\s*")
_TERM_COEFF_RE = re.compile(r"^(\d+)?\s*(.+)$")
_STATE_SUFFIX_RE = re.compile(r"\((aq|s|l|g)\)$", re.IGNORECASE)
_CHARGE_SUFFIX_RE = re.compile(r"\^(\d*)([+-])$")
_ATOM_TOKEN_RE = re.compile(r"([A-Z][a-z]?|\(|\)|(\d+))")


def _parse_formula_atoms(formula: str) -> dict[str, int]:
    """Parse element counts in a chemical formula supporting parentheses (e.g. Ca(OH)2)."""
    stack: list[dict[str, int]] = [{}]
    i = 0
    n = len(formula)
    while i < n:
        ch = formula[i]
        if ch == "(":
            stack.append({})
            i += 1
        elif ch == ")":
            i += 1
            num_str = ""
            while i < n and formula[i].isdigit():
                num_str += formula[i]
                i += 1
            mult = int(num_str) if num_str else 1
            top = stack.pop()
            if not stack:
                return {}
            for el, cnt in top.items():
                stack[-1][el] = stack[-1].get(el, 0) + cnt * mult
        elif ch.isupper():
            el = ch
            i += 1
            while i < n and formula[i].islower():
                el += formula[i]
                i += 1
            num_str = ""
            while i < n and formula[i].isdigit():
                num_str += formula[i]
                i += 1
            cnt = int(num_str) if num_str else 1
            stack[-1][el] = stack[-1].get(el, 0) + cnt
        else:
            return {}
    return stack[0] if len(stack) == 1 else {}


def parse_chemical_equation(eq_text: str) -> dict[str, Any] | None:
    """Parse balanced chemical equation into species, atom sums, charges, and state symbols."""
    cleaned = _Q_PREFIX_STRIP_RE.sub("", eq_text.strip())
    sides = _ARROW_SPLIT_RE.split(cleaned)
    if len(sides) != 2 or not sides[0].strip() or not sides[1].strip():
        return None

    def _parse_side(side_str: str) -> tuple[list[dict[str, Any]], dict[str, int], int] | None:
        species_list: list[dict[str, Any]] = []
        atom_totals: dict[str, int] = {}
        charge_total = 0

        for raw_term in re.split(r"\s+\+\s+", side_str.strip()):
            term = raw_term.strip()
            if not term:
                return None
            m_coeff = _TERM_COEFF_RE.match(term)
            if not m_coeff:
                return None
            coeff = int(m_coeff.group(1)) if m_coeff.group(1) else 1
            body = m_coeff.group(2).strip()

            state: str | None = None
            m_state = _STATE_SUFFIX_RE.search(body)
            if m_state:
                state = m_state.group(1).lower()
                body = body[: m_state.start()].strip()

            charge = 0
            if body in {"e-", "e^-"}:
                charge = -1
                atoms: dict[str, int] = {}
            else:
                m_chg = _CHARGE_SUFFIX_RE.search(body)
                if m_chg:
                    mag = int(m_chg.group(1)) if m_chg.group(1) else 1
                    charge = mag if m_chg.group(2) == "+" else -mag
                    body = body[: m_chg.start()].strip()

                if body == "e" and charge == -1:
                    atoms = {}
                else:
                    atoms = _parse_formula_atoms(body)
                    if not atoms:
                        return None

            for el, cnt in atoms.items():
                atom_totals[el] = atom_totals.get(el, 0) + coeff * cnt
            charge_total += coeff * charge
            species_list.append(
                {"coeff": coeff, "formula": body, "state": state, "charge": charge}
            )
        return species_list, atom_totals, charge_total

    lhs = _parse_side(sides[0])
    rhs = _parse_side(sides[1])
    if lhs is None or rhs is None:
        return None

    lhs_species, lhs_atoms, lhs_charge = lhs
    rhs_species, rhs_atoms, rhs_charge = rhs
    return {
        "reactants": lhs_species,
        "products": rhs_species,
        "atom_balanced": lhs_atoms == rhs_atoms and len(lhs_atoms) > 0,
        "charge_balanced": lhs_charge == rhs_charge,
        "has_state_symbols": all(
            s["state"] is not None for s in (lhs_species + rhs_species)
        ),
        "reactant_formulas": {s["formula"] for s in lhs_species},
        "product_formulas": {s["formula"] for s in rhs_species},
    }


# 6. assess_equation
def assess_equation(
    question: QuestionItem,
    observations: Observations,
    rubric: QuestionRubric,
) -> list[CriterionDraft]:
    """Parse chemical notation, check species, atom/charge balance, and score state symbols independently."""
    if observations.answer_status == "confirmed_blank":
        return [
            CriterionDraft(
                criterion_id=c.criterion_id,
                question_id=question.question_id,
                status="scored",
                awarded_half_marks=0,
                max_half_marks=c.awarded_half_marks,
                method="blank",
                rationale="Question confirmed blank",
                alternative_group_id=c.alternative_group_id,
                criterion_hash=observations.criterion_hashes.get(c.criterion_id, ""),
                evidence_hash=observations.evidence_hash,
            )
            for c in rubric.criteria
        ]

    if observations.crossed_out or observations.needs_review:
        return [
            CriterionDraft(
                criterion_id=c.criterion_id,
                question_id=question.question_id,
                status="needs_review",
                awarded_half_marks=None,
                max_half_marks=c.awarded_half_marks,
                method="tutor_review",
                evidence_region_ids=observations.region_ids,
                rationale="Ambiguous or crossed-out equation glyphs",
                review_reason=observations.review_reason or "Ambiguous subscripts/coefficients",
                alternative_group_id=c.alternative_group_id,
                criterion_hash=observations.criterion_hashes.get(c.criterion_id, ""),
                evidence_hash=observations.evidence_hash,
            )
            for c in rubric.criteria
        ]

    # Reconstruct candidate equation string from token sequence or raw text
    eq_str = (
        " ".join(t.get("token", "") for t in observations.equation_tokens).strip()
        if observations.equation_tokens
        else observations.text.strip()
    )
    parsed = parse_chemical_equation(eq_str)
    if parsed is None:
        return [
            CriterionDraft(
                criterion_id=c.criterion_id,
                question_id=question.question_id,
                status="needs_review",
                awarded_half_marks=None,
                max_half_marks=c.awarded_half_marks,
                method="tutor_review",
                evidence_region_ids=observations.region_ids,
                rationale="Could not parse chemical equation notation locally",
                review_reason="Unparseable chemical equation",
                alternative_group_id=c.alternative_group_id,
                criterion_hash=observations.criterion_hashes.get(c.criterion_id, ""),
                evidence_hash=observations.evidence_hash,
            )
            for c in rubric.criteria
        ]

    # Check if any alternative reading gives a different balance outcome
    for alt in observations.alternatives:
        alt_parsed = parse_chemical_equation(alt)
        if alt_parsed is None or alt_parsed["atom_balanced"] != parsed["atom_balanced"]:
            return [
                CriterionDraft(
                    criterion_id=c.criterion_id,
                    question_id=question.question_id,
                    status="needs_review",
                    awarded_half_marks=None,
                    max_half_marks=c.awarded_half_marks,
                    method="tutor_review",
                    evidence_region_ids=observations.region_ids,
                    rationale="Alternative glyph readings alter equation balance",
                    review_reason="Mark-changing equation glyph ambiguity",
                    alternative_group_id=c.alternative_group_id,
                    criterion_hash=observations.criterion_hashes.get(c.criterion_id, ""),
                    evidence_hash=observations.evidence_hash,
                )
                for c in rubric.criteria
            ]

    drafts: list[CriterionDraft] = []
    for c in rubric.criteria:
        desc_low = c.description.lower()
        is_state_crit = "state symbol" in desc_low or "condition" in desc_low
        if is_state_crit:
            ok = parsed["has_state_symbols"]
            drafts.append(
                CriterionDraft(
                    criterion_id=c.criterion_id,
                    question_id=question.question_id,
                    status="scored",
                    awarded_half_marks=c.awarded_half_marks if ok else 0,
                    max_half_marks=c.awarded_half_marks,
                    method="local_rule",
                    evidence_region_ids=observations.region_ids,
                    rationale="State symbols present on all species" if ok else "Missing state symbols",
                    alternative_group_id=c.alternative_group_id,
                    criterion_hash=observations.criterion_hashes.get(c.criterion_id, ""),
                    evidence_hash=observations.evidence_hash,
                )
            )
            continue

        # Check expected species if an equation appears in criterion description/phrases
        expected_eq = None
        for cand in (*c.accepted_phrases, c.description):
            if _ARROW_SPLIT_RE.search(cand):
                expected_eq = parse_chemical_equation(cand)
                if expected_eq is not None:
                    break

        species_ok = True
        if expected_eq is not None:
            species_ok = (
                parsed["reactant_formulas"] == expected_eq["reactant_formulas"]
                and parsed["product_formulas"] == expected_eq["product_formulas"]
            )

        balanced_ok = parsed["atom_balanced"] and parsed["charge_balanced"]
        if species_ok and balanced_ok:
            awarded = c.awarded_half_marks
            rationale = "Species, atom balance, and charge balance verified locally"
        elif species_ok and not balanced_ok and "species" in desc_low:
            awarded = c.awarded_half_marks
            rationale = "Correct reactants and products identified"
        else:
            awarded = 0
            rationale = (
                "Incorrect chemical species"
                if not species_ok
                else "Equation fails atom or charge balance"
            )

        drafts.append(
            CriterionDraft(
                criterion_id=c.criterion_id,
                question_id=question.question_id,
                status="scored",
                awarded_half_marks=awarded,
                max_half_marks=c.awarded_half_marks,
                method="local_rule",
                evidence_region_ids=observations.region_ids,
                rationale=rationale,
                alternative_group_id=c.alternative_group_id,
                criterion_hash=observations.criterion_hashes.get(c.criterion_id, ""),
                evidence_hash=observations.evidence_hash,
            )
        )

    return drafts


# 7. assess_diagram
def assess_diagram(
    question: QuestionItem,
    crops: Sequence[str],
    rubric: QuestionRubric,
    provider: ProviderAdapter | None = None,
    *,
    observations: Observations | None = None,
    scope: Scope | None = None,
    policy: GatewayPolicy | None = None,
    db: DatabaseService | None = None,
    storage: PrivateBlobStorage | None = None,
    mode: ExecutionMode = ExecutionMode.REPLAY,
) -> list[CriterionDraft]:
    """Compare shapes, topology, directions, and label targets; text alone cannot establish label targets."""
    if observations is not None and observations.answer_status == "confirmed_blank":
        return [
            CriterionDraft(
                criterion_id=c.criterion_id,
                question_id=question.question_id,
                status="scored",
                awarded_half_marks=0,
                max_half_marks=c.awarded_half_marks,
                method="blank",
                rationale="Diagram question confirmed blank",
                alternative_group_id=c.alternative_group_id,
                criterion_hash=observations.criterion_hashes.get(c.criterion_id, ""),
                evidence_hash=observations.evidence_hash,
            )
            for c in rubric.criteria
        ]

    reg_ids = observations.region_ids if observations is not None else ()
    ev_hash = observations.evidence_hash if observations is not None else ""
    crit_hashes = observations.criterion_hashes if observations is not None else {}
    links = observations.diagram_links if observations is not None else ()

    # If structured diagram links (label -> target, direction) exist, evaluate visually supported criteria
    if links:
        link_strings = [
            f"{d.get('label', '')}->{d.get('target', '')}:{d.get('direction', '')}".lower()
            for d in links
        ]
        drafts: list[CriterionDraft] = []
        for c in rubric.criteria:
            targets = [p.strip().lower() for p in c.required_relationships or c.accepted_phrases if p.strip()]
            matched = bool(targets) and all(
                any(t in ls for ls in link_strings) for t in targets
            )
            if matched:
                drafts.append(
                    CriterionDraft(
                        criterion_id=c.criterion_id,
                        question_id=question.question_id,
                        status="scored",
                        awarded_half_marks=c.awarded_half_marks,
                        max_half_marks=c.awarded_half_marks,
                        method="vision_provider",
                        evidence_region_ids=reg_ids,
                        rationale=f"Diagram label-target links verified: {list(crops)}",
                        alternative_group_id=c.alternative_group_id,
                        criterion_hash=crit_hashes.get(c.criterion_id, ""),
                        evidence_hash=ev_hash,
                    )
                )
            else:
                drafts.append(
                    CriterionDraft(
                        criterion_id=c.criterion_id,
                        question_id=question.question_id,
                        status="needs_review",
                        awarded_half_marks=None,
                        max_half_marks=c.awarded_half_marks,
                        method="tutor_review",
                        evidence_region_ids=reg_ids,
                        rationale="Unsupported structural or label-target judgment",
                        review_reason="Diagram structure/target verification required",
                        alternative_group_id=c.alternative_group_id,
                        criterion_hash=crit_hashes.get(c.criterion_id, ""),
                        evidence_hash=ev_hash,
                    )
                )
        return drafts

    # Try vision provider via Stage 01A gateway if full context is provided
    if (
        provider is not None
        and crops
        and scope is not None
        and policy is not None
        and db is not None
        and storage is not None
        and mode != ExecutionMode.DRY_RUN
    ):
        req = ProviderRequest(
            stage="grading",
            request_claim=f"diag:{question.question_id}:{ev_hash[:12]}",
            input_hashes={"evidence": ev_hash or question.question_id},
            preprocessing_revision="prep_v1",
            provider_alias=policy.rate_card.provider_alias,
            model_name=policy.rate_card.model_name,
            prompt_revision="diagram_grade_v1",
            schema_revision="diagram_reply_v1",
            payload={
                "question_id": question.question_id,
                "crop_refs": list(crops),
                "criteria": [
                    {"criterion_id": c.criterion_id, "description": c.description, "max_half_marks": c.awarded_half_marks}
                    for c in rubric.criteria
                ],
            },
            rubric_revision=None,
            input_tokens_bound=400 + 800 * len(crops),
            output_tokens_bound=120 * max(1, len(rubric.criteria)),
            image_count_bound=len(crops),
        )
        gw_res = run_provider_call(
            scope,
            req,
            mode,
            db=db,
            storage=storage,
            adapter=provider,
            policy=policy,
        )
        if gw_res.status == "succeeded" and gw_res.response_payload and isinstance(
            gw_res.response_payload.get("criteria"), list
        ):
            by_cid = {
                str(item.get("criterion_id")): item
                for item in gw_res.response_payload["criteria"]
                if isinstance(item, dict)
            }
            drafts_out: list[CriterionDraft] = []
            for c in rubric.criteria:
                reply = by_cid.get(c.criterion_id)
                if reply and reply.get("awarded_half_marks") is not None:
                    drafts_out.append(
                        CriterionDraft(
                            criterion_id=c.criterion_id,
                            question_id=question.question_id,
                            status="scored",
                            awarded_half_marks=int(reply["awarded_half_marks"]),
                            max_half_marks=c.awarded_half_marks,
                            method="vision_provider",
                            evidence_region_ids=reg_ids,
                            rationale=str(reply.get("rationale", "Visual diagram assessment")),
                            alternative_group_id=c.alternative_group_id,
                            criterion_hash=crit_hashes.get(c.criterion_id, ""),
                            evidence_hash=ev_hash,
                        )
                    )
                else:
                    drafts_out.append(
                        CriterionDraft(
                            criterion_id=c.criterion_id,
                            question_id=question.question_id,
                            status="needs_review",
                            awarded_half_marks=None,
                            max_half_marks=c.awarded_half_marks,
                            method="tutor_review",
                            evidence_region_ids=reg_ids,
                            rationale="Unsupported structural diagram judgment",
                            review_reason="Missing visual criterion judgment",
                            alternative_group_id=c.alternative_group_id,
                            criterion_hash=crit_hashes.get(c.criterion_id, ""),
                            evidence_hash=ev_hash,
                        )
                    )
            return drafts_out

    # Text matches alone NEVER establish where a label points -> route to review
    return [
        CriterionDraft(
            criterion_id=c.criterion_id,
            question_id=question.question_id,
            status="needs_review",
            awarded_half_marks=None,
            max_half_marks=c.awarded_half_marks,
            method="tutor_review",
            evidence_region_ids=reg_ids,
            rationale="Text matches alone cannot verify diagram label targets or topology",
            review_reason="Visual diagram inspection required",
            alternative_group_id=c.alternative_group_id,
            criterion_hash=crit_hashes.get(c.criterion_id, ""),
            evidence_hash=ev_hash,
        )
        for c in rubric.criteria
    ]


# 8. validate_criterion_drafts
def validate_criterion_drafts(
    drafts: Sequence[CriterionDraft],
    rubric: RubricDraft,
    answer_map: AnswerMap | None = None,
) -> list[DraftValidationIssue]:
    """Verify bounds, uniqueness, source region ownership, and incompatible awards."""
    issues: list[DraftValidationIssue] = []
    q_rubrics = {q.question_id: q for q in rubric.questions}
    crit_by_id = {
        c.criterion_id: c
        for q in rubric.questions
        for c in q.criteria
    }
    seen_cids: set[str] = set()
    alt_group_awards: dict[tuple[str, str], list[CriterionDraft]] = {}

    for d in drafts:
        if d.question_id not in q_rubrics:
            issues.append(
                DraftValidationIssue(
                    code="unknown_question_id",
                    message=f"Draft references unknown question '{d.question_id}'",
                    question_id=d.question_id,
                    criterion_id=d.criterion_id,
                )
            )
            continue

        crit = crit_by_id.get(d.criterion_id)
        if crit is None or crit.question_id != d.question_id:
            issues.append(
                DraftValidationIssue(
                    code="unknown_criterion_id",
                    message=f"Criterion '{d.criterion_id}' does not belong to '{d.question_id}'",
                    question_id=d.question_id,
                    criterion_id=d.criterion_id,
                )
            )
            continue

        if d.criterion_id in seen_cids:
            issues.append(
                DraftValidationIssue(
                    code="duplicate_criterion_draft",
                    message=f"Duplicate criterion draft for '{d.criterion_id}'",
                    question_id=d.question_id,
                    criterion_id=d.criterion_id,
                )
            )
        seen_cids.add(d.criterion_id)

        if d.status == "scored":
            if d.awarded_half_marks is None or d.awarded_half_marks < 0 or d.awarded_half_marks > crit.awarded_half_marks:
                issues.append(
                    DraftValidationIssue(
                        code="marks_out_of_bounds",
                        message=f"Awarded {d.awarded_half_marks} outside [0, {crit.awarded_half_marks}]",
                        question_id=d.question_id,
                        criterion_id=d.criterion_id,
                    )
                )

        if answer_map is not None:
            mapped = answer_map.answers_by_question.get(d.question_id)
            allowed_rids = {r.region_id for r in mapped.regions} if mapped else set()
            bad_rids = [rid for rid in d.evidence_region_ids if rid not in allowed_rids]
            if bad_rids:
                issues.append(
                    DraftValidationIssue(
                        code="invalid_source_region_ownership",
                        message=f"Evidence region(s) {bad_rids} do not belong to '{d.question_id}'",
                        question_id=d.question_id,
                        criterion_id=d.criterion_id,
                    )
                )

            disp = answer_map.dispositions.get(d.question_id)
            if disp and disp.value == "confirmed_blank" and (d.awarded_half_marks or 0) > 0:
                issues.append(
                    DraftValidationIssue(
                        code="credit_on_confirmed_blank",
                        message=f"Cannot award {d.awarded_half_marks} half-marks on confirmed blank '{d.question_id}'",
                        question_id=d.question_id,
                        criterion_id=d.criterion_id,
                    )
                )

        if crit.alternative_group_id and (d.awarded_half_marks or 0) > 0:
            alt_group_awards.setdefault((d.question_id, crit.alternative_group_id), []).append(d)

    for (qid, alt_gid), awarded_list in alt_group_awards.items():
        if len(awarded_list) > 1:
            issues.append(
                DraftValidationIssue(
                    code="incompatible_alternative_awards",
                    message=f"Multiple criteria awarded inside mutually exclusive group '{alt_gid}'",
                    question_id=qid,
                )
            )

    return issues


# 9. aggregate_marks
def aggregate_marks(
    drafts: Sequence[CriterionDraft],
    rubric: RubricDraft,
    choice_resolution: Mapping[str, str] | None = None,
) -> ScoreDraft:
    """Calculate question and script half-mark totals deterministically, enforcing exam cap."""
    drafts_by_q: dict[str, list[CriterionDraft]] = {}
    for d in drafts:
        drafts_by_q.setdefault(d.question_id, []).append(d)

    question_scores: dict[str, QuestionScore] = {}
    unresolved_qids: list[str] = []
    choice_groups: dict[str, list[QuestionRubric]] = {}
    mandatory_qids: list[str] = []

    for q in rubric.questions:
        q_drafts = drafts_by_q.get(q.question_id, [])
        draft_by_cid = {d.criterion_id: d for d in q_drafts}
        unresolved_cids: list[str] = []

        non_alt_sum = 0
        alt_groups: dict[str, list[int]] = {}

        for c in q.criteria:
            d = draft_by_cid.get(c.criterion_id)
            if d is None or d.status != "scored" or d.awarded_half_marks is None:
                unresolved_cids.append(c.criterion_id)
                continue
            pts = max(0, min(c.awarded_half_marks, int(d.awarded_half_marks)))
            if c.alternative_group_id:
                alt_groups.setdefault(c.alternative_group_id, []).append(pts)
            else:
                non_alt_sum += pts

        raw_q_total = non_alt_sum + sum(max(vals) for vals in alt_groups.values())
        capped_q_total = min(q.max_half_marks, raw_q_total)
        is_provisional = len(unresolved_cids) > 0
        if is_provisional:
            unresolved_qids.append(q.question_id)

        question_scores[q.question_id] = QuestionScore(
            question_id=q.question_id,
            choice_group_id=q.choice_group_id,
            awarded_half_marks=capped_q_total,
            max_half_marks=q.max_half_marks,
            provisional=is_provisional,
            unresolved_criteria=tuple(unresolved_cids),
        )
        if q.choice_group_id:
            choice_groups.setdefault(q.choice_group_id, []).append(q)
        else:
            mandatory_qids.append(q.question_id)

    total = sum(question_scores[qid].awarded_half_marks for qid in mandatory_qids)
    ambiguous_cgs: list[str] = []

    for gid, options in sorted(choice_groups.items()):
        chosen_qid = choice_resolution.get(gid) if choice_resolution else None
        if chosen_qid and chosen_qid in question_scores:
            total += question_scores[chosen_qid].awarded_half_marks
        else:
            attempted = [
                opt.question_id
                for opt in options
                if any(d.method != "blank" for d in drafts_by_q.get(opt.question_id, []))
            ]
            if len(attempted) == 1:
                total += question_scores[attempted[0]].awarded_half_marks
            elif len(attempted) > 1:
                ambiguous_cgs.append(gid)
                # Leave unresolved OR choice provisional and conservative (0 or min)
                for opt_qid in attempted:
                    if opt_qid not in unresolved_qids:
                        unresolved_qids.append(opt_qid)
            else:
                # None attempted -> 0
                pass

    capped_total = min(rubric.expected_total_half_marks, total)
    provisional = len(unresolved_qids) > 0 or len(ambiguous_cgs) > 0

    return ScoreDraft(
        total_half_marks=capped_total,
        max_half_marks=rubric.expected_total_half_marks,
        provisional=provisional,
        unresolved_question_ids=tuple(sorted(unresolved_qids)),
        question_scores=question_scores,
        ambiguous_choice_groups=tuple(ambiguous_cgs),
    )


def persist_grading_results(
    db: DatabaseService,
    scope: Scope,
    *,
    batch_id: str,
    script_revision_id: str,
    rubric_revision_id: str,
    drafts: Sequence[CriterionDraft],
    score_draft: ScoreDraft,
) -> str:
    """Persist per-criterion drafts, score draft, and question_evaluations in PostgreSQL."""
    score_draft_id = f"sd_{script_revision_id}_{uuid.uuid4().hex[:8]}"
    with db.engine.begin() as conn:
        for d in drafts:
            conn.execute(
                text(
                    "INSERT INTO criterion_drafts "
                    "(draft_id, centre_id, script_revision_id, rubric_revision_id, question_id, "
                    "criterion_id, evidence_hash, criterion_hash, status, awarded_half_marks, "
                    "method, evidence_region_ids_json, rationale, review_reason) "
                    "VALUES (:did, :cid, :srid, :rrid, :qid, :crid, :eh, :ch, :st, :aw, :meth, "
                    "CAST(:erids AS jsonb), :rat, :rres) "
                    "ON CONFLICT (centre_id, script_revision_id, rubric_revision_id, criterion_id) "
                    "DO UPDATE SET evidence_hash = EXCLUDED.evidence_hash, "
                    "criterion_hash = EXCLUDED.criterion_hash, status = EXCLUDED.status, "
                    "awarded_half_marks = EXCLUDED.awarded_half_marks, method = EXCLUDED.method, "
                    "evidence_region_ids_json = EXCLUDED.evidence_region_ids_json, "
                    "rationale = EXCLUDED.rationale, review_reason = EXCLUDED.review_reason"
                ),
                {
                    "did": f"cd_{uuid.uuid4().hex[:12]}",
                    "cid": scope.centre_id,
                    "srid": script_revision_id,
                    "rrid": rubric_revision_id,
                    "qid": d.question_id,
                    "crid": d.criterion_id,
                    "eh": d.evidence_hash,
                    "ch": d.criterion_hash,
                    "st": d.status,
                    "aw": d.awarded_half_marks,
                    "meth": d.method,
                    "erids": json.dumps(list(d.evidence_region_ids)),
                    "rat": d.rationale,
                    "rres": d.review_reason,
                },
            )

        for qid, qs in score_draft.question_scores.items():
            q_state = "needs_review" if qs.provisional else "draft"
            conn.execute(
                text(
                    "INSERT INTO question_evaluations "
                    "(eval_id, centre_id, script_revision_id, question_id, choice_group_id, awarded_half_marks, state) "
                    "VALUES (:eid, :cid, :srid, :qid, :cg, :aw, :st) "
                    "ON CONFLICT (centre_id, script_revision_id, question_id) "
                    "DO UPDATE SET awarded_half_marks = EXCLUDED.awarded_half_marks, "
                    "state = EXCLUDED.state, invalidated_at = NULL, updated_at = NOW()"
                ),
                {
                    "eid": f"qev_{uuid.uuid4().hex[:12]}",
                    "cid": scope.centre_id,
                    "srid": script_revision_id,
                    "qid": qid,
                    "cg": qs.choice_group_id,
                    "aw": qs.awarded_half_marks,
                    "st": q_state,
                },
            )

        conn.execute(
            text(
                "INSERT INTO score_drafts "
                "(score_draft_id, centre_id, batch_id, script_revision_id, rubric_revision_id, "
                "total_half_marks, max_half_marks, provisional, unresolved_question_ids_json, question_scores_json) "
                "VALUES (:sdid, :cid, :bid, :srid, :rrid, :tot, :mx, :prov, CAST(:uq AS jsonb), CAST(:qs AS jsonb)) "
                "ON CONFLICT (centre_id, script_revision_id, rubric_revision_id) "
                "DO UPDATE SET total_half_marks = EXCLUDED.total_half_marks, "
                "provisional = EXCLUDED.provisional, "
                "unresolved_question_ids_json = EXCLUDED.unresolved_question_ids_json, "
                "question_scores_json = EXCLUDED.question_scores_json"
            ),
            {
                "sdid": score_draft_id,
                "cid": scope.centre_id,
                "bid": batch_id,
                "srid": script_revision_id,
                "rrid": rubric_revision_id,
                "tot": score_draft.total_half_marks,
                "mx": score_draft.max_half_marks,
                "prov": score_draft.provisional,
                "uq": json.dumps(list(score_draft.unresolved_question_ids)),
                "qs": json.dumps({k: v.to_dict() for k, v in score_draft.question_scores.items()}),
            },
        )
    return score_draft_id
