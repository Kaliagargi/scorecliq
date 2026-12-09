"""Stage 02 · exam intake: case manifest, PDF registration, rendering, parsing, and checks."""

from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pypdfium2 as pdfium
from sqlalchemy import text

from scoreclick.core.auth import Scope
from scoreclick.core.domain import DEFAULT_EXAM_MAX_HALF_MARKS, ExamRevisionState
from scoreclick.core.errors import InvalidInputError, PrerequisiteBlockedError
from scoreclick.db.engine import DatabaseService
from scoreclick.storage.blobs import PrivateBlobStorage

ALLOWED_DOCUMENT_KINDS = frozenset({"paper", "key", "textbook", "script"})
_PDF_MAGIC = b"%PDF-"


@dataclass(frozen=True, slots=True)
class CaseManifest:
    """Validated manifest loaded from case.json with resolved case-local paths."""

    case_dir: Path
    centre_id: str
    exam_id: str
    batch_id: str
    paper_pdf: Path
    key_pdf: Path
    textbook_pdf: Path
    edition: str
    timezone: str
    next_test_at: datetime
    scripts_manifest: Path

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_dir": str(self.case_dir),
            "centre_id": self.centre_id,
            "exam_id": self.exam_id,
            "batch_id": self.batch_id,
            "paper_pdf": str(self.paper_pdf),
            "key_pdf": str(self.key_pdf),
            "textbook_pdf": str(self.textbook_pdf),
            "edition": self.edition,
            "timezone": self.timezone,
            "next_test_at": self.next_test_at.isoformat(),
            "scripts_manifest": str(self.scripts_manifest),
        }


@dataclass(frozen=True, slots=True)
class DocumentRef:
    """Immutable registered PDF document reference."""

    document_id: str
    centre_id: str
    kind: str
    sha256: str
    byte_size: int
    page_count: int
    blob_key: str
    original_filename: str
    reused: bool
    source_path: Path | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "document_id": self.document_id,
            "centre_id": self.centre_id,
            "kind": self.kind,
            "sha256": self.sha256,
            "byte_size": self.byte_size,
            "page_count": self.page_count,
            "blob_key": self.blob_key,
            "original_filename": self.original_filename,
            "reused": self.reused,
        }


@dataclass(frozen=True, slots=True)
class RenderProfile:
    """Rendering DPI settings separating grading resolution from thumbnails."""

    name: str = "standard"
    grading_dpi: int = 200
    thumbnail_dpi: int = 72


@dataclass(frozen=True, slots=True)
class TextLine:
    """Single extracted text line with normalized top-left coordinates."""

    page_number: int
    text: str
    bbox: tuple[float, float, float, float]  # [left, top, right, bottom] in [0, 1]


@dataclass(frozen=True, slots=True)
class RenderedPage:
    """Metadata and stored keys for one rendered PDF page."""

    page_id: str
    document_id: str
    page_number: int
    page_sha256: str
    thumbnail_sha256: str
    page_blob_key: str
    thumbnail_blob_key: str
    width_px: int
    height_px: int
    rotation_deg: int
    transform: dict[str, Any]
    lines: tuple[TextLine, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "page_id": self.page_id,
            "document_id": self.document_id,
            "page_number": self.page_number,
            "page_sha256": self.page_sha256,
            "thumbnail_sha256": self.thumbnail_sha256,
            "page_blob_key": self.page_blob_key,
            "thumbnail_blob_key": self.thumbnail_blob_key,
            "width_px": self.width_px,
            "height_px": self.height_px,
            "rotation_deg": self.rotation_deg,
            "transform": self.transform,
        }


@dataclass(frozen=True, slots=True)
class PageManifest:
    """Ordered collection of rendered pages for a document."""

    document: DocumentRef
    render_profile: str
    pages: tuple[RenderedPage, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "document_id": self.document.document_id,
            "kind": self.document.kind,
            "render_profile": self.render_profile,
            "page_count": len(self.pages),
            "pages": [p.to_dict() for p in self.pages],
        }


@dataclass(frozen=True, slots=True)
class SourceRegion:
    """Normalized page region retaining original page number and transform."""

    page_number: int
    bbox: tuple[float, float, float, float]
    transform: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "page_number": self.page_number,
            "bbox": [round(x, 6) for x in self.bbox],
            "transform": self.transform,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> SourceRegion:
        bbox = raw.get("bbox", [0.0, 0.0, 1.0, 1.0])
        return cls(
            page_number=int(raw["page_number"]),
            bbox=(float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])),
            transform=dict(raw.get("transform", {})),
        )


