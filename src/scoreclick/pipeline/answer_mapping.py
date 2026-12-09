"""Stage 06 · answer mapping: region detection, matching, continuations, blank checks, and overrides."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any, Mapping, Sequence

from PIL import Image, ImageDraw
from sqlalchemy import text

from scoreclick.core.auth import Scope
from scoreclick.core.domain import AnswerDisposition, ScriptRevisionState
from scoreclick.core.errors import InvalidInputError
from scoreclick.db.engine import DatabaseService
from scoreclick.pipeline.exam_intake import ExamDraft, QuestionItem, RenderedPage
from scoreclick.pipeline.ocr_routing import PageOcr
from scoreclick.pipeline.script_intake import PageQuality, ScriptPages
from scoreclick.storage.blobs import PrivateBlobStorage

_ANS_HEADER_RE = re.compile(
    r"^(?:Ans(?:wer)?\.?\s*|Q\.?\s*|Question\s+)?(\d+)([A-Za-z])?(?:\(([a-z]{1,3}|i{1,4})\))?\s*[:\.\)\-]?\s*(.*)$",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class Region:
    """Detected text, working, or drawing region preserving reading order and page coordinates."""

    region_id: str
    page_number: int
    order_index: int
    kind: str  # text | working | drawing
    bbox: tuple[float, float, float, float]
    polygon: tuple[tuple[float, float], ...]
    text: str
    confidence: float
    transform: dict[str, Any]
    crop_blob_key: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "region_id": self.region_id,
            "page_number": self.page_number,
            "order_index": self.order_index,
            "kind": self.kind,
            "bbox": [round(v, 6) for v in self.bbox],
            "polygon": [[round(x, 6), round(y, 6)] for x, y in self.polygon],
            "text": self.text,
            "confidence": round(self.confidence, 4),
            "transform": self.transform,
            "crop_blob_key": self.crop_blob_key,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Region:
        bbox = raw.get("bbox", [0.0, 0.0, 1.0, 1.0])
        poly = tuple((float(p[0]), float(p[1])) for p in raw.get("polygon", []))
        return cls(
            region_id=str(raw["region_id"]),
            page_number=int(raw["page_number"]),
            order_index=int(raw.get("order_index", 0)),
            kind=str(raw.get("kind", "text")),
            bbox=(float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])),
            polygon=poly,
            text=str(raw.get("text", "")),
            confidence=float(raw.get("confidence", 0.0)),
            transform=dict(raw.get("transform", {})),
            crop_blob_key=raw.get("crop_blob_key"),
        )


@dataclass(frozen=True, slots=True)
class Candidate:
    """Proposed match between a region and a canonical question ID."""

    region: Region
    question_id: str | None
    score: float
    is_explicit_marker: bool
    alternates: tuple[tuple[str, float], ...] = ()
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class MappedAnswer:
    """Assembled regions belonging to one question (including continuations and diagrams)."""

    question_id: str
    regions: tuple[Region, ...]
    ambiguous: bool = False
    alternate_question_ids: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "question_id": self.question_id,
            "regions": [r.to_dict() for r in self.regions],
            "ambiguous": self.ambiguous,
            "alternate_question_ids": list(self.alternate_question_ids),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> MappedAnswer:
        return cls(
            question_id=str(raw["question_id"]),
            regions=tuple(Region.from_dict(r) for r in raw.get("regions", [])),
            ambiguous=bool(raw.get("ambiguous", False)),
            alternate_question_ids=tuple(str(x) for x in raw.get("alternate_question_ids", [])),
        )


@dataclass(frozen=True, slots=True)
class AnswerMap:
    """Complete mapping of regions to exam questions for a script."""

    script_id: str
    exam_id: str
    answers_by_question: dict[str, MappedAnswer]
    unassigned_regions: tuple[Region, ...]
    ambiguous_choice_groups: tuple[str, ...]
    dispositions: dict[str, AnswerDisposition] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "script_id": self.script_id,
            "exam_id": self.exam_id,
            "answers_by_question": {k: v.to_dict() for k, v in self.answers_by_question.items()},
            "unassigned_regions": [r.to_dict() for r in self.unassigned_regions],
            "ambiguous_choice_groups": list(self.ambiguous_choice_groups),
            "dispositions": {k: v.value for k, v in self.dispositions.items()},
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> AnswerMap:
        return cls(
            script_id=str(raw["script_id"]),
            exam_id=str(raw["exam_id"]),
            answers_by_question={
                str(k): MappedAnswer.from_dict(v)
                for k, v in raw.get("answers_by_question", {}).items()
            },
            unassigned_regions=tuple(Region.from_dict(r) for r in raw.get("unassigned_regions", [])),
            ambiguous_choice_groups=tuple(str(x) for x in raw.get("ambiguous_choice_groups", [])),
            dispositions={
                str(k): AnswerDisposition(str(v))
                for k, v in raw.get("dispositions", {}).items()
            },
        )


@dataclass(frozen=True, slots=True)
class MappingEdit:
    """Tutor override moving one or more regions between questions."""

    source_question_id: str
    destination_question_id: str
    region_ids: tuple[str, ...]
    reason: str = ""


@dataclass(frozen=True, slots=True)
class MapRevision:
    """Committed versioned answer map with invalidation audit summary."""

    map_revision_id: str
    script_revision_id: str
    script_id: str
    version: int
    answer_map: AnswerMap
    override_history: tuple[dict[str, Any], ...] = ()
    invalidated_question_ids: tuple[str, ...] = ()
    invalidated_choice_groups: tuple[str, ...] = ()
    invalidated_approvals_count: int = 0
    recomputed_total_half_marks: int = 0
    requires_fresh_approval: bool = False


def _save_crop_if_requested(
    page_image: Image.Image | None,
    bbox: tuple[float, float, float, float],
    region_id: str,
    script_id: str,
    *,
    scope: Scope | None,
    storage: PrivateBlobStorage | None,
) -> str | None:
    if page_image is None or scope is None or storage is None:
        return None
    w, h = page_image.size
    left = max(0, int(bbox[0] * w) - 4)
    top = max(0, int(bbox[1] * h) - 4)
    right = min(w, max(left + 8, int(bbox[2] * w) + 4))
    bottom = min(h, max(top + 8, int(bbox[3] * h) + 4))
    crop = page_image.crop((left, top, right, bottom))
    buf = BytesIO()
    crop.save(buf, format="PNG")
    blob_key = f"crops/{script_id}/{region_id}.png"
    storage.write_bytes(scope, blob_key, buf.getvalue())
    return blob_key


def _rects_overlap(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
    *,
    pad: float = 0.02,
) -> bool:
    return not (
        a[2] < (b[0] - pad)
        or a[0] > (b[2] + pad)
        or a[3] < (b[1] - pad)
        or a[1] > (b[3] + pad)
    )


def _detect_drawing_bboxes(
    page_image: Image.Image,
    ocr_bboxes: list[tuple[float, float, float, float]],
) -> list[tuple[float, float, float, float]]:
    """Detect significant dark-ink drawing blocks that do not overlap OCR text lines."""
    gray = page_image.convert("L")
    w, h = gray.size
    grid_cols, grid_rows = 24, 32
    cell_w = max(1, w // grid_cols)
    cell_h = max(1, h // grid_rows)
    active_cells: list[tuple[int, int]] = []

    for gy in range(grid_rows):
        y0 = gy * cell_h
        y1 = min(h, y0 + cell_h)
        for gx in range(grid_cols):
            x0 = gx * cell_w
            x1 = min(w, x0 + cell_w)
            cell_norm = (x0 / w, y0 / h, x1 / w, y1 / h)
            if any(_rects_overlap(cell_norm, b, pad=0.02) for b in ocr_bboxes):
                continue
            patch = gray.crop((x0, y0, x1, y1))
            pxs = list(patch.getdata())
            dark = sum(1 for p in pxs if p < 180)
            if dark / max(1, len(pxs)) > 0.03:
                active_cells.append((gx, gy))

    if len(active_cells) < 4:
        return []

    min_gx = min(c[0] for c in active_cells)
    max_gx = max(c[0] for c in active_cells)
    min_gy = min(c[1] for c in active_cells)
    max_gy = max(c[1] for c in active_cells)
    bbox = (
        min_gx / grid_cols,
        min_gy / grid_rows,
        min(1.0, (max_gx + 1) / grid_cols),
        min(1.0, (max_gy + 1) / grid_rows),
    )
    if (bbox[3] - bbox[1]) < 0.05:
        return []
    return [bbox]


def _classify_region_kind(text_val: str) -> str:
    if re.search(r"(\bdraw\b|\bdiagram\b|\bfig\b|\blabel\b)", text_val, re.IGNORECASE):
        return "drawing"
    if re.search(r"(=|->|⇌|\d+\s*[\+\-\*/]\s*\d+|\b(ohm|volt|amp|mol)\b)", text_val, re.IGNORECASE):
        return "working"
    return "text"


# 1. detect_answer_regions
def detect_answer_regions(
    script_pages: ScriptPages,
    *,
    page_ocrs: Sequence[PageOcr] | None = None,
    scope: Scope | None = None,
    storage: PrivateBlobStorage | None = None,
) -> list[Region]:
    """Use page OCR regions and original scan to identify text, working, and drawing regions."""
    ocr_by_page = {po.page_number: po for po in (page_ocrs or ())}
    regions: list[Region] = []
    order_counter = 0

    for pg in script_pages.pages:
        page_img: Image.Image | None = None
        if scope is not None and storage is not None and storage.exists(scope, pg.page_blob_key):
            page_img = Image.open(BytesIO(storage.read_bytes(scope, pg.page_blob_key)))

        try:
            page_ocr = ocr_by_page.get(pg.page_number)
            ocr_bboxes: list[tuple[float, float, float, float]] = []

            if page_ocr is not None and page_ocr.lines:
                raw_items = [
                    (ln.bbox, ln.polygon, ln.text, ln.confidence)
                    for ln in page_ocr.lines
                ]
            else:
                raw_items = [
                    (
                        ln.bbox,
                        (
                            (ln.bbox[0], ln.bbox[1]),
                            (ln.bbox[2], ln.bbox[1]),
                            (ln.bbox[2], ln.bbox[3]),
                            (ln.bbox[0], ln.bbox[3]),
                        ),
                        ln.text,
                        0.95,
                    )
                    for ln in pg.lines
                ]

            raw_items.sort(key=lambda item: (round(item[0][1], 4), round(item[0][0], 4)))
            for bbox, poly, txt, conf in raw_items:
                ocr_bboxes.append(bbox)
                kind = _classify_region_kind(txt)
                seed = f"{script_pages.script_input.script_id}:p{pg.page_number}:o{order_counter}:{txt[:24]}"
                rid = f"reg_{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:12]}"
                crop_key = _save_crop_if_requested(
                    page_img,
                    bbox,
                    rid,
                    script_pages.script_input.script_id,
                    scope=scope,
                    storage=storage,
                )
                regions.append(
                    Region(
                        region_id=rid,
                        page_number=pg.page_number,
                        order_index=order_counter,
                        kind=kind,
                        bbox=bbox,
                        polygon=poly,
                        text=txt,
                        confidence=conf,
                        transform=pg.transform,
                        crop_blob_key=crop_key,
                    )
                )
                order_counter += 1

            if page_img is not None:
                for draw_bbox in _detect_drawing_bboxes(page_img, ocr_bboxes):
                    seed = f"{script_pages.script_input.script_id}:p{pg.page_number}:draw:{order_counter}"
                    rid = f"reg_{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:12]}"
                    poly = (
                        (draw_bbox[0], draw_bbox[1]),
                        (draw_bbox[2], draw_bbox[1]),
                        (draw_bbox[2], draw_bbox[3]),
                        (draw_bbox[0], draw_bbox[3]),
                    )
                    crop_key = _save_crop_if_requested(
                        page_img,
                        draw_bbox,
                        rid,
                        script_pages.script_input.script_id,
                        scope=scope,
                        storage=storage,
                    )
                    regions.append(
                        Region(
                            region_id=rid,
                            page_number=pg.page_number,
                            order_index=order_counter,
                            kind="drawing",
                            bbox=draw_bbox,
                            polygon=poly,
                            text="",
                            confidence=0.85,
                            transform=pg.transform,
                            crop_blob_key=crop_key,
                        )
                    )
                    order_counter += 1
        finally:
            if page_img is not None:
                page_img.close()

    regions.sort(key=lambda r: (r.page_number, r.order_index))
    return regions


# 2. propose_question_matches
def propose_question_matches(regions: Sequence[Region], exam: ExamDraft) -> list[Candidate]:
    """Combine numbering, subparts, content, and adjacency to propose question matches."""
    valid_qids = {q.question_id for q in exam.questions}
    num_to_qids: dict[str, list[str]] = {}
    q_tokens: dict[str, set[str]] = {}
    for q in exam.questions:
        base_num = re.sub(r"^Q(\d+).*$", r"\1", q.question_id)
        num_to_qids.setdefault(base_num, []).append(q.question_id)
        toks = set(re.findall(r"[a-z0-9]{3,}", q.prompt.lower()))
        q_tokens[q.question_id] = toks

    candidates: list[Candidate] = []
    active_qid: str | None = None

    for reg in regions:
        cleaned = reg.text.strip()
        m = _ANS_HEADER_RE.match(cleaned) if cleaned else None
        matched_qid: str | None = None
        score = 0.0
        explicit = False
        alternates: list[tuple[str, float]] = []
        evidence: list[str] = []

        if m and (cleaned.lower().startswith(("q", "ans", "question")) or re.match(r"^\d+[A-Za-z]?[\.\):]", cleaned)):
            q_num = m.group(1)
            opt = (m.group(2) or "").upper()
            cand_id = f"Q{q_num}.{opt}" if opt else f"Q{q_num}"
            if cand_id in valid_qids:
                matched_qid = cand_id
                score = 0.95
                explicit = True
                evidence.append(f"explicit_marker:{cand_id}")
            elif not opt and len(num_to_qids.get(q_num, [])) >= 1:
                opts = num_to_qids[q_num]
                if len(opts) == 1:
                    matched_qid = opts[0]
                    score = 0.92
                    explicit = True
                    evidence.append(f"explicit_number:{q_num}")
                else:
                    # Disambiguate OR options using keyword overlap
                    r_toks = set(re.findall(r"[a-z0-9]{3,}", cleaned.lower()))
                    scored_opts = sorted(
                        [(oid, len(r_toks & q_tokens[oid])) for oid in opts],
                        key=lambda x: -x[1],
                    )
                    matched_qid = scored_opts[0][0]
                    score = 0.75 if scored_opts[0][1] > scored_opts[1][1] else 0.5
                    explicit = True
                    alternates = [(oid, 0.5) for oid, _ in scored_opts[1:]]
                    evidence.append(f"or_number_match:{q_num}")

        if matched_qid is None and active_qid is not None:
            matched_qid = active_qid
            score = 0.72 if reg.kind != "drawing" else 0.78
            evidence.append(f"continuation_from:{active_qid}")

        if matched_qid is not None:
            active_qid = matched_qid

        candidates.append(
            Candidate(
                region=reg,
                question_id=matched_qid,
                score=score,
                is_explicit_marker=explicit,
                alternates=tuple(alternates),
                evidence=tuple(evidence),
            )
        )

    return candidates


# 3. assemble_answer_regions
def assemble_answer_regions(
    candidates: Sequence[Candidate],
    exam: ExamDraft,
    *,
    script_id: str = "",
) -> AnswerMap:
    """Join continuations and diagrams; track ambiguous OR choices; prevent region double counting."""
    grouped: dict[str, list[Region]] = {}
    ambiguous_qids: set[str] = set()
    alt_map: dict[str, set[str]] = {}
    used_region_ids: set[str] = set()
    unassigned: list[Region] = []

    for cand in candidates:
        rid = cand.region.region_id
        if rid in used_region_ids:
            continue

        if cand.question_id is None:
            unassigned.append(cand.region)
            continue

        used_region_ids.add(rid)
        grouped.setdefault(cand.question_id, []).append(cand.region)
        if cand.alternates and cand.score < 0.7:
            ambiguous_qids.add(cand.question_id)
            alt_map.setdefault(cand.question_id, set()).update(a[0] for a in cand.alternates)

    # Check if multiple options in the same OR choice group were attempted
    choice_groups_present: dict[str, list[str]] = {}
    for q in exam.questions:
        if q.choice_group_id and q.question_id in grouped:
            choice_groups_present.setdefault(q.choice_group_id, []).append(q.question_id)

    ambiguous_choice_groups = tuple(
        sorted(gid for gid, qids in choice_groups_present.items() if len(qids) > 1)
    )
    for gid in ambiguous_choice_groups:
        for qid in choice_groups_present[gid]:
            ambiguous_qids.add(qid)

    answers_by_question: dict[str, MappedAnswer] = {}
    for qid, regs in grouped.items():
        ordered = tuple(sorted(regs, key=lambda r: (r.page_number, r.order_index)))
        answers_by_question[qid] = MappedAnswer(
            question_id=qid,
            regions=ordered,
            ambiguous=(qid in ambiguous_qids),
            alternate_question_ids=tuple(sorted(alt_map.get(qid, set()))),
        )

    return AnswerMap(
        script_id=script_id,
        exam_id=exam.exam_id,
        answers_by_question=answers_by_question,
        unassigned_regions=tuple(unassigned),
        ambiguous_choice_groups=ambiguous_choice_groups,
        dispositions={},
    )


# 4. resolve_blank_status
def resolve_blank_status(
    question: QuestionItem,
    answer_map: AnswerMap,
    page_quality_map: Mapping[int, PageQuality] | None = None,
    *,
    missing_page_suspected: bool = False,
) -> AnswerDisposition:
    """Confirm blank only when supporting page evidence is sufficient; missing/unreadable -> review."""
    mapped = answer_map.answers_by_question.get(question.question_id)

    if missing_page_suspected:
        return AnswerDisposition.NEEDS_REVIEW

    if page_quality_map:
        for pq in page_quality_map.values():
            if pq.unreadable or pq.clipped:
                return AnswerDisposition.NEEDS_REVIEW

    if mapped is not None and mapped.regions:
        if mapped.ambiguous:
            return AnswerDisposition.NEEDS_REVIEW
        if question.choice_group_id and question.choice_group_id in answer_map.ambiguous_choice_groups:
            return AnswerDisposition.NEEDS_REVIEW
        return AnswerDisposition.MATCHED

    # No regions mapped for this question:
    # If question belongs to an OR group where the sibling option WAS answered cleanly, this unattempted option is blank.
    if page_quality_map is not None and len(page_quality_map) == 0:
        return AnswerDisposition.NEEDS_REVIEW

    return AnswerDisposition.CONFIRMED_BLANK


def finalize_answer_map_dispositions(
    answer_map: AnswerMap,
    exam: ExamDraft,
    page_quality_map: Mapping[int, PageQuality] | None = None,
    *,
    missing_page_suspected: bool = False,
) -> AnswerMap:
    """Compute dispositions across all exam questions."""
    disps: dict[str, AnswerDisposition] = {}
    for q in exam.questions:
        disps[q.question_id] = resolve_blank_status(
            q,
            answer_map,
            page_quality_map,
            missing_page_suspected=missing_page_suspected,
        )
    return AnswerMap(
        script_id=answer_map.script_id,
        exam_id=answer_map.exam_id,
        answers_by_question=answer_map.answers_by_question,
        unassigned_regions=answer_map.unassigned_regions,
        ambiguous_choice_groups=answer_map.ambiguous_choice_groups,
        dispositions=disps,
    )


# 5. apply_mapping_override
def apply_mapping_override(
    map_revision: MapRevision,
    edit: MappingEdit,
    tutor: str,
    *,
    exam: ExamDraft,
    scope: Scope,
    db: DatabaseService,
) -> MapRevision:
    """Move mapped regions and atomically invalidate affected questions, totals, feedback, and approvals."""
    tutor_id = tutor.strip()
    if not tutor_id:
        raise InvalidInputError("Tutor actor ID is required for mapping override")

    valid_qids = {q.question_id: q for q in exam.questions}
    src_qid = edit.source_question_id
    dst_qid = edit.destination_question_id
    if src_qid not in valid_qids or dst_qid not in valid_qids:
        raise InvalidInputError(f"Unknown question_id in mapping override: {src_qid} -> {dst_qid}")
    if src_qid == dst_qid:
        raise InvalidInputError("Source and destination question IDs must differ")
    if not edit.region_ids:
        raise InvalidInputError("At least one region_id must be specified in mapping override")

    cur_map = map_revision.answer_map
    src_mapped = cur_map.answers_by_question.get(src_qid)
    if src_mapped is None:
        raise InvalidInputError(f"Source question '{src_qid}' has no mapped regions")

    move_set = set(edit.region_ids)
    src_region_ids = {r.region_id for r in src_mapped.regions}
    missing_rids = move_set - src_region_ids
    if missing_rids:
        raise InvalidInputError(
            f"Region IDs {sorted(missing_rids)} do not belong to '{src_qid}'"
        )

    moving_regions = [r for r in src_mapped.regions if r.region_id in move_set]
    remaining_src = tuple(r for r in src_mapped.regions if r.region_id not in move_set)

    new_answers = dict(cur_map.answers_by_question)
    if remaining_src:
        new_answers[src_qid] = MappedAnswer(
            question_id=src_qid,
            regions=remaining_src,
            ambiguous=False,
            alternate_question_ids=src_mapped.alternate_question_ids,
        )
    else:
        new_answers.pop(src_qid, None)

    dst_existing = new_answers.get(dst_qid)
    dst_combined = tuple(
        sorted(
            list(dst_existing.regions if dst_existing else ()) + moving_regions,
            key=lambda r: (r.page_number, r.order_index),
        )
    )
    new_answers[dst_qid] = MappedAnswer(
        question_id=dst_qid,
        regions=dst_combined,
        ambiguous=False,
        alternate_question_ids=dst_existing.alternate_question_ids if dst_existing else (),
    )

    new_disps = dict(cur_map.dispositions)
    new_disps[src_qid] = (
        AnswerDisposition.MATCHED if remaining_src else AnswerDisposition.CONFIRMED_BLANK
    )
    new_disps[dst_qid] = AnswerDisposition.MATCHED

    updated_map = AnswerMap(
        script_id=cur_map.script_id,
        exam_id=cur_map.exam_id,
        answers_by_question=new_answers,
        unassigned_regions=cur_map.unassigned_regions,
        ambiguous_choice_groups=tuple(
            gid
            for gid in cur_map.ambiguous_choice_groups
            if gid not in {valid_qids[src_qid].choice_group_id, valid_qids[dst_qid].choice_group_id}
        ),
        dispositions=new_disps,
    )

    affected_choice_groups = sorted(
        {
            cg
            for cg in (valid_qids[src_qid].choice_group_id, valid_qids[dst_qid].choice_group_id)
            if cg is not None
        }
    )
    affected_qids = sorted(
        {src_qid, dst_qid}
        | {
            q.question_id
            for q in exam.questions
            if q.choice_group_id in affected_choice_groups
        }
    )

    now = datetime.now(timezone.utc)
    override_entry = {
        "from_question_id": src_qid,
        "to_question_id": dst_qid,
        "region_ids": list(edit.region_ids),
        "reason": edit.reason,
        "tutor": tutor_id,
        "at": now.isoformat(),
        "invalidated_question_ids": affected_qids,
        "invalidated_choice_groups": affected_choice_groups,
    }
    new_history = map_revision.override_history + (override_entry,)
    next_version = map_revision.version + 1
    new_map_rev_id = f"amap_{map_revision.script_id}_v{next_version}_{uuid.uuid4().hex[:8]}"

    with db.engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE answer_map_revisions SET is_current = FALSE "
                "WHERE centre_id = :cid AND script_revision_id = :srid AND is_current = TRUE"
            ),
            {"cid": scope.centre_id, "srid": map_revision.script_revision_id},
        )
        conn.execute(
            text(
                "INSERT INTO answer_map_revisions "
                "(map_revision_id, centre_id, batch_id, script_revision_id, script_id, "
                "version, is_current, map_json, override_history_json) "
                "SELECT :mrid, :cid, batch_id, :srid, :sid, :ver, TRUE, "
                "CAST(:mjson AS jsonb), CAST(:hjson AS jsonb) "
                "FROM script_revisions WHERE script_revision_id = :srid"
            ),
            {
                "mrid": new_map_rev_id,
                "cid": scope.centre_id,
                "srid": map_revision.script_revision_id,
                "sid": map_revision.script_id,
                "ver": next_version,
                "mjson": json.dumps(updated_map.to_dict()),
                "hjson": json.dumps(list(new_history)),
            },
        )

        # Atomically invalidate source, destination, and dependent OR-group question evaluations
        for qid in affected_qids:
            conn.execute(
                text(
                    "UPDATE question_evaluations "
                    "SET state = 'invalidated', awarded_half_marks = 0, "
                    "invalidated_at = :now, updated_at = :now "
                    "WHERE centre_id = :cid AND script_revision_id = :srid AND question_id = :qid"
                ),
                {
                    "now": now,
                    "cid": scope.centre_id,
                    "srid": map_revision.script_revision_id,
                    "qid": qid,
                },
            )

        # Recompute remaining non-invalidated script total (accounting for OR groups)
        eval_rows = conn.execute(
            text(
                "SELECT question_id, choice_group_id, awarded_half_marks, state "
                "FROM question_evaluations "
                "WHERE centre_id = :cid AND script_revision_id = :srid"
            ),
            {"cid": scope.centre_id, "srid": map_revision.script_revision_id},
        ).mappings().all()

        recomputed_total = 0
        cg_max: dict[str, int] = {}
        for er in eval_rows:
            if str(er["state"]) == "invalidated":
                continue
            pts = int(er["awarded_half_marks"])
            cg = er["choice_group_id"]
            if cg:
                cg_max[str(cg)] = max(cg_max.get(str(cg), 0), pts)
            else:
                recomputed_total += pts
        recomputed_total += sum(cg_max.values())

        # Invalidate score approvals, feedback revisions, and feedback approvals
        res_sa = conn.execute(
            text(
                "UPDATE score_approvals SET valid = FALSE, invalidated_at = :now "
                "WHERE centre_id = :cid AND script_revision_id = :srid AND valid = TRUE"
            ),
            {"now": now, "cid": scope.centre_id, "srid": map_revision.script_revision_id},
        )
        conn.execute(
            text(
                "UPDATE feedback_revisions SET valid = FALSE, invalidated_at = :now "
                "WHERE centre_id = :cid AND script_revision_id = :srid AND valid = TRUE"
            ),
            {"now": now, "cid": scope.centre_id, "srid": map_revision.script_revision_id},
        )
        res_fa = conn.execute(
            text(
                "UPDATE feedback_approvals SET valid = FALSE, invalidated_at = :now "
                "WHERE centre_id = :cid AND script_revision_id = :srid AND valid = TRUE"
            ),
            {"now": now, "cid": scope.centre_id, "srid": map_revision.script_revision_id},
        )
        invalidated_approvals = int(res_sa.rowcount or 0) + int(res_fa.rowcount or 0)

        # Revert script revision back to needs_review so fresh approval is required before release
        conn.execute(
            text(
                "UPDATE script_revisions "
                "SET state = :nrev, invalidated_at = :now "
                "WHERE centre_id = :cid AND script_revision_id = :srid"
            ),
            {
                "nrev": ScriptRevisionState.NEEDS_REVIEW.value,
                "now": now,
                "cid": scope.centre_id,
                "srid": map_revision.script_revision_id,
            },
        )

        conn.execute(
            text(
                "INSERT INTO audit_entries "
                "(audit_id, centre_id, actor_id, entity_type, entity_id, action, details_json) "
                "VALUES (:aid, :cid, :actor, 'answer_map', :eid, 'apply_mapping_override', CAST(:djson AS jsonb))"
            ),
            {
                "aid": f"aud_{uuid.uuid4().hex}",
                "cid": scope.centre_id,
                "actor": tutor_id,
                "eid": new_map_rev_id,
                "djson": json.dumps(override_entry),
            },
        )

    return MapRevision(
        map_revision_id=new_map_rev_id,
        script_revision_id=map_revision.script_revision_id,
        script_id=map_revision.script_id,
        version=next_version,
        answer_map=updated_map,
        override_history=new_history,
        invalidated_question_ids=tuple(affected_qids),
        invalidated_choice_groups=tuple(affected_choice_groups),
        invalidated_approvals_count=invalidated_approvals,
        recomputed_total_half_marks=recomputed_total,
        requires_fresh_approval=True,
    )


def save_answer_map_revision(
    db: DatabaseService,
    scope: Scope,
    batch_id: str,
    script_revision_id: str,
    answer_map: AnswerMap,
    *,
    evidence_blob_key: str | None = None,
) -> MapRevision:
    """Persist an initial or updated AnswerMap revision in PostgreSQL."""
    with db.engine.begin() as conn:
        row = conn.execute(
            text(
                "SELECT COALESCE(MAX(version), 0) FROM answer_map_revisions "
                "WHERE centre_id = :cid AND script_revision_id = :srid"
            ),
            {"cid": scope.centre_id, "srid": script_revision_id},
        ).first()
        next_ver = int(row[0] if row else 0) + 1
        mrid = f"amap_{answer_map.script_id}_v{next_ver}_{uuid.uuid4().hex[:8]}"
        conn.execute(
            text(
                "UPDATE answer_map_revisions SET is_current = FALSE "
                "WHERE centre_id = :cid AND script_revision_id = :srid AND is_current = TRUE"
            ),
            {"cid": scope.centre_id, "srid": script_revision_id},
        )
        conn.execute(
            text(
                "INSERT INTO answer_map_revisions "
                "(map_revision_id, centre_id, batch_id, script_revision_id, script_id, "
                "version, is_current, map_json, evidence_blob_key) "
                "VALUES (:mrid, :cid, :bid, :srid, :sid, :ver, TRUE, CAST(:mjson AS jsonb), :ebkey)"
            ),
            {
                "mrid": mrid,
                "cid": scope.centre_id,
                "bid": batch_id,
                "srid": script_revision_id,
                "sid": answer_map.script_id,
                "ver": next_ver,
                "mjson": json.dumps(answer_map.to_dict()),
                "ebkey": evidence_blob_key,
            },
        )

    return MapRevision(
        map_revision_id=mrid,
        script_revision_id=script_revision_id,
        script_id=answer_map.script_id,
        version=next_ver,
        answer_map=answer_map,
    )


def render_mapping_overlays(
    script_pages: ScriptPages,
    answer_map: AnswerMap,
    out_dir: Path,
    *,
    scope: Scope,
    storage: PrivateBlobStorage,
) -> list[Path]:
    """Draw colored bounding boxes and question labels onto rendered page PNGs for inspection."""
    out_dir.mkdir(parents=True, exist_ok=True)
    regions_by_page: dict[int, list[tuple[str, Region]]] = {}
    for qid, mapped in answer_map.answers_by_question.items():
        for reg in mapped.regions:
            regions_by_page.setdefault(reg.page_number, []).append((qid, reg))

    written: list[Path] = []
    for pg in script_pages.pages:
        if not storage.exists(scope, pg.page_blob_key):
            continue
        with Image.open(BytesIO(storage.read_bytes(scope, pg.page_blob_key))) as img:
            canvas = img.convert("RGB")
            draw = ImageDraw.Draw(canvas)
            w, h = canvas.size
            for qid, reg in regions_by_page.get(pg.page_number, []):
                x0 = int(reg.bbox[0] * w)
                y0 = int(reg.bbox[1] * h)
                x1 = int(reg.bbox[2] * w)
                y1 = int(reg.bbox[3] * h)
                color = (0, 128, 255) if reg.kind == "drawing" else (220, 40, 40)
                draw.rectangle([x0, y0, x1, y1], outline=color, width=2)
                draw.text((x0 + 2, max(0, y0 - 12)), f"{qid} ({reg.kind})", fill=color)

            out_file = out_dir / f"{script_pages.script_input.script_id}_page_{pg.page_number:04d}.png"
            canvas.save(out_file, format="PNG")
            written.append(out_file)

    return written
