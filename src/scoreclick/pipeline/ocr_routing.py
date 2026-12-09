"""Stage 06 extension: local PaddleOCR page checkpointing and Gemini batch routing."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass, field
from io import BytesIO
from typing import Any, Mapping, Protocol, Sequence

from PIL import Image
from sqlalchemy import text

from scoreclick.core.auth import Scope
from scoreclick.core.errors import InvalidInputError
from scoreclick.db.engine import DatabaseService
from scoreclick.gateway import CallPlan, GatewayPolicy, ProviderRequest, plan_provider_calls
from scoreclick.pipeline.exam_intake import ExamDraft, RenderProfile, RenderedPage
from scoreclick.pipeline.rubric import Criterion
from scoreclick.storage.blobs import PrivateBlobStorage


@dataclass(frozen=True, slots=True)
class OcrLine:
    """Single OCR line preserving polygon, normalized bbox, confidence, and source page."""

    page_number: int
    text: str
    confidence: float
    polygon: tuple[tuple[float, float], ...]
    bbox: tuple[float, float, float, float]

    def to_dict(self) -> dict[str, Any]:
        return {
            "page_number": self.page_number,
            "text": self.text,
            "confidence": round(self.confidence, 4),
            "polygon": [[round(x, 6), round(y, 6)] for x, y in self.polygon],
            "bbox": [round(v, 6) for v in self.bbox],
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> OcrLine:
        bbox = raw.get("bbox", [0.0, 0.0, 1.0, 1.0])
        poly = tuple((float(pt[0]), float(pt[1])) for pt in raw.get("polygon", []))
        return cls(
            page_number=int(raw["page_number"]),
            text=str(raw.get("text", "")),
            confidence=float(raw.get("confidence", 0.0)),
            polygon=poly,
            bbox=(float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])),
        )


@dataclass(frozen=True, slots=True)
class PageOcr:
    """Persisted local OCR result for a single script page."""

    page_number: int
    page_sha256: str
    render_profile: str
    ocr_version: str
    preprocessing_revision: str
    lines: tuple[OcrLine, ...]
    reused_checkpoint: bool = False
    checkpoint_blob_key: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "page_number": self.page_number,
            "page_sha256": self.page_sha256,
            "render_profile": self.render_profile,
            "ocr_version": self.ocr_version,
            "preprocessing_revision": self.preprocessing_revision,
            "lines": [ln.to_dict() for ln in self.lines],
            "reused_checkpoint": self.reused_checkpoint,
            "checkpoint_blob_key": self.checkpoint_blob_key,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any], *, reused: bool = False, blob_key: str | None = None) -> PageOcr:
        return cls(
            page_number=int(raw["page_number"]),
            page_sha256=str(raw["page_sha256"]),
            render_profile=str(raw["render_profile"]),
            ocr_version=str(raw["ocr_version"]),
            preprocessing_revision=str(raw.get("preprocessing_revision", "prep_v1")),
            lines=tuple(OcrLine.from_dict(x) for x in raw.get("lines", [])),
            reused_checkpoint=reused,
            checkpoint_blob_key=blob_key,
        )


class OcrBackend(Protocol):
    """Protocol for local OCR engines (PaddleOCR in production, stub/PDF fallback offline)."""

    ocr_version: str

    def recognize_page(self, image_bytes: bytes, page: RenderedPage) -> list[OcrLine]:
        """Recognize text lines with normalized polygons and confidence scores."""


class LocalPageOcrBackend:
    """Uses PaddleOCR locally when available, falling back to embedded PDF text lines."""

    def __init__(self, *, ocr_version: str = "paddleocr-v1", use_paddle: bool = True) -> None:
        self.ocr_version = ocr_version
        self._use_paddle = use_paddle
        self._paddle_instance: Any = None

    def _get_paddle(self) -> Any | None:
        if not self._use_paddle:
            return None
        if self._paddle_instance is not None:
            return self._paddle_instance
        try:
            from paddleocr import PaddleOCR  # type: ignore[import-not-found]

            self._paddle_instance = PaddleOCR(use_angle_cls=True, lang="en", show_log=False)
            return self._paddle_instance
        except Exception:
            return None

    def recognize_page(self, image_bytes: bytes, page: RenderedPage) -> list[OcrLine]:
        paddle = self._get_paddle()
        if paddle is not None:
            import numpy as np

            with Image.open(BytesIO(image_bytes)) as img:
                arr = np.array(img.convert("RGB"))
                w, h = img.size
            raw_res = paddle.ocr(arr, cls=True) or []
            lines: list[OcrLine] = []
            for block in raw_res:
                if not block:
                    continue
                for entry in block:
                    pts, (txt, conf) = entry[0], entry[1]
                    norm_poly = tuple(
                        (max(0.0, min(1.0, pt[0] / max(1, w))), max(0.0, min(1.0, pt[1] / max(1, h))))
                        for pt in pts
                    )
                    xs = [p[0] for p in norm_poly]
                    ys = [p[1] for p in norm_poly]
                    lines.append(
                        OcrLine(
                            page_number=page.page_number,
                            text=str(txt).strip(),
                            confidence=float(conf),
                            polygon=norm_poly,
                            bbox=(min(xs), min(ys), max(xs), max(ys)),
                        )
                    )
            return lines

        # Deterministic local fallback using extracted PDF text-layer lines when PaddleOCR is not installed
        fallback_lines: list[OcrLine] = []
        for ln in page.lines:
            l, t, r, b = ln.bbox
            fallback_lines.append(
                OcrLine(
                    page_number=page.page_number,
                    text=ln.text,
                    confidence=0.98,
                    polygon=((l, t), (r, t), (r, b), (l, b)),
                    bbox=(l, t, r, b),
                )
            )
        return fallback_lines


# 1. run_paddleocr_page
def run_paddleocr_page(
    page: RenderedPage,
    profile: RenderProfile,
    *,
    scope: Scope,
    storage: PrivateBlobStorage,
    db: DatabaseService | None = None,
    ocr_backend: OcrBackend | None = None,
    content_sha256: str | None = None,
    preprocessing_revision: str = "prep_v1",
) -> PageOcr:
    """Run local PaddleOCR on a page and persist checkpoint before advancing."""
    backend = ocr_backend or LocalPageOcrBackend()
    ocr_version = getattr(backend, "ocr_version", "paddleocr-v1")
    doc_hash = content_sha256 or page.document_id

    blob_key = (
        f"ocr/{doc_hash}/{profile.name}/{ocr_version}/page_{page.page_number:04d}.json"
    )

    # Resume from DB/blob checkpoint if matching PDF hash, page index, render profile, and OCR version exist
    if db is not None and db.check_schema().status == "ok":
        with db.engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT blob_key FROM ocr_checkpoints "
                    "WHERE centre_id = :cid AND content_sha256 = :sha AND page_number = :pnum "
                    "AND render_profile = :prof AND ocr_version = :over LIMIT 1"
                ),
                {
                    "cid": scope.centre_id,
                    "sha": doc_hash,
                    "pnum": page.page_number,
                    "prof": profile.name,
                    "over": ocr_version,
                },
            ).first()
        if row and storage.exists(scope, str(row[0])):
            raw = json.loads(storage.read_bytes(scope, str(row[0])).decode("utf-8"))
            if raw.get("page_sha256") == page.page_sha256:
                return PageOcr.from_dict(raw, reused=True, blob_key=str(row[0]))

    if storage.exists(scope, blob_key):
        raw = json.loads(storage.read_bytes(scope, blob_key).decode("utf-8"))
        if raw.get("page_sha256") == page.page_sha256:
            return PageOcr.from_dict(raw, reused=True, blob_key=blob_key)

    image_bytes = storage.read_bytes(scope, page.page_blob_key)
    recognized = backend.recognize_page(image_bytes, page)
    recognized.sort(key=lambda l: (round(l.bbox[1], 4), round(l.bbox[0], 4)))

    page_ocr = PageOcr(
        page_number=page.page_number,
        page_sha256=page.page_sha256,
        render_profile=profile.name,
        ocr_version=ocr_version,
        preprocessing_revision=preprocessing_revision,
        lines=tuple(recognized),
        reused_checkpoint=False,
        checkpoint_blob_key=blob_key,
    )
    storage.write_bytes(
        scope,
        blob_key,
        (json.dumps(page_ocr.to_dict(), indent=2) + "\n").encode("utf-8"),
    )

    if db is not None and db.check_schema().status == "ok":
        with db.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO ocr_checkpoints "
                    "(checkpoint_id, centre_id, content_sha256, page_number, render_profile, "
                    "ocr_version, blob_key, line_count) "
                    "VALUES (:cpid, :cid, :sha, :pnum, :prof, :over, :bkey, :lcnt) "
                    "ON CONFLICT (centre_id, content_sha256, page_number, render_profile, ocr_version) "
                    "DO UPDATE SET blob_key = EXCLUDED.blob_key, line_count = EXCLUDED.line_count"
                ),
                {
                    "cpid": f"ocr_{uuid.uuid4().hex}",
                    "cid": scope.centre_id,
                    "sha": doc_hash,
                    "pnum": page.page_number,
                    "prof": profile.name,
                    "over": ocr_version,
                    "bkey": blob_key,
                    "lcnt": len(recognized),
                },
            )

    return page_ocr


@dataclass(frozen=True, slots=True)
class EvidenceRegion:
    """Ordered OCR/drawing region inside a question-level AnswerEvidence record."""

    region_id: str
    page: int
    polygon: tuple[tuple[float, float], ...]
    bbox: tuple[float, float, float, float]
    line_text: str
    confidence: float
    kind: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "region_id": self.region_id,
            "page": self.page,
            "polygon": [[round(x, 6), round(y, 6)] for x, y in self.polygon],
            "bbox": [round(v, 6) for v in self.bbox],
            "line_text": self.line_text,
            "confidence": round(self.confidence, 4),
            "kind": self.kind,
        }


@dataclass(frozen=True, slots=True)
class AnswerEvidence:
    """Local JSONL contract record for one mapped student answer."""

    schema_version: str
    script_ref: str
    answer_id: str
    question_id: str
    answer_type: str  # mcq | theory | numerical | equation | diagram | mixed
    status: str  # matched | confirmed_blank | needs_review | missing | unreadable
    raw_ocr_text: str
    regions: tuple[EvidenceRegion, ...]
    crop_refs: tuple[str, ...]
    uncertainty_flags: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "script_ref": self.script_ref,
            "answer_id": self.answer_id,
            "question_id": self.question_id,
            "answer_type": self.answer_type,
            "status": self.status,
            "raw_ocr_text": self.raw_ocr_text,
            "regions": [r.to_dict() for r in self.regions],
            "crop_refs": list(self.crop_refs),
            "uncertainty_flags": list(self.uncertainty_flags),
        }


_MCQ_CUE_RE = re.compile(r"\b(choose|correct\s+option|mcq|\([a-d]\)|option\s+[a-d])\b|\([A-Da-d]\)", re.IGNORECASE)
_MCQ_PREFIX_RE = re.compile(r"^(?:(?:Q\.?|Question|Ans(?:wer)?\.?)\s*\d+[A-Za-z]?\s*[:\.\)\-]?\s*)", re.IGNORECASE)
_MCQ_ANSWER_RE = re.compile(r"^(?:option\s*)?\(?([A-Da-d])\)?(?:[\.\)\s]|$)", re.IGNORECASE)
_NUMERICAL_CUE_RE = re.compile(r"\b(calculate|compute|numerical|solve|find\s+the\s+(?:value|resistance|current|voltage|power)|how\s+much|magnitude)\b", re.IGNORECASE)
_EQUATION_CUE_RE = re.compile(r"\b(equation|reaction|balance|electrolysis|chlor-alkali)\b|->|⇌", re.IGNORECASE)
_DIAGRAM_CUE_RE = re.compile(r"\b(draw|diagram|labelled|ray\s+diagram|circuit|nephron|label)\b", re.IGNORECASE)
_MARK_SENSITIVE_SYMBOL_RE = re.compile(r"([±^]|[0-9]+\s*/\s*[0-9]+|->|⇌|\b10\s*[-^])")


def _infer_answer_type(prompt: str, regions: Sequence[Any]) -> str:
    if _MCQ_CUE_RE.search(prompt):
        return "mcq"
    has_drawing = any(getattr(r, "kind", "") == "drawing" for r in regions)
    if has_drawing or _DIAGRAM_CUE_RE.search(prompt):
        return "diagram"
    if _EQUATION_CUE_RE.search(prompt):
        return "equation"
    if _NUMERICAL_CUE_RE.search(prompt):
        return "numerical"
    return "theory"


# 2. build_answer_evidence_json
def build_answer_evidence_json(
    answer_map: Any,
    page_ocrs: Sequence[PageOcr],
    *,
    script_ref: str,
    exam: ExamDraft,
    page_qualities: Mapping[int, Any] | None = None,
    schema_version: str = "1.0",
) -> list[AnswerEvidence]:
    """Emit versioned question-level answer evidence JSON records with opaque answer_id."""
    q_by_id = {q.question_id: q for q in exam.questions}
    ocr_by_page = {po.page_number: po for po in page_ocrs}
    records: list[AnswerEvidence] = []

    for q in exam.questions:
        mapped = answer_map.answers_by_question.get(q.question_id)
        disposition = answer_map.dispositions.get(q.question_id, "needs_review")
        if hasattr(disposition, "value"):
            disposition_str = str(disposition.value)
        else:
            disposition_str = str(disposition)

        regions_out: list[EvidenceRegion] = []
        crop_refs: list[str] = []
        flags: list[str] = []
        raw_texts: list[str] = []

        mapped_regions = mapped.regions if mapped is not None else ()
        for reg in mapped_regions:
            p_ocr = ocr_by_page.get(reg.page_number)
            conf = reg.confidence
            poly = reg.polygon or (
                (reg.bbox[0], reg.bbox[1]),
                (reg.bbox[2], reg.bbox[1]),
                (reg.bbox[2], reg.bbox[3]),
                (reg.bbox[0], reg.bbox[3]),
            )
            if conf < 0.75 and "low_ocr_confidence" not in flags:
                flags.append("low_ocr_confidence")
            if _MARK_SENSITIVE_SYMBOL_RE.search(reg.text) and "mark_sensitive_symbol" not in flags:
                flags.append("mark_sensitive_symbol")
            if reg.kind == "drawing" and "diagram_present" not in flags:
                flags.append("diagram_present")

            if page_qualities and reg.page_number in page_qualities:
                pq = page_qualities[reg.page_number]
                if getattr(pq, "unreadable", False) and "unreadable_page" not in flags:
                    flags.append("unreadable_page")
                if getattr(pq, "clipped", False) and "clipped_page" not in flags:
                    flags.append("clipped_page")

            if p_ocr is not None and not reg.text and reg.kind != "drawing":
                flags.append("empty_ocr_text")

            regions_out.append(
                EvidenceRegion(
                    region_id=reg.region_id,
                    page=reg.page_number,
                    polygon=poly,
                    bbox=reg.bbox,
                    line_text=reg.text,
                    confidence=conf,
                    kind=reg.kind,
                )
            )
            if reg.text:
                raw_texts.append(reg.text)
            if reg.crop_blob_key and reg.crop_blob_key not in crop_refs:
                crop_refs.append(reg.crop_blob_key)

        if mapped is not None and mapped.ambiguous:
            flags.append("ambiguous_question_match")
        if q.choice_group_id and q.choice_group_id in answer_map.ambiguous_choice_groups:
            flags.append("ambiguous_or_choice")

        # Distinguish missing / unreadable / confirmed_blank / matched / needs_review
        if "unreadable_page" in flags:
            status = "unreadable"
        elif disposition_str == "confirmed_blank":
            status = "confirmed_blank"
        elif not regions_out and disposition_str != "confirmed_blank":
            status = "missing"
        elif disposition_str == "needs_review":
            status = "needs_review"
        else:
            status = "matched"

        answer_type = _infer_answer_type(q.prompt, mapped_regions)
        opaque_seed = f"{exam.exam_id}:{script_ref}:{q.question_id}"
        answer_id = f"ans_{hashlib.sha256(opaque_seed.encode('utf-8')).hexdigest()[:16]}"

        records.append(
            AnswerEvidence(
                schema_version=schema_version,
                script_ref=script_ref,
                answer_id=answer_id,
                question_id=q.question_id,
                answer_type=answer_type,
                status=status,
                raw_ocr_text="\n".join(raw_texts),
                regions=tuple(regions_out),
                crop_refs=tuple(crop_refs),
                uncertainty_flags=tuple(dict.fromkeys(flags)),
            )
        )

    return records


@dataclass(frozen=True, slots=True)
class CriterionRoute:
    """Routing decision for a single criterion."""

    criterion_id: str
    route: str  # local | gemini_text | gemini_vision | tutor_review
    rubric_blind: bool
    include_crop: bool
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "criterion_id": self.criterion_id,
            "route": self.route,
            "rubric_blind": self.rubric_blind,
            "include_crop": self.include_crop,
            "reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class RouteDecision:
    """Routing decision across all criteria of an answer."""

    answer_id: str
    question_id: str
    answer_type: str
    primary_route: str  # local | gemini_text | gemini_vision | tutor_review
    criterion_routes: tuple[CriterionRoute, ...]
    evidence_region_ids: tuple[str, ...]
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "answer_id": self.answer_id,
            "question_id": self.question_id,
            "answer_type": self.answer_type,
            "primary_route": self.primary_route,
            "criterion_routes": [c.to_dict() for c in self.criterion_routes],
            "evidence_region_ids": list(self.evidence_region_ids),
            "reason": self.reason,
        }


# 3. route_answer_evidence
def route_answer_evidence(
    answer: AnswerEvidence,
    criteria: Sequence[Criterion],
    *,
    has_budget: bool = True,
) -> RouteDecision:
    """Choose local, Gemini text, Gemini vision, or tutor review per criterion."""
    region_ids = tuple(r.region_id for r in answer.regions)
    uncertain = set(answer.uncertainty_flags)
    has_uncertainty = bool(
        uncertain & {"low_ocr_confidence", "mark_sensitive_symbol", "ambiguous_question_match", "clipped_page"}
    )

    if answer.status in {"missing", "unreadable", "needs_review"}:
        c_routes = tuple(
            CriterionRoute(
                criterion_id=c.criterion_id,
                route="tutor_review",
                rubric_blind=False,
                include_crop=True,
                reason=f"Answer status '{answer.status}' requires rescan or tutor review",
            )
            for c in criteria
        )
        return RouteDecision(
            answer_id=answer.answer_id,
            question_id=answer.question_id,
            answer_type=answer.answer_type,
            primary_route="tutor_review",
            criterion_routes=c_routes,
            evidence_region_ids=region_ids,
            reason=f"Unresolved evidence status: {answer.status}",
        )

    if answer.status == "confirmed_blank":
        c_routes = tuple(
            CriterionRoute(
                criterion_id=c.criterion_id,
                route="local",
                rubric_blind=False,
                include_crop=False,
                reason="Confirmed blank requires zero paid calls",
            )
            for c in criteria
        )
        return RouteDecision(
            answer_id=answer.answer_id,
            question_id=answer.question_id,
            answer_type=answer.answer_type,
            primary_route="local",
            criterion_routes=c_routes,
            evidence_region_ids=region_ids,
            reason="Confirmed blank handled locally",
        )

    if answer.answer_type == "mcq":
        cleaned_mcq = _MCQ_PREFIX_RE.sub("", answer.raw_ocr_text.strip()).strip()
        mcq_matches = _MCQ_ANSWER_RE.findall(cleaned_mcq)
        clear_single = len(mcq_matches) == 1 and not has_uncertainty
        route = "local" if clear_single else "tutor_review"
        reason = "Clear single MCQ selection checked locally" if clear_single else "Unclear or multiple MCQ marks routed to review"
        c_routes = tuple(
            CriterionRoute(
                criterion_id=c.criterion_id,
                route=route,
                rubric_blind=False,
                include_crop=not clear_single,
                reason=reason,
            )
            for c in criteria
        )
        return RouteDecision(
            answer_id=answer.answer_id,
            question_id=answer.question_id,
            answer_type=answer.answer_type,
            primary_route=route,
            criterion_routes=c_routes,
            evidence_region_ids=region_ids,
            reason=reason,
        )

    if answer.answer_type == "equation":
        if not has_budget or not answer.crop_refs:
            route = "tutor_review"
            reason = "Budget exhausted or missing equation crop; route to review"
        else:
            route = "gemini_vision"
            reason = "Rubric-blind Gemini vision literal transcription before local balance check"
        c_routes = tuple(
            CriterionRoute(
                criterion_id=c.criterion_id,
                route=route,
                rubric_blind=(route == "gemini_vision"),
                include_crop=(route == "gemini_vision"),
                reason=reason,
            )
            for c in criteria
        )
        return RouteDecision(
            answer_id=answer.answer_id,
            question_id=answer.question_id,
            answer_type=answer.answer_type,
            primary_route=route,
            criterion_routes=c_routes,
            evidence_region_ids=region_ids,
            reason=reason,
        )

    if answer.answer_type == "diagram":
        if not has_budget or not answer.crop_refs:
            route = "tutor_review"
            reason = "Budget exhausted or missing diagram crop; route to review"
        else:
            route = "gemini_vision"
            reason = "Diagram crop graded visually against label targets and connections"
        c_routes = tuple(
            CriterionRoute(
                criterion_id=c.criterion_id,
                route=route,
                rubric_blind=False,
                include_crop=True,
                reason=reason,
            )
            for c in criteria
        )
        return RouteDecision(
            answer_id=answer.answer_id,
            question_id=answer.question_id,
            answer_type=answer.answer_type,
            primary_route=route,
            criterion_routes=c_routes,
            evidence_region_ids=region_ids,
            reason=reason,
        )

    if answer.answer_type == "numerical":
        if has_uncertainty and answer.crop_refs:
            route = "gemini_vision" if has_budget else "tutor_review"
            reason = "Targeted vision for uncertain signs, decimals, exponents, or units"
        else:
            has_math = bool(re.search(r"=\s*[-+]?\d", answer.raw_ocr_text))
            if has_math:
                route = "local"
                reason = "Parseable numerical working checked locally"
            elif has_budget:
                route = "gemini_text"
                reason = "Remaining numerical criteria routed to Gemini text grading"
            else:
                route = "tutor_review"
                reason = "Budget exhausted; pending numerical criteria routed to review"

        c_routes = tuple(
            CriterionRoute(
                criterion_id=c.criterion_id,
                route=route,
                rubric_blind=False,
                include_crop=(route == "gemini_vision"),
                reason=reason,
            )
            for c in criteria
        )
        return RouteDecision(
            answer_id=answer.answer_id,
            question_id=answer.question_id,
            answer_type=answer.answer_type,
            primary_route=route,
            criterion_routes=c_routes,
            evidence_region_ids=region_ids,
            reason=reason,
        )

    # Theory
    c_routes_list: list[CriterionRoute] = []
    ocr_lower = answer.raw_ocr_text.lower()
    for c in criteria:
        matched_phrases = [p for p in c.accepted_phrases if p.lower() in ocr_lower]
        if (
            c.accepted_phrases
            and not c.required_relationships
            and len(matched_phrases) >= len(c.accepted_phrases)
            and not has_uncertainty
        ):
            c_routes_list.append(
                CriterionRoute(
                    criterion_id=c.criterion_id,
                    route="local",
                    rubric_blind=False,
                    include_crop=False,
                    reason="Sufficient local rubric phrase support",
                )
            )
        elif not has_budget:
            c_routes_list.append(
                CriterionRoute(
                    criterion_id=c.criterion_id,
                    route="tutor_review",
                    rubric_blind=False,
                    include_crop=has_uncertainty,
                    reason="Budget exhausted; pending theory criterion routed to review",
                )
            )
        else:
            c_routes_list.append(
                CriterionRoute(
                    criterion_id=c.criterion_id,
                    route="gemini_text",
                    rubric_blind=False,
                    include_crop=(has_uncertainty and bool(answer.crop_refs)),
                    reason="Theory criterion routed to Gemini text grading",
                )
            )

    routes_present = {cr.route for cr in c_routes_list}
    if "gemini_text" in routes_present:
        primary = "gemini_text"
    elif "tutor_review" in routes_present:
        primary = "tutor_review"
    else:
        primary = "local"

    return RouteDecision(
        answer_id=answer.answer_id,
        question_id=answer.question_id,
        answer_type=answer.answer_type,
        primary_route=primary,
        criterion_routes=tuple(c_routes_list),
        evidence_region_ids=region_ids,
        reason=f"Theory routed primarily via {primary}",
    )


@dataclass(frozen=True, slots=True)
class GeminiBatchLimits:
    """Bounded batching limits for Gemini requests."""

    max_items_per_batch: int = 8
    max_input_tokens_per_batch: int = 8000
    max_output_tokens_per_batch: int = 2000


@dataclass(frozen=True, slots=True)
class GeminiBatchItem:
    """Single item placed into a Gemini batch using opaque answer_id."""

    answer_id: str
    question_id: str
    task_kind: str  # gemini_text_grading | gemini_vision_transcription | gemini_vision_diagram
    rubric_blind: bool
    requested_criterion_ids: tuple[str, ...]
    allowed_region_ids: tuple[str, ...]
    payload: dict[str, Any]
    crop_byte_refs: tuple[str, ...] = ()
    estimated_input_tokens: int = 250
    estimated_output_tokens: int = 120


@dataclass(frozen=True, slots=True)
class GeminiBatch:
    """Single bounded Gemini batch mapped to a Stage 01A ProviderRequest."""

    batch_id: str
    task_kind: str
    rubric_blind: bool
    items: tuple[GeminiBatchItem, ...]
    provider_request: ProviderRequest


@dataclass(frozen=True, slots=True)
class ProviderPlan:
    """Combined Gemini batches and Stage 01A budget CallPlan."""

    batches: tuple[GeminiBatch, ...]
    call_plan: CallPlan
    local_item_count: int
    tutor_review_item_count: int
    text_request_count: int
    vision_request_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "local_item_count": self.local_item_count,
            "tutor_review_item_count": self.tutor_review_item_count,
            "text_request_count": self.text_request_count,
            "vision_request_count": self.vision_request_count,
            "batch_count": len(self.batches),
            "call_plan": self.call_plan.to_dict(),
        }


# 4. build_gemini_batches
def build_gemini_batches(
    items: Sequence[tuple[AnswerEvidence, RouteDecision, Sequence[Criterion]]],
    limits: GeminiBatchLimits,
    *,
    policy: GatewayPolicy,
    scope: Scope,
    storage: PrivateBlobStorage,
    rubric_revision: str | None = None,
    stage: str = "grading",
) -> ProviderPlan:
    """Batch compatible Gemini items within limits; isolate rubric-blind vision; plan via 01A."""
    local_count = 0
    review_count = 0
    grouped: dict[str, list[GeminiBatchItem]] = {
        "gemini_text_grading": [],
        "gemini_vision_transcription": [],
        "gemini_vision_diagram": [],
    }

    for answer, decision, criteria in items:
        if decision.primary_route == "local":
            local_count += 1
            continue
        if decision.primary_route == "tutor_review":
            review_count += 1
            continue

        crit_routes_map = {cr.criterion_id: cr for cr in decision.criterion_routes}
        active_criteria = [
            c for c in criteria if crit_routes_map.get(c.criterion_id) and crit_routes_map[c.criterion_id].route in {"gemini_text", "gemini_vision"}
        ]
        if not active_criteria:
            local_count += 1
            continue

        if decision.primary_route == "gemini_vision":
            is_blind = any(crit_routes_map[c.criterion_id].rubric_blind for c in active_criteria)
            task_kind = "gemini_vision_transcription" if is_blind else "gemini_vision_diagram"
            # Verify scoped crop bytes exist only for vision items
            resolved_crops: list[str] = []
            for cref in answer.crop_refs:
                if storage.exists(scope, cref):
                    _ = len(storage.read_bytes(scope, cref))
                    resolved_crops.append(cref)
        else:
            is_blind = False
            task_kind = "gemini_text_grading"
            resolved_crops = []

        # Never transmit student identity (`script_ref`) or unrelated pages
        payload: dict[str, Any] = {
            "answer_id": answer.answer_id,
            "question_id": answer.question_id,
            "answer_type": answer.answer_type,
            "regions": [
                {
                    "region_id": r.region_id,
                    "page": r.page,
                    "bbox": list(r.bbox),
                    "line_text": r.line_text,
                    "confidence": r.confidence,
                }
                for r in answer.regions
            ],
        }
        if not is_blind:
            payload["criteria"] = [
                {
                    "criterion_id": c.criterion_id,
                    "description": c.description,
                    "max_half_marks": c.awarded_half_marks,
                }
                for c in active_criteria
            ]
        else:
            payload["task"] = "literal_transcription_only_no_rubric"

        est_in = max(120, len(answer.raw_ocr_text) // 3 + (800 * len(resolved_crops)))
        est_out = 100 * len(active_criteria) if not is_blind else 150

        grouped[task_kind].append(
            GeminiBatchItem(
                answer_id=answer.answer_id,
                question_id=answer.question_id,
                task_kind=task_kind,
                rubric_blind=is_blind,
                requested_criterion_ids=tuple(c.criterion_id for c in active_criteria),
                allowed_region_ids=tuple(r.region_id for r in answer.regions),
                payload=payload,
                crop_byte_refs=tuple(resolved_crops),
                estimated_input_tokens=est_in,
                estimated_output_tokens=est_out,
            )
        )

    batches: list[GeminiBatch] = []
    provider_requests: list[ProviderRequest] = []
    text_reqs = 0
    vision_reqs = 0

    for task_kind, task_items in grouped.items():
        if not task_items:
            continue
        current: list[GeminiBatchItem] = []
        cur_in = 0
        cur_out = 0

        def _flush_batch(chunk: list[GeminiBatchItem], idx: int) -> None:
            nonlocal text_reqs, vision_reqs
            is_blind = chunk[0].rubric_blind
            is_vision = task_kind.startswith("gemini_vision")
            if is_vision:
                vision_reqs += 1
            else:
                text_reqs += 1

            batch_seed = "|".join(it.answer_id for it in chunk)
            batch_hash = hashlib.sha256(batch_seed.encode("utf-8")).hexdigest()
            batch_id = f"gbat_{task_kind}_{idx}_{batch_hash[:10]}"
            req_stage = "extraction" if is_blind else stage
            crop_count = sum(len(it.crop_byte_refs) for it in chunk)

            req = ProviderRequest(
                stage=req_stage,
                request_claim=f"{req_stage}:{batch_id}",
                input_hashes={"batch_sha256": batch_hash},
                preprocessing_revision="prep_v1",
                provider_alias="gemini",
                model_name=policy.rate_card.model_name,
                prompt_revision="gemini_prompt_v1",
                schema_revision="gemini_reply_v1",
                payload={"batch_id": batch_id, "items": [it.payload for it in chunk]},
                rubric_revision=None if is_blind else rubric_revision,
                input_tokens_bound=sum(it.estimated_input_tokens for it in chunk),
                output_tokens_bound=sum(it.estimated_output_tokens for it in chunk),
                image_count_bound=crop_count,
            )
            batches.append(
                GeminiBatch(
                    batch_id=batch_id,
                    task_kind=task_kind,
                    rubric_blind=is_blind,
                    items=tuple(chunk),
                    provider_request=req,
                )
            )
            provider_requests.append(req)

        batch_idx = 1
        for it in task_items:
            exceeds = bool(
                current
                and (
                    len(current) >= limits.max_items_per_batch
                    or (cur_in + it.estimated_input_tokens) > limits.max_input_tokens_per_batch
                    or (cur_out + it.estimated_output_tokens) > limits.max_output_tokens_per_batch
                )
            )
            if exceeds:
                _flush_batch(current, batch_idx)
                batch_idx += 1
                current = []
                cur_in = 0
                cur_out = 0
            current.append(it)
            cur_in += it.estimated_input_tokens
            cur_out += it.estimated_output_tokens

        if current:
            _flush_batch(current, batch_idx)

    call_plan = plan_provider_calls(provider_requests, policy, scope=scope, storage=storage)
    return ProviderPlan(
        batches=tuple(batches),
        call_plan=call_plan,
        local_item_count=local_count,
        tutor_review_item_count=review_count,
        text_request_count=text_reqs,
        vision_request_count=vision_reqs,
    )


@dataclass(frozen=True, slots=True)
class ValidatedCriterionResult:
    """Validated Gemini criterion grading output or pending fallback."""

    answer_id: str
    criterion_id: str
    status: str  # scored | pending
    awarded_half_marks: int | None
    evidence_region_ids: tuple[str, ...]
    rationale: str
    review_reason: str | None = None


@dataclass(frozen=True, slots=True)
class ValidatedItems:
    """Validated results, rejected items, and deterministic per-answer totals."""

    accepted: tuple[ValidatedCriterionResult, ...]
    pending: tuple[ValidatedCriterionResult, ...]
    rejected_reasons: tuple[dict[str, str], ...]
    totals_by_answer: dict[str, int]


# 5. validate_gemini_results
def validate_gemini_results(
    batch: GeminiBatch,
    response: Mapping[str, Any],
    *,
    criteria_by_id: Mapping[str, Criterion],
) -> ValidatedItems:
    """Validate answer/criterion IDs, evidence regions, and half-mark bounds; total locally."""
    expected_items = {it.answer_id: it for it in batch.items}
    expected_pairs: set[tuple[str, str]] = {
        (it.answer_id, cid) for it in batch.items for cid in it.requested_criterion_ids
    }

    raw_results = response.get("results")
    if not isinstance(raw_results, list):
        pending = tuple(
            ValidatedCriterionResult(
                answer_id=aid,
                criterion_id=cid,
                status="pending",
                awarded_half_marks=None,
                evidence_region_ids=(),
                rationale="",
                review_reason="Invalid or missing Gemini results payload",
            )
            for aid, cid in sorted(expected_pairs)
        )
        return ValidatedItems(
            accepted=(),
            pending=pending,
            rejected_reasons=({"code": "invalid_response", "message": "Missing results list"},),
            totals_by_answer={aid: 0 for aid in expected_items},
        )

    seen_pairs: set[tuple[str, str]] = set()
    accepted: list[ValidatedCriterionResult] = []
    pending_list: list[ValidatedCriterionResult] = []
    rejected: list[dict[str, str]] = []
    totals: dict[str, int] = {aid: 0 for aid in expected_items}

    for entry in raw_results:
        if not isinstance(entry, dict):
            rejected.append({"code": "malformed_entry", "message": "Result entry is not an object"})
            continue

        aid = str(entry.get("answer_id") or "")
        cid = str(entry.get("criterion_id") or "")
        pair = (aid, cid)

        if aid not in expected_items or pair not in expected_pairs:
            rejected.append(
                {"code": "unknown_id", "message": f"Unknown answer/criterion pair ({aid}, {cid})"}
            )
            continue

        if pair in seen_pairs:
            rejected.append(
                {"code": "duplicate_id", "message": f"Duplicate result for ({aid}, {cid})"}
            )
            continue
        seen_pairs.add(pair)

        item = expected_items[aid]
        crit = criteria_by_id.get(cid)
        ev_ids = tuple(str(x) for x in entry.get("evidence_region_ids", []))
        invalid_refs = [rid for rid in ev_ids if rid not in item.allowed_region_ids]
        if invalid_refs:
            rejected.append(
                {
                    "code": "unsupported_evidence_ref",
                    "message": f"Unsupported region refs {invalid_refs} for ({aid}, {cid})",
                }
            )
            pending_list.append(
                ValidatedCriterionResult(
                    answer_id=aid,
                    criterion_id=cid,
                    status="pending",
                    awarded_half_marks=None,
                    evidence_region_ids=(),
                    rationale=str(entry.get("rationale", "")),
                    review_reason="Unsupported evidence region reference in provider reply",
                )
            )
            continue

        raw_status = str(entry.get("status", "scored")).lower()
        awarded = entry.get("awarded_half_marks")
        if raw_status == "pending" or awarded is None:
            pending_list.append(
                ValidatedCriterionResult(
                    answer_id=aid,
                    criterion_id=cid,
                    status="pending",
                    awarded_half_marks=None,
                    evidence_region_ids=ev_ids,
                    rationale=str(entry.get("rationale", "")),
                    review_reason=str(entry.get("review_reason") or "Marked pending by grader"),
                )
            )
            continue

        try:
            awarded_int = int(awarded)
        except (TypeError, ValueError):
            awarded_int = -1

        max_hm = crit.awarded_half_marks if crit is not None else 0
        if awarded_int < 0 or awarded_int > max_hm:
            rejected.append(
                {
                    "code": "marks_out_of_bounds",
                    "message": f"Awarded {awarded} exceeds bounds [0, {max_hm}] for ({aid}, {cid})",
                }
            )
            pending_list.append(
                ValidatedCriterionResult(
                    answer_id=aid,
                    criterion_id=cid,
                    status="pending",
                    awarded_half_marks=None,
                    evidence_region_ids=(),
                    rationale=str(entry.get("rationale", "")),
                    review_reason="Provider marks outside criterion bounds",
                )
            )
            continue

        accepted.append(
            ValidatedCriterionResult(
                answer_id=aid,
                criterion_id=cid,
                status="scored",
                awarded_half_marks=awarded_int,
                evidence_region_ids=ev_ids,
                rationale=str(entry.get("rationale", "")),
                review_reason=entry.get("review_reason"),
            )
        )
        totals[aid] = totals.get(aid, 0) + awarded_int

    for pair in sorted(expected_pairs - seen_pairs):
        pending_list.append(
            ValidatedCriterionResult(
                answer_id=pair[0],
                criterion_id=pair[1],
                status="pending",
                awarded_half_marks=None,
                evidence_region_ids=(),
                rationale="",
                review_reason="Missing result in provider reply",
            )
        )

    return ValidatedItems(
        accepted=tuple(accepted),
        pending=tuple(pending_list),
        rejected_reasons=tuple(rejected),
        totals_by_answer=totals,
    )