@dataclass(frozen=True, slots=True)
class QuestionPart:
    """Subpart within a question."""

    part_id: str
    label: str
    prompt: str
    max_half_marks: int | None
    source_regions: tuple[SourceRegion, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "part_id": self.part_id,
            "label": self.label,
            "prompt": self.prompt,
            "max_half_marks": self.max_half_marks,
            "source_regions": [r.to_dict() for r in self.source_regions],
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> QuestionPart:
        return cls(
            part_id=str(raw["part_id"]),
            label=str(raw["label"]),
            prompt=str(raw.get("prompt", "")),
            max_half_marks=int(raw["max_half_marks"]) if raw.get("max_half_marks") is not None else None,
            source_regions=tuple(SourceRegion.from_dict(r) for r in raw.get("source_regions", [])),
        )


@dataclass(frozen=True, slots=True)
class QuestionItem:
    """Extracted question (or one option inside an OR choice group)."""

    question_id: str
    number_label: str
    prompt: str
    max_half_marks: int | None
    parts: tuple[QuestionPart, ...] = ()
    choice_group_id: str | None = None
    option_label: str | None = None
    source_regions: tuple[SourceRegion, ...] = ()
    ambiguous: bool = False
    ambiguity_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "question_id": self.question_id,
            "number_label": self.number_label,
            "prompt": self.prompt,
            "max_half_marks": self.max_half_marks,
            "parts": [p.to_dict() for p in self.parts],
            "choice_group_id": self.choice_group_id,
            "option_label": self.option_label,
            "source_regions": [r.to_dict() for r in self.source_regions],
            "ambiguous": self.ambiguous,
            "ambiguity_reason": self.ambiguity_reason,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> QuestionItem:
        return cls(
            question_id=str(raw["question_id"]),
            number_label=str(raw.get("number_label", raw["question_id"])),
            prompt=str(raw.get("prompt", "")),
            max_half_marks=int(raw["max_half_marks"]) if raw.get("max_half_marks") is not None else None,
            parts=tuple(QuestionPart.from_dict(p) for p in raw.get("parts", [])),
            choice_group_id=raw.get("choice_group_id"),
            option_label=raw.get("option_label"),
            source_regions=tuple(SourceRegion.from_dict(r) for r in raw.get("source_regions", [])),
            ambiguous=bool(raw.get("ambiguous", False)),
            ambiguity_reason=raw.get("ambiguity_reason"),
        )


@dataclass(frozen=True, slots=True)
class ExamDraft:
    """Extracted draft structure of the question paper."""

    exam_id: str
    paper_document_id: str
    advertised_total_half_marks: int | None
    questions: tuple[QuestionItem, ...]
    ambiguous_items: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "exam_id": self.exam_id,
            "paper_document_id": self.paper_document_id,
            "advertised_total_half_marks": self.advertised_total_half_marks,
            "questions": [q.to_dict() for q in self.questions],
            "ambiguous_items": list(self.ambiguous_items),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ExamDraft:
        adv = raw.get("advertised_total_half_marks")
        return cls(
            exam_id=str(raw["exam_id"]),
            paper_document_id=str(raw["paper_document_id"]),
            advertised_total_half_marks=int(adv) if adv is not None else None,
            questions=tuple(QuestionItem.from_dict(q) for q in raw.get("questions", [])),
            ambiguous_items=tuple(dict(a) for a in raw.get("ambiguous_items", [])),
        )


@dataclass(frozen=True, slots=True)
class KeyEntry:
    """Single answer-key entry with preserved evidence coordinates."""

    raw_label: str
    canonical_question_id: str | None
    canonical_part_id: str | None
    answer_text: str
    awarded_half_marks: int | None
    evidence: SourceRegion
    matched: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_label": self.raw_label,
            "canonical_question_id": self.canonical_question_id,
            "canonical_part_id": self.canonical_part_id,
            "answer_text": self.answer_text,
            "awarded_half_marks": self.awarded_half_marks,
            "evidence": self.evidence.to_dict(),
            "matched": self.matched,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> KeyEntry:
        awarded = raw.get("awarded_half_marks")
        return cls(
            raw_label=str(raw["raw_label"]),
            canonical_question_id=raw.get("canonical_question_id"),
            canonical_part_id=raw.get("canonical_part_id"),
            answer_text=str(raw.get("answer_text", "")),
            awarded_half_marks=int(awarded) if awarded is not None else None,
            evidence=SourceRegion.from_dict(raw["evidence"]),
            matched=bool(raw.get("matched", False)),
        )


@dataclass(frozen=True, slots=True)
class KeyMapping:
    """Alignment between extracted exam questions and answer-key entries."""

    exam_id: str
    key_document_id: str
    matched_entries: tuple[KeyEntry, ...]
    unmatched_entries: tuple[KeyEntry, ...]
    questions_missing_key: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "exam_id": self.exam_id,
            "key_document_id": self.key_document_id,
            "matched_entries": [e.to_dict() for e in self.matched_entries],
            "unmatched_entries": [e.to_dict() for e in self.unmatched_entries],
            "questions_missing_key": list(self.questions_missing_key),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> KeyMapping:
        return cls(
            exam_id=str(raw["exam_id"]),
            key_document_id=str(raw["key_document_id"]),
            matched_entries=tuple(KeyEntry.from_dict(e) for e in raw.get("matched_entries", [])),
            unmatched_entries=tuple(KeyEntry.from_dict(e) for e in raw.get("unmatched_entries", [])),
            questions_missing_key=tuple(str(q) for q in raw.get("questions_missing_key", [])),
        )


@dataclass(frozen=True, slots=True)
class StructureIssue:
    """Validation finding returned by check_exam_structure."""

    severity: str  # error | warning
    code: str
    message: str
    question_id: str | None = None
    choice_group_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
            "question_id": self.question_id,
            "choice_group_id": self.choice_group_id,
        }


@dataclass(frozen=True, slots=True)
class StructureCheckReport:
    """Computed scoring paths alongside structure issues."""

    issues: tuple[StructureIssue, ...]
    legal_path_count: int
    min_path_half_marks: int
    max_path_half_marks: int
    expected_total_half_marks: int

    @property
    def has_errors(self) -> bool:
        return any(item.severity == "error" for item in self.issues)


def _resolve_case_relative_path(case_dir: Path, raw_path: Any, field_name: str) -> Path:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise InvalidInputError(f"Missing or empty manifest path '{field_name}'")
    candidate = Path(raw_path.strip())
    if candidate.is_absolute():
        raise InvalidInputError(f"Manifest path '{field_name}' must be relative to the case directory")
    resolved_case = case_dir.resolve()
    resolved_target = (resolved_case / candidate).resolve()
    try:
        resolved_target.relative_to(resolved_case)
    except ValueError as exc:
        raise InvalidInputError(f"Manifest path '{field_name}' escapes case directory") from exc
    return resolved_target


def _require_non_empty_str(raw: dict[str, Any], field_name: str) -> str:
    val = raw.get(field_name)
    if not isinstance(val, str) or not val.strip():
        raise InvalidInputError(f"Missing or invalid required manifest field '{field_name}'")
    return val.strip()


# 1. read_case_manifest
def read_case_manifest(path: Path) -> CaseManifest:
    """Validate case.json schema, exam identifiers, deadline offset, and case-relative paths."""
    manifest_path = Path(path)
    if not manifest_path.is_file():
        raise InvalidInputError(f"Case manifest not found: {manifest_path}")

    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InvalidInputError(f"Invalid case manifest JSON: {type(exc).__name__}") from exc

    if not isinstance(raw, dict):
        raise InvalidInputError("Case manifest root must be a JSON object")

    case_dir = manifest_path.resolve().parent
    centre_id = _require_non_empty_str(raw, "centre_id")
    exam_id = _require_non_empty_str(raw, "exam_id")
    batch_id = _require_non_empty_str(raw, "batch_id")
    edition = _require_non_empty_str(raw, "edition")
    tz_name = _require_non_empty_str(raw, "timezone")

    try:
        ZoneInfo(tz_name)
    except ZoneInfoNotFoundError as exc:
        raise InvalidInputError(f"Unknown IANA timezone '{tz_name}' in case manifest") from exc

    next_test_raw = _require_non_empty_str(raw, "next_test_at")
    try:
        next_test_at = datetime.fromisoformat(next_test_raw)
    except ValueError as exc:
        raise InvalidInputError("next_test_at must be a valid ISO-8601 timestamp") from exc
    if next_test_at.tzinfo is None or next_test_at.utcoffset() is None:
        raise InvalidInputError("next_test_at must include an explicit timezone offset")

    scripts_raw = raw.get("scripts_manifest") or raw.get("script_manifest")
    if scripts_raw is None:
        raise InvalidInputError("Missing required manifest field 'scripts_manifest'")

    return CaseManifest(
        case_dir=case_dir,
        centre_id=centre_id,
        exam_id=exam_id,
        batch_id=batch_id,
        paper_pdf=_resolve_case_relative_path(case_dir, raw.get("paper_pdf"), "paper_pdf"),
        key_pdf=_resolve_case_relative_path(case_dir, raw.get("key_pdf"), "key_pdf"),
        textbook_pdf=_resolve_case_relative_path(case_dir, raw.get("textbook_pdf"), "textbook_pdf"),
        edition=edition,
        timezone=tz_name,
        next_test_at=next_test_at,
        scripts_manifest=_resolve_case_relative_path(case_dir, scripts_raw, "scripts_manifest"),
    )


# 2. register_document
def register_document(
    scope: Scope,
    path: Path,
    kind: str,
    *,
    storage: PrivateBlobStorage,
    db: DatabaseService | None = None,
    max_pdf_bytes: int = 52_428_800,
    max_pdf_pages: int = 100,
) -> DocumentRef:
    """Validate PDF header, parseability, size/page bounds; hash and reuse same-scope object."""
    normalized_kind = kind.strip().lower()
    if normalized_kind not in ALLOWED_DOCUMENT_KINDS:
        raise InvalidInputError(f"Unsupported document kind: {kind!r}")

    pdf_path = Path(path)
    if not pdf_path.is_file():
        raise PrerequisiteBlockedError(f"Required {normalized_kind} PDF not found: {pdf_path}")

    raw_bytes = pdf_path.read_bytes()
    byte_size = len(raw_bytes)
    if byte_size == 0:
        raise InvalidInputError(f"PDF file is empty: {pdf_path.name}")
    if byte_size > max_pdf_bytes:
        raise InvalidInputError(
            f"PDF '{pdf_path.name}' exceeds max size ({byte_size} > {max_pdf_bytes} bytes)"
        )
    if _PDF_MAGIC not in raw_bytes[:1024]:
        raise InvalidInputError(f"Invalid PDF signature in '{pdf_path.name}'")

    try:
        doc = pdfium.PdfDocument(raw_bytes)
        try:
            page_count = len(doc)
        finally:
            doc.close()
    except Exception as exc:
        raise InvalidInputError(f"Unparseable PDF '{pdf_path.name}': {type(exc).__name__}") from exc

    if page_count < 1 or page_count > max_pdf_pages:
        raise InvalidInputError(
            f"PDF '{pdf_path.name}' page count {page_count} outside allowed range [1, {max_pdf_pages}]"
        )

    sha256 = hashlib.sha256(raw_bytes).hexdigest()
    blob_key = f"documents/{normalized_kind}/{sha256}.pdf"
    document_id = f"doc_{normalized_kind}_{sha256[:16]}"
    reused = storage.exists(scope, blob_key)

    if db is not None:
        with db.engine.begin() as conn:
            existing = conn.execute(
                text(
                    "SELECT document_id, blob_key FROM documents "
                    "WHERE centre_id = :cid AND sha256 = :sha AND kind = :kind LIMIT 1"
                ),
                {"cid": scope.centre_id, "sha": sha256, "kind": normalized_kind},
            ).first()
            if existing:
                document_id = str(existing[0])
                blob_key = str(existing[1])
                reused = True

    if not storage.exists(scope, blob_key):
        storage.write_bytes(scope, blob_key, raw_bytes)

    if db is not None and not reused:
        with db.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO documents "
                    "(document_id, centre_id, kind, sha256, byte_size, page_count, blob_key, original_filename) "
                    "VALUES (:doc_id, :cid, :kind, :sha, :size, :pages, :blob_key, :fname) "
                    "ON CONFLICT (centre_id, sha256, kind) DO NOTHING"
                ),
                {
                    "doc_id": document_id,
                    "cid": scope.centre_id,
                    "kind": normalized_kind,
                    "sha": sha256,
                    "size": byte_size,
                    "pages": page_count,
                    "blob_key": blob_key,
                    "fname": pdf_path.name,
                },
            )

    return DocumentRef(
        document_id=document_id,
        centre_id=scope.centre_id,
        kind=normalized_kind,
        sha256=sha256,
        byte_size=byte_size,
        page_count=page_count,
        blob_key=blob_key,
        original_filename=pdf_path.name,
        reused=reused,
        source_path=pdf_path,
    )


def _extract_page_lines(
    page: pdfium.PdfPage,
    page_number: int,
    pdf_width_pt: float,
    pdf_height_pt: float,
) -> tuple[TextLine, ...]:
    textpage = page.get_textpage()
    try:
        rect_count = textpage.count_rects()
        extracted: list[TextLine] = []
        for idx in range(rect_count):
            left, bottom, right, top = textpage.get_rect(idx)
            raw_text = textpage.get_text_bounded(left, bottom, right, top)
            cleaned = re.sub(r"\s+", " ", raw_text).strip()
            if not cleaned:
                continue
            l_norm = max(0.0, min(1.0, left / pdf_width_pt)) if pdf_width_pt > 0 else 0.0
            r_norm = max(0.0, min(1.0, right / pdf_width_pt)) if pdf_width_pt > 0 else 1.0
            t_norm = max(0.0, min(1.0, (pdf_height_pt - top) / pdf_height_pt)) if pdf_height_pt > 0 else 0.0
            b_norm = max(0.0, min(1.0, (pdf_height_pt - bottom) / pdf_height_pt)) if pdf_height_pt > 0 else 1.0
            if b_norm < t_norm:
                t_norm, b_norm = b_norm, t_norm
            if r_norm < l_norm:
                l_norm, r_norm = r_norm, l_norm
            extracted.append(
                TextLine(
                    page_number=page_number,
                    text=cleaned,
                    bbox=(l_norm, t_norm, r_norm, b_norm),
                )
            )
    finally:
        textpage.close()

    # If a single rect captured multi-line text, split on newlines from full range if needed
    extracted.sort(key=lambda item: (round(item.bbox[1], 4), round(item.bbox[0], 4)))
    if len(extracted) <= 1:
        textpage = page.get_textpage()
        try:
            full_text = textpage.get_text_range()
        finally:
            textpage.close()
        raw_lines = [re.sub(r"\s+", " ", ln).strip() for ln in full_text.splitlines()]
        non_empty = [ln for ln in raw_lines if ln]
        if len(non_empty) > len(extracted):
            step = 1.0 / max(1, len(non_empty))
            extracted = [
                TextLine(
                    page_number=page_number,
                    text=ln,
                    bbox=(0.05, i * step, 0.95, min(1.0, (i + 1) * step)),
                )
                for i, ln in enumerate(non_empty)
            ]
    return tuple(extracted)


def _pil_to_png_bytes(image: Any) -> bytes:
    buf = BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


# 3. render_pages
def render_pages(
    document: DocumentRef,
    render_profile: RenderProfile | None = None,
    *,
    scope: Scope,
    storage: PrivateBlobStorage,
    db: DatabaseService | None = None,
) -> PageManifest:
    """Render PDF pages in order, keeping thumbnails separate from grading-resolution pages."""
    if scope.centre_id != document.centre_id:
        raise InvalidInputError("Scope centre_id does not match document centre_id")

    profile = render_profile or RenderProfile()
    pdf_bytes = storage.read_bytes(scope, document.blob_key)
    pdf = pdfium.PdfDocument(pdf_bytes)
    rendered_pages: list[RenderedPage] = []

    try:
        for index in range(len(pdf)):
            page_number = index + 1
            page = pdf[index]
            try:
                rotation_deg = int(page.get_rotation())
                pdf_w, pdf_h = page.get_size()

                grading_scale = profile.grading_dpi / 72.0
                thumb_scale = profile.thumbnail_dpi / 72.0

                grading_img = page.render(scale=grading_scale).to_pil()
                thumb_img = page.render(scale=thumb_scale).to_pil()

                grading_bytes = _pil_to_png_bytes(grading_img)
                thumb_bytes = _pil_to_png_bytes(thumb_img)
                width_px, height_px = grading_img.size

                page_sha256 = hashlib.sha256(grading_bytes).hexdigest()
                thumb_sha256 = hashlib.sha256(thumb_bytes).hexdigest()

                page_blob_key = (
                    f"pages/{document.document_id}/{profile.name}/grading/page_{page_number:04d}.png"
                )
                thumb_blob_key = (
                    f"pages/{document.document_id}/{profile.name}/thumbs/page_{page_number:04d}.png"
                )

                storage.write_bytes(scope, page_blob_key, grading_bytes)
                storage.write_bytes(scope, thumb_blob_key, thumb_bytes)

                transform = {
                    "origin": "top_left",
                    "rotation_deg": rotation_deg,
                    "grading_dpi": profile.grading_dpi,
                    "thumbnail_dpi": profile.thumbnail_dpi,
                    "pdf_width_pt": round(float(pdf_w), 4),
                    "pdf_height_pt": round(float(pdf_h), 4),
                    "width_px": width_px,
                    "height_px": height_px,
                }
                lines = _extract_page_lines(page, page_number, float(pdf_w), float(pdf_h))
                page_id = f"pg_{document.document_id}_{profile.name}_{page_number:04d}"

                if db is not None:
                    with db.engine.begin() as conn:
                        conn.execute(
                            text(
                                "INSERT INTO rendered_pages "
                                "(page_id, document_id, centre_id, page_number, render_profile, "
                                "page_sha256, thumbnail_sha256, page_blob_key, thumbnail_blob_key, "
                                "width_px, height_px, rotation_deg, transform_json) "
                                "VALUES (:pid, :did, :cid, :pnum, :prof, :psha, :tsha, "
                                ":pblob, :tblob, :w, :h, :rot, CAST(:tjson AS jsonb)) "
                                "ON CONFLICT (document_id, render_profile, page_number) "
                                "DO UPDATE SET page_sha256 = EXCLUDED.page_sha256, "
                                "thumbnail_sha256 = EXCLUDED.thumbnail_sha256, "
                                "width_px = EXCLUDED.width_px, height_px = EXCLUDED.height_px, "
                                "rotation_deg = EXCLUDED.rotation_deg, transform_json = EXCLUDED.transform_json"
                            ),
                            {
                                "pid": page_id,
                                "did": document.document_id,
                                "cid": scope.centre_id,
                                "pnum": page_number,
                                "prof": profile.name,
                                "psha": page_sha256,
                                "tsha": thumb_sha256,
                                "pblob": page_blob_key,
                                "tblob": thumb_blob_key,
                                "w": width_px,
                                "h": height_px,
                                "rot": rotation_deg,
                                "tjson": json.dumps(transform),
                            },
                        )

                rendered_pages.append(
                    RenderedPage(
                        page_id=page_id,
                        document_id=document.document_id,
                        page_number=page_number,
                        page_sha256=page_sha256,
                        thumbnail_sha256=thumb_sha256,
                        page_blob_key=page_blob_key,
                        thumbnail_blob_key=thumb_blob_key,
                        width_px=width_px,
                        height_px=height_px,
                        rotation_deg=rotation_deg,
                        transform=transform,
                        lines=lines,
                    )
                )
            finally:
                page.close()
    finally:
        pdf.close()

    return PageManifest(
        document=document,
        render_profile=profile.name,
        pages=tuple(rendered_pages),
    )


def marks_to_half_marks(raw_value: str) -> int | None:
    """Convert a mark number/fraction string (e.g. '2', '1.5', '1/2') to integer half-marks."""
    cleaned = raw_value.strip()
    if cleaned in {"1/2", "½"}:
        return 1
    try:
        val = float(cleaned)
    except ValueError:
        return None
    if val < 0:
        return None
    doubled = val * 2.0
    if not math.isclose(doubled, round(doubled), abs_tol=1e-6):
        return None
    return int(round(doubled))


_TOTAL_MARKS_RE = re.compile(
    r"(?:max(?:imum)?\.?\s*marks|total\s*marks|m\.?\s*m\.?)\s*[:=\-]?\s*(\d+(?:\.\d+)?)",
    re.IGNORECASE,
)
_MARKS_TAG_RE = re.compile(
    r"(?:\[|\()\s*(?:(\d+(?:\s*\+\s*\d+)+)\s*=\s*)?(\d+(?:\.\d+)?|1/2|½)\s*(?:marks?|m)?\s*(?:\]|\))\s*$",
    re.IGNORECASE,
)
_QUESTION_START_RE = re.compile(
    r"^(?:Q\.?\s*|Question\s+)?(\d+)([A-Za-z])?\s*(?:[\.\):\-])\s*(.*)$",
    re.IGNORECASE,
)
_PART_START_RE = re.compile(
    r"^(?:\(([a-z]{1,3}|i{1,4}|iv|v|vi{0,3})\)|([a-z])\))\s+(.*)$",
    re.IGNORECASE,
)
_OR_LINE_RE = re.compile(r"^(?:OR|\[OR\]|\(OR\))$", re.IGNORECASE)


def _strip_mark_tag(text_line: str) -> tuple[str, int | None]:
    match = _MARKS_TAG_RE.search(text_line)
    if not match:
        return text_line.strip(), None
    half = marks_to_half_marks(match.group(2))
    prompt = text_line[: match.start()].strip()
    return prompt, half


def _union_regions(lines: list[TextLine], page_transforms: dict[int, dict[str, Any]]) -> tuple[SourceRegion, ...]:
    if not lines:
        return ()
    by_page: dict[int, list[TextLine]] = {}
    for ln in lines:
        by_page.setdefault(ln.page_number, []).append(ln)
    regions: list[SourceRegion] = []
    for page_num in sorted(by_page):
        grp = by_page[page_num]
        left = min(l.bbox[0] for l in grp)
        top = min(l.bbox[1] for l in grp)
        right = max(l.bbox[2] for l in grp)
        bottom = max(l.bbox[3] for l in grp)
        regions.append(
            SourceRegion(
                page_number=page_num,
                bbox=(left, top, right, bottom),
                transform=page_transforms.get(page_num, {}),
            )
        )
    return tuple(regions)


# 4. read_exam_structure
def read_exam_structure(paper_pages: PageManifest, *, exam_id: str = "exam") -> ExamDraft:
    """Extract question IDs, prompts, parts, source regions, OR choice groups, and maxima."""
    page_transforms = {p.page_number: p.transform for p in paper_pages.pages}
    all_lines = [ln for page in paper_pages.pages for ln in page.lines]

    advertised_total_half_marks: int | None = None
    for ln in all_lines:
        m_total = _TOTAL_MARKS_RE.search(ln.text)
        if m_total:
            advertised_total_half_marks = marks_to_half_marks(m_total.group(1))
            if advertised_total_half_marks is not None:
                break

    raw_items: list[dict[str, Any]] = []
    ambiguous_items: list[dict[str, Any]] = []
    pending_or = False
    current_q: dict[str, Any] | None = None
    current_part: dict[str, Any] | None = None

    def _flush_part() -> None:
        nonlocal current_part
        if current_q is not None and current_part is not None:
            current_q["parts"].append(current_part)
        current_part = None

    def _flush_question() -> None:
        nonlocal current_q
        _flush_part()
        if current_q is not None:
            raw_items.append(current_q)
        current_q = None

    for ln in all_lines:
        if _OR_LINE_RE.match(ln.text.strip()):
            pending_or = True
            _flush_question()
            continue

        q_match = _QUESTION_START_RE.match(ln.text.strip())
        if q_match:
            q_num = q_match.group(1)
            q_suffix = (q_match.group(2) or "").upper()
            rest = q_match.group(3).strip()
            prompt_clean, q_half = _strip_mark_tag(rest)

            prev_num = raw_items[-1]["num"] if raw_items else None
            if pending_or and raw_items:
                prev = raw_items[-1]
                group_id = prev.get("choice_group_id") or f"CG_Q{prev['num']}"
                prev["choice_group_id"] = group_id
                if not prev.get("option_label"):
                    prev["option_label"] = "A"
                    prev["question_id"] = f"Q{prev['num']}.A"
                opt_label = q_suffix or "B"
                qid = f"Q{q_num}.{opt_label}"
                pending_or = False
            elif q_suffix:
                group_id = f"CG_Q{q_num}"
                opt_label = q_suffix
                qid = f"Q{q_num}.{opt_label}"
            else:
                group_id = None
                opt_label = None
                qid = f"Q{q_num}"

            _flush_question()
            current_q = {
                "question_id": qid,
                "num": q_num,
                "number_label": f"Q{q_num}{q_suffix}",
                "prompt_lines": [prompt_clean] if prompt_clean else [],
                "max_half_marks": q_half,
                "parts": [],
                "choice_group_id": group_id,
                "option_label": opt_label,
                "lines": [ln],
            }
            if prev_num is not None and int(q_num) < int(prev_num):
                ambiguous_items.append(
                    {
                        "question_id": qid,
                        "page_number": ln.page_number,
                        "reason": f"Non-monotonic question numbering ({prev_num} -> {q_num})",
                    }
                )
            continue

        if current_q is not None:
            p_match = _PART_START_RE.match(ln.text.strip())
            if p_match:
                _flush_part()
                part_lbl = (p_match.group(1) or p_match.group(2) or "").lower()
                part_rest = p_match.group(3).strip()
                p_prompt, p_half = _strip_mark_tag(part_rest)
                current_part = {
                    "part_id": f"{current_q['question_id']}.{part_lbl}",
                    "label": part_lbl,
                    "prompt_lines": [p_prompt] if p_prompt else [],
                    "max_half_marks": p_half,
                    "lines": [ln],
                }
                current_q["lines"].append(ln)
                continue

            cleaned_cont, tail_half = _strip_mark_tag(ln.text.strip())
            if current_part is not None:
                if cleaned_cont:
                    current_part["prompt_lines"].append(cleaned_cont)
                if tail_half is not None and current_part["max_half_marks"] is None:
                    current_part["max_half_marks"] = tail_half
                current_part["lines"].append(ln)
                current_q["lines"].append(ln)
            else:
                if cleaned_cont:
                    current_q["prompt_lines"].append(cleaned_cont)
                if tail_half is not None and current_q["max_half_marks"] is None:
                    current_q["max_half_marks"] = tail_half
                current_q["lines"].append(ln)

    _flush_question()

    questions: list[QuestionItem] = []
    for item in raw_items:
        parts = tuple(
            QuestionPart(
                part_id=p["part_id"],
                label=p["label"],
                prompt=" ".join(p["prompt_lines"]).strip(),
                max_half_marks=p["max_half_marks"],
                source_regions=_union_regions(p["lines"], page_transforms),
            )
            for p in item["parts"]
        )
        max_hm = item["max_half_marks"]
        if max_hm is None and parts and all(p.max_half_marks is not None for p in parts):
            max_hm = sum(int(p.max_half_marks or 0) for p in parts)

        ambiguous = False
        amb_reason = None
        if max_hm is None:
            ambiguous = True
            amb_reason = "Missing or unparseable mark allocation"
            ambiguous_items.append(
                {
                    "question_id": item["question_id"],
                    "page_number": item["lines"][0].page_number if item["lines"] else None,
                    "reason": amb_reason,
                }
            )

        questions.append(
            QuestionItem(
                question_id=item["question_id"],
                number_label=item["number_label"],
                prompt=" ".join(item["prompt_lines"]).strip(),
                max_half_marks=max_hm,
                parts=parts,
                choice_group_id=item["choice_group_id"],
                option_label=item["option_label"],
                source_regions=_union_regions(item["lines"], page_transforms),
                ambiguous=ambiguous,
                ambiguity_reason=amb_reason,
            )
        )

    return ExamDraft(
        exam_id=exam_id,
        paper_document_id=paper_pages.document.document_id,
        advertised_total_half_marks=advertised_total_half_marks,
        questions=tuple(questions),
        ambiguous_items=tuple(ambiguous_items),
    )


_KEY_LINE_RE = re.compile(
    r"^(?:Q\.?\s*)?(\d+)([A-Za-z])?(?:\(([a-z]{1,3}|i{1,4})\)|\.([a-z]{1,3}|i{1,4}))?\s*[:\.\)\-]\s*(.*)$",
    re.IGNORECASE,
)


# 5. map_key_to_questions
def map_key_to_questions(exam_draft: ExamDraft, key_pages: PageManifest) -> KeyMapping:
    """Align marking scheme entries to canonical question/part IDs, preserving key evidence."""
    page_transforms = {p.page_number: p.transform for p in key_pages.pages}
    valid_qids = {q.question_id for q in exam_draft.questions}
    valid_pids = {p.part_id: q.question_id for q in exam_draft.questions for p in q.parts}
    num_to_qids: dict[str, list[str]] = {}
    for q in exam_draft.questions:
        base_num = re.sub(r"^Q(\d+).*$", r"\1", q.question_id)
        num_to_qids.setdefault(base_num, []).append(q.question_id)

    entries_raw: list[dict[str, Any]] = []
    current_entry: dict[str, Any] | None = None

    for page in key_pages.pages:
        for ln in page.lines:
            m = _KEY_LINE_RE.match(ln.text.strip())
            if m:
                if current_entry is not None:
                    entries_raw.append(current_entry)
                q_num = m.group(1)
                opt = (m.group(2) or "").upper()
                part = (m.group(3) or m.group(4) or "").lower()
                rest = m.group(5).strip()
                ans_clean, hm = _strip_mark_tag(rest)
                raw_label = f"Q{q_num}{opt}" + (f".{part}" if part else "")
                current_entry = {
                    "q_num": q_num,
                    "opt": opt,
                    "part": part,
                    "raw_label": raw_label,
                    "text_lines": [ans_clean] if ans_clean else [],
                    "half_marks": hm,
                    "lines": [ln],
                }
            elif current_entry is not None:
                ans_clean, hm = _strip_mark_tag(ln.text.strip())
                if ans_clean:
                    current_entry["text_lines"].append(ans_clean)
                if hm is not None and current_entry["half_marks"] is None:
                    current_entry["half_marks"] = hm
                current_entry["lines"].append(ln)

    if current_entry is not None:
        entries_raw.append(current_entry)

    matched: list[KeyEntry] = []
    unmatched: list[KeyEntry] = []
    covered_qids: set[str] = set()

    for raw in entries_raw:
        q_num = raw["q_num"]
        opt = raw["opt"]
        part = raw["part"]
        cand_qid = f"Q{q_num}.{opt}" if opt else f"Q{q_num}"
        if cand_qid not in valid_qids and not opt:
            matches_for_num = num_to_qids.get(q_num, [])
            if len(matches_for_num) == 1:
                cand_qid = matches_for_num[0]

        canonical_qid: str | None = cand_qid if cand_qid in valid_qids else None
        canonical_pid: str | None = None
        if canonical_qid and part:
            cand_pid = f"{canonical_qid}.{part}"
            if cand_pid in valid_pids:
                canonical_pid = cand_pid
            else:
                canonical_qid = None

        regions = _union_regions(raw["lines"], page_transforms)
        evidence = regions[0] if regions else SourceRegion(1, (0.0, 0.0, 1.0, 1.0), {})
        is_matched = canonical_qid is not None
        entry = KeyEntry(
            raw_label=raw["raw_label"],
            canonical_question_id=canonical_qid,
            canonical_part_id=canonical_pid,
            answer_text=" ".join(raw["text_lines"]).strip(),
            awarded_half_marks=raw["half_marks"],
            evidence=evidence,
            matched=is_matched,
        )
        if is_matched and canonical_qid is not None:
            matched.append(entry)
            covered_qids.add(canonical_qid)
        else:
            unmatched.append(entry)

    missing_qids = tuple(q.question_id for q in exam_draft.questions if q.question_id not in covered_qids)
    return KeyMapping(
        exam_id=exam_draft.exam_id,
        key_document_id=key_pages.document.document_id,
        matched_entries=tuple(matched),
        unmatched_entries=tuple(unmatched),
        questions_missing_key=missing_qids,
    )


# 6. check_exam_structure
def check_exam_structure(
    exam_draft: ExamDraft,
    *,
    expected_total_half_marks: int = DEFAULT_EXAM_MAX_HALF_MARKS,
) -> StructureCheckReport:
    """Reject duplicate IDs, broken OR choices, unequal OR maxima, and verify 160-unit paths."""
    issues: list[StructureIssue] = []

    if not exam_draft.questions:
        issues.append(
            StructureIssue(
                severity="error",
                code="no_questions_extracted",
                message="No questions could be extracted from paper pages",
            )
        )
        return StructureCheckReport(
            issues=tuple(issues),
            legal_path_count=0,
            min_path_half_marks=0,
            max_path_half_marks=0,
            expected_total_half_marks=expected_total_half_marks,
        )

    seen_qids: set[str] = set()
    choice_groups: dict[str, list[QuestionItem]] = {}
    mandatory_questions: list[QuestionItem] = []

    for q in exam_draft.questions:
        if q.question_id in seen_qids:
            issues.append(
                StructureIssue(
                    severity="error",
                    code="duplicate_question_id",
                    message=f"Duplicate question ID '{q.question_id}'",
                    question_id=q.question_id,
                )
            )
        seen_qids.add(q.question_id)

        seen_pids: set[str] = set()
        for part in q.parts:
            if part.part_id in seen_pids:
                issues.append(
                    StructureIssue(
                        severity="error",
                        code="duplicate_part_id",
                        message=f"Duplicate part ID '{part.part_id}'",
                        question_id=q.question_id,
                    )
                )
            seen_pids.add(part.part_id)

        if q.parts and q.max_half_marks is not None:
            if any(p.max_half_marks is None for p in q.parts):
                issues.append(
                    StructureIssue(
                        severity="error",
                        code="missing_part_marks",
                        message=f"Question '{q.question_id}' has subparts without mark values",
                        question_id=q.question_id,
                    )
                )
            else:
                part_sum = sum(int(p.max_half_marks or 0) for p in q.parts)
                if part_sum != q.max_half_marks:
                    issues.append(
                        StructureIssue(
                            severity="error",
                            code="subpart_total_mismatch",
                            message=(
                                f"Question '{q.question_id}' subparts sum to {part_sum} half-marks, "
                                f"expected {q.max_half_marks}"
                            ),
                            question_id=q.question_id,
                        )
                    )

        if q.max_half_marks is None or q.ambiguous:
            issues.append(
                StructureIssue(
                    severity="error",
                    code="ambiguous_question",
                    message=q.ambiguity_reason or f"Ambiguous structure on '{q.question_id}'",
                    question_id=q.question_id,
                )
            )

        if q.choice_group_id:
            choice_groups.setdefault(q.choice_group_id, []).append(q)
        else:
            mandatory_questions.append(q)

    for amb in exam_draft.ambiguous_items:
        qid = amb.get("question_id")
        if not any(i.question_id == qid and i.code == "ambiguous_question" for i in issues):
            issues.append(
                StructureIssue(
                    severity="warning",
                    code="ambiguous_numbering",
                    message=str(amb.get("reason") or "Ambiguous numbering"),
                    question_id=str(qid) if qid else None,
                )
            )

    mandatory_sum = sum(int(q.max_half_marks or 0) for q in mandatory_questions)
    min_choice_sum = 0
    max_choice_sum = 0
    legal_path_count = 1

    for group_id, options in sorted(choice_groups.items()):
        if len(options) < 2:
            issues.append(
                StructureIssue(
                    severity="error",
                    code="broken_choice_group",
                    message=f"Choice group '{group_id}' has only {len(options)} option(s)",
                    choice_group_id=group_id,
                )
            )
        marks_set = {opt.max_half_marks for opt in options}
        if len(marks_set) > 1 or None in marks_set:
            issues.append(
                StructureIssue(
                    severity="error",
                    code="unequal_or_maxima",
                    message=f"Choice group '{group_id}' options have unequal or missing maxima: {sorted(str(m) for m in marks_set)}",
                    choice_group_id=group_id,
                )
            )
        numeric_marks = [int(opt.max_half_marks or 0) for opt in options]
        min_choice_sum += min(numeric_marks)
        max_choice_sum += max(numeric_marks)
        legal_path_count *= max(1, len(options))

    min_path = mandatory_sum + min_choice_sum
    max_path = mandatory_sum + max_choice_sum

    if min_path != expected_total_half_marks or max_path != expected_total_half_marks:
        issues.append(
            StructureIssue(
                severity="error",
                code="total_half_marks_mismatch",
                message=(
                    f"Legal attempt paths span [{min_path}, {max_path}] half-marks; "
                    f"expected {expected_total_half_marks}"
                ),
            )
        )

    if (
        exam_draft.advertised_total_half_marks is not None
        and (
            min_path != exam_draft.advertised_total_half_marks
            or max_path != exam_draft.advertised_total_half_marks
        )
    ):
        issues.append(
            StructureIssue(
                severity="error",
                code="advertised_total_mismatch",
                message=(
                    f"Listed question marks [{min_path}, {max_path}] do not match "
                    f"printed total {exam_draft.advertised_total_half_marks} half-marks"
                ),
            )
        )

    return StructureCheckReport(
        issues=tuple(issues),
        legal_path_count=legal_path_count,
        min_path_half_marks=min_path,
        max_path_half_marks=max_path,
        expected_total_half_marks=expected_total_half_marks,
    )


def save_exam_draft_revision(
    db: DatabaseService,
    scope: Scope,
    exam_draft: ExamDraft,
    key_mapping: KeyMapping,
    check_report: StructureCheckReport,
) -> str:
    """Persist an immutable draft exam revision in PostgreSQL."""
    with db.engine.begin() as conn:
        row = conn.execute(
            text(
                "SELECT COALESCE(MAX(revision_number), 0) FROM exam_revisions "
                "WHERE centre_id = :cid AND exam_id = :eid"
            ),
            {"cid": scope.centre_id, "eid": exam_draft.exam_id},
        ).first()
        next_rev = int(row[0] if row else 0) + 1
        rev_id = f"exrev_{exam_draft.exam_id}_r{next_rev}_{uuid.uuid4().hex[:8]}"
        conn.execute(
            text(
                "INSERT INTO exam_revisions "
                "(exam_revision_id, centre_id, exam_id, revision_number, state, "
                "paper_document_id, key_document_id, advertised_total_half_marks, "
                "computed_total_half_marks, structure_json, key_mapping_json, issues_json) "
                "VALUES (:rid, :cid, :eid, :rev, :state, :pdoc, :kdoc, :adv, :comp, "
                "CAST(:sjson AS jsonb), CAST(:kjson AS jsonb), CAST(:ijson AS jsonb))"
            ),
            {
                "rid": rev_id,
                "cid": scope.centre_id,
                "eid": exam_draft.exam_id,
                "rev": next_rev,
                "state": ExamRevisionState.DRAFT.value,
                "pdoc": exam_draft.paper_document_id,
                "kdoc": key_mapping.key_document_id,
                "adv": exam_draft.advertised_total_half_marks,
                "comp": check_report.max_path_half_marks,
                "sjson": json.dumps(exam_draft.to_dict()),
                "kjson": json.dumps(key_mapping.to_dict()),
                "ijson": json.dumps([i.to_dict() for i in check_report.issues]),
            },
        )
    return rev_id
