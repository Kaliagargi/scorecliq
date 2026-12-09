"""Stage 05 · script intake: manifest/roster checks, deduplication, identity conflicts, quality, and commit."""

from __future__ import annotations

import csv
import json
import math
import uuid
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any, Iterable, Mapping

from PIL import Image, ImageDraw
from sqlalchemy import text

from scoreclick.core.auth import Scope
from scoreclick.core.domain import BatchState, ScriptRevisionState
from scoreclick.core.errors import InvalidInputError, PrerequisiteBlockedError
from scoreclick.db.engine import DatabaseService
from scoreclick.pipeline.exam_intake import (
    DocumentRef,
    PageManifest,
    RenderProfile,
    RenderedPage,
    register_document,
    render_pages,
)
from scoreclick.storage.blobs import PrivateBlobStorage


@dataclass(frozen=True, slots=True)
class ScriptInput:
    """Validated row from scripts.csv bound to a centre-scoped student_ref."""

    script_id: str
    student_ref: str
    relative_pdf_path: str
    pdf_path: Path
    expected_pages: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "script_id": self.script_id,
            "student_ref": self.student_ref,
            "relative_pdf_path": self.relative_pdf_path,
            "expected_pages": self.expected_pages,
        }


@dataclass(frozen=True, slots=True)
class ObservedCover:
    """Optional cover evidence observed on a scanned script."""

    cover_readable: bool = True
    student_ref: str | None = None
    declared_pages: int | None = None
    missing_page_suspected: bool = False


@dataclass(frozen=True, slots=True)
class PageQuality:
    """Non-destructive quality flags for a single rendered script page."""

    page_number: int
    page_sha256: str
    unreadable: bool
    clipped: bool
    rotated: bool
    blank_looking: bool
    duplicate_candidate: bool
    flags: tuple[str, ...]
    metrics: dict[str, float | int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "page_number": self.page_number,
            "page_sha256": self.page_sha256,
            "unreadable": self.unreadable,
            "clipped": self.clipped,
            "rotated": self.rotated,
            "blank_looking": self.blank_looking,
            "duplicate_candidate": self.duplicate_candidate,
            "flags": list(self.flags),
            "metrics": dict(self.metrics),
        }


@dataclass(frozen=True, slots=True)
class ScriptPages:
    """Imported script document, rendered pages, and deduplication/conflict metadata."""

    script_input: ScriptInput
    document: DocumentRef
    pages: tuple[RenderedPage, ...]
    deduplicated_for_student: bool = False
    identity_conflict: bool = False
    conflicting_students: tuple[str, ...] = ()
    content_conflict_for_student: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "script_id": self.script_input.script_id,
            "student_ref": self.script_input.student_ref,
            "document_id": self.document.document_id,
            "content_sha256": self.document.sha256,
            "page_count": len(self.pages),
            "deduplicated_for_student": self.deduplicated_for_student,
            "identity_conflict": self.identity_conflict,
            "conflicting_students": list(self.conflicting_students),
            "content_conflict_for_student": self.content_conflict_for_student,
        }


@dataclass(frozen=True, slots=True)
class BindingDecision:
    """Binding validation decision determining whether script release is blocked."""

    script_id: str
    student_ref: str
    status: str  # valid | blocked | held_identity_conflict
    blocks_release: bool
    observed_pages: int
    expected_pages: int | None
    reasons: tuple[str, ...] = ()
    tutor_evidence_applied: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "script_id": self.script_id,
            "student_ref": self.student_ref,
            "status": self.status,
            "blocks_release": self.blocks_release,
            "observed_pages": self.observed_pages,
            "expected_pages": self.expected_pages if self.expected_pages is not None else "unknown",
            "reasons": list(self.reasons),
            "tutor_evidence_applied": self.tutor_evidence_applied,
        }


@dataclass(frozen=True, slots=True)
class BatchContext:
    """In-memory batch tracking across calls for hash deduplication and conflict detection."""

    batch_id: str
    hash_to_students: dict[str, set[str]] = field(default_factory=dict)
    student_to_hashes: dict[str, set[str]] = field(default_factory=dict)
    replaced_students: frozenset[str] = field(default_factory=frozenset)


@dataclass(frozen=True, slots=True)
class IntakeRevision:
    """Committed Stage 05 intake state for a batch."""

    batch_id: str
    centre_id: str
    batch_state: str
    committed_revisions: tuple[dict[str, Any], ...]
    deduplicated_count: int
    held_conflict_count: int
    blocked_count: int
    invalidated_prior_revisions: tuple[str, ...]
    issues: tuple[dict[str, Any], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "centre_id": self.centre_id,
            "batch_state": self.batch_state,
            "committed_revisions": list(self.committed_revisions),
            "deduplicated_count": self.deduplicated_count,
            "held_conflict_count": self.held_conflict_count,
            "blocked_count": self.blocked_count,
            "invalidated_prior_revisions": list(self.invalidated_prior_revisions),
            "issues": list(self.issues),
        }


def load_roster_from_case(
    case_dir: Path,
    *,
    scope: Scope,
    db: DatabaseService | None = None,
) -> set[str]:
    """Load active centre-scoped student_refs from DB or roster.json / roster.csv if present."""
    if db is not None and db.check_schema().status == "ok":
        with db.engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT student_ref FROM roster_members "
                    "WHERE centre_id = :cid AND active = TRUE"
                ),
                {"cid": scope.centre_id},
            ).all()
        if rows:
            return {str(r[0]) for r in rows}

    roster_json = case_dir / "roster.json"
    if roster_json.is_file():
        data = json.loads(roster_json.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return {str(x).strip() for x in data if str(x).strip()}
        if isinstance(data, dict) and isinstance(data.get("students"), list):
            return {str(x).strip() for x in data["students"] if str(x).strip()}

    roster_csv = case_dir / "roster.csv"
    if roster_csv.is_file():
        students: set[str] = set()
        with roster_csv.open("r", encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                val = (row.get("student_ref") or "").strip()
                if val:
                    students.add(val)
        return students

    raise PrerequisiteBlockedError(
        "Centre-scoped student roster is required (DB roster_members, roster.json, or roster.csv)"
    )


# 1. parse_script_manifest
def parse_script_manifest(
    scope: Scope,
    csv_path: Path,
    roster: Iterable[str],
    *,
    case_dir: Path | None = None,
) -> list[ScriptInput]:
    """Validate unique script and student IDs, safe case-relative paths, and roster membership."""
    if not scope.centre_id.strip():
        raise InvalidInputError("Centre scope is required to parse script manifest")

    manifest_file = Path(csv_path)
    if not manifest_file.is_file():
        raise PrerequisiteBlockedError(f"Script manifest not found: {manifest_file}")

    base_dir = (case_dir or manifest_file.parent).resolve()
    allowed_roster = {str(s).strip() for s in roster if str(s).strip()}
    if not allowed_roster:
        raise PrerequisiteBlockedError("Roster contains no active students for this centre")

    seen_scripts: set[str] = set()
    seen_students: set[str] = set()
    inputs: list[ScriptInput] = []

    with manifest_file.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise InvalidInputError("Script manifest CSV is empty or missing headers")
        required_cols = {"script_id", "student_ref", "relative_pdf_path"}
        if not required_cols.issubset(set(reader.fieldnames)):
            missing = sorted(required_cols - set(reader.fieldnames))
            raise InvalidInputError(f"Script manifest missing required columns: {', '.join(missing)}")

        for line_num, row in enumerate(reader, start=2):
            script_id = (row.get("script_id") or "").strip()
            student_ref = (row.get("student_ref") or "").strip()
            rel_path_raw = (row.get("relative_pdf_path") or "").strip()
            exp_raw = (row.get("expected_pages") or "").strip()

            if not script_id or not student_ref or not rel_path_raw:
                raise InvalidInputError(f"Blank required value in scripts.csv at line {line_num}")

            if script_id in seen_scripts:
                raise InvalidInputError(f"Duplicate script_id '{script_id}' in scripts.csv")
            seen_scripts.add(script_id)

            if student_ref in seen_students:
                raise InvalidInputError(
                    f"Student '{student_ref}' appears more than once in scripts.csv"
                )
            seen_students.add(student_ref)

            if student_ref not in allowed_roster:
                raise InvalidInputError(
                    f"Student '{student_ref}' is not in active roster for centre '{scope.centre_id}'"
                )

            rel_path = Path(rel_path_raw)
            if rel_path.is_absolute():
                raise InvalidInputError(f"relative_pdf_path must be relative at line {line_num}")
            resolved_pdf = (base_dir / rel_path).resolve()
            try:
                resolved_pdf.relative_to(base_dir)
            except ValueError as exc:
                raise InvalidInputError(
                    f"relative_pdf_path escapes case directory at line {line_num}"
                ) from exc

            expected_pages: int | None = None
            if exp_raw and exp_raw.lower() != "unknown":
                try:
                    expected_pages = int(exp_raw)
                except ValueError as exc:
                    raise InvalidInputError(
                        f"Invalid expected_pages '{exp_raw}' at line {line_num}"
                    ) from exc
                if expected_pages < 1:
                    raise InvalidInputError(f"expected_pages must be >= 1 at line {line_num}")

            inputs.append(
                ScriptInput(
                    script_id=script_id,
                    student_ref=student_ref,
                    relative_pdf_path=rel_path_raw,
                    pdf_path=resolved_pdf,
                    expected_pages=expected_pages,
                )
            )

    return inputs


# 2. import_script
def import_script(
    scope: Scope,
    script_input: ScriptInput,
    *,
    storage: PrivateBlobStorage,
    db: DatabaseService | None = None,
    batch_context: BatchContext | None = None,
    render_profile: RenderProfile | None = None,
    max_pdf_bytes: int = 52_428_800,
    max_pdf_pages: int = 100,
) -> ScriptPages:
    """Register hash, render pages, deduplicate same-student uploads, and flag identity conflicts."""
    doc_ref = register_document(
        scope,
        script_input.pdf_path,
        "script",
        storage=storage,
        db=db,
        max_pdf_bytes=max_pdf_bytes,
        max_pdf_pages=max_pdf_pages,
    )
    page_manifest: PageManifest = render_pages(
        doc_ref,
        render_profile or RenderProfile(),
        scope=scope,
        storage=storage,
        db=db,
    )

    dedup_same_student = False
    identity_conflict = False
    conflicting_students: set[str] = set()
    content_conflict_for_student = False

    if batch_context is not None:
        prior_hashes_for_student = batch_context.student_to_hashes.setdefault(
            script_input.student_ref, set()
        )
        if doc_ref.sha256 in prior_hashes_for_student:
            dedup_same_student = True
        elif prior_hashes_for_student:
            content_conflict_for_student = True
        prior_hashes_for_student.add(doc_ref.sha256)

        students_with_hash = batch_context.hash_to_students.setdefault(doc_ref.sha256, set())
        students_with_hash.add(script_input.student_ref)
        if len(students_with_hash) > 1:
            identity_conflict = True
            conflicting_students.update(students_with_hash)

    if db is not None and batch_context is not None:
        with db.engine.connect() as conn:
            same_stu_rows = conn.execute(
                text(
                    "SELECT content_sha256 FROM script_revisions "
                    "WHERE centre_id = :cid AND batch_id = :bid AND student_ref = :sref AND is_current = TRUE"
                ),
                {
                    "cid": scope.centre_id,
                    "bid": batch_context.batch_id,
                    "sref": script_input.student_ref,
                },
            ).all()
            for r in same_stu_rows:
                if str(r[0]) == doc_ref.sha256:
                    dedup_same_student = True
                elif script_input.student_ref not in batch_context.replaced_students:
                    content_conflict_for_student = True

            other_stu_rows = conn.execute(
                text(
                    "SELECT student_ref FROM script_revisions "
                    "WHERE centre_id = :cid AND batch_id = :bid AND content_sha256 = :sha "
                    "AND student_ref <> :sref AND is_current = TRUE"
                ),
                {
                    "cid": scope.centre_id,
                    "bid": batch_context.batch_id,
                    "sha": doc_ref.sha256,
                    "sref": script_input.student_ref,
                },
            ).all()
            unreplaced_others = [
                str(r[0])
                for r in other_stu_rows
                if str(r[0]) not in batch_context.replaced_students
            ]
            if unreplaced_others:
                identity_conflict = True
                conflicting_students.add(script_input.student_ref)
                conflicting_students.update(unreplaced_others)

    return ScriptPages(
        script_input=script_input,
        document=doc_ref,
        pages=page_manifest.pages,
        deduplicated_for_student=dedup_same_student,
        identity_conflict=identity_conflict,
        conflicting_students=tuple(sorted(conflicting_students)),
        content_conflict_for_student=content_conflict_for_student,
    )


# 3. assess_page_quality
def assess_page_quality(
    page: RenderedPage,
    *,
    scope: Scope,
    storage: PrivateBlobStorage,
    seen_page_hashes: set[str] | None = None,
) -> PageQuality:
    """Assess unreadable, clipped, rotated, blank-looking, and duplicate candidates non-destructively."""
    img_bytes = storage.read_bytes(scope, page.page_blob_key)
    with Image.open(BytesIO(img_bytes)) as img:
        gray = img.convert("L")
        width, height = gray.size
        pixels = list(gray.getdata())

    total_px = max(1, len(pixels))
    mean_val = sum(pixels) / total_px
    variance = sum((p - mean_val) ** 2 for p in pixels) / total_px
    stddev = math.sqrt(variance)
    dark_count = sum(1 for p in pixels if p < 180)
    dark_ratio = dark_count / total_px

    # Inspect outer 2% border margin for clipped strokes/content
    margin_x = max(1, int(width * 0.02))
    margin_y = max(1, int(height * 0.02))
    border_total = 0
    border_dark = 0
    for y in range(height):
        in_y_border = y < margin_y or y >= (height - margin_y)
        row_offset = y * width
        if in_y_border:
            border_total += width
            border_dark += sum(1 for p in pixels[row_offset : row_offset + width] if p < 180)
        else:
            left_slice = pixels[row_offset : row_offset + margin_x]
            right_slice = pixels[row_offset + width - margin_x : row_offset + width]
            border_total += len(left_slice) + len(right_slice)
            border_dark += sum(1 for p in left_slice if p < 180)
            border_dark += sum(1 for p in right_slice if p < 180)

    border_dark_ratio = border_dark / max(1, border_total)

    rotated = (page.rotation_deg % 360) != 0
    blank_looking = dark_ratio < 0.002 and len(page.lines) == 0
    clipped = (not blank_looking) and border_dark_ratio > 0.08
    unreadable = (width < 400 or height < 400) or ((not blank_looking) and stddev < 6.0)

    duplicate_candidate = False
    if seen_page_hashes is not None:
        if page.page_sha256 in seen_page_hashes:
            duplicate_candidate = True
        else:
            seen_page_hashes.add(page.page_sha256)

    flags: list[str] = []
    if unreadable:
        flags.append("unreadable")
    if clipped:
        flags.append("clipped")
    if rotated:
        flags.append("rotated")
    if blank_looking:
        flags.append("blank_looking")
    if duplicate_candidate:
        flags.append("duplicate_candidate")

    return PageQuality(
        page_number=page.page_number,
        page_sha256=page.page_sha256,
        unreadable=unreadable,
        clipped=clipped,
        rotated=rotated,
        blank_looking=blank_looking,
        duplicate_candidate=duplicate_candidate,
        flags=tuple(flags),
        metrics={
            "width_px": width,
            "height_px": height,
            "dark_ratio": round(dark_ratio, 6),
            "border_dark_ratio": round(border_dark_ratio, 6),
            "stddev": round(stddev, 4),
        },
    )


# 4. validate_script_binding
def validate_script_binding(
    script_input: ScriptInput,
    script_pages: ScriptPages,
    observed_cover: ObservedCover | None = None,
    *,
    tutor_evidence: Mapping[str, str] | None = None,
) -> BindingDecision:
    """Compare manifest with cover evidence; hold identity conflicts and block mismatches."""
    observed_count = len(script_pages.pages)
    reasons: list[str] = []
    evidence_applied = False
    verified_student_by_tutor = (
        tutor_evidence.get(script_input.script_id) if tutor_evidence else None
    )

    if verified_student_by_tutor == script_input.student_ref:
        evidence_applied = True

    held_identity = False
    if script_pages.identity_conflict and not evidence_applied:
        held_identity = True
        others = ", ".join(s for s in script_pages.conflicting_students if s != script_input.student_ref)
        reasons.append(
            f"Identity conflict: identical PDF uploaded for multiple students ({others or 'duplicate hash'})"
        )

    if script_pages.content_conflict_for_student and not evidence_applied:
        reasons.append("Conflicting PDF content observed for the same student in this batch")

    if script_input.expected_pages is not None and observed_count != script_input.expected_pages:
        reasons.append(
            f"Manifest expected_pages={script_input.expected_pages}, observed {observed_count}"
        )

    if observed_cover is not None:
        if (
            observed_cover.cover_readable
            and observed_cover.student_ref
            and observed_cover.student_ref.strip() != script_input.student_ref
            and not evidence_applied
        ):
            held_identity = True
            reasons.append(
                f"Cover student_ref '{observed_cover.student_ref}' conflicts with manifest '{script_input.student_ref}'"
            )

        if (
            observed_cover.declared_pages is not None
            and observed_cover.declared_pages != observed_count
        ):
            reasons.append(
                f"Cover declared_pages={observed_cover.declared_pages}, observed {observed_count}"
            )

        if observed_cover.missing_page_suspected:
            reasons.append("Suspected missing page flagged on script cover/sequence")

    if held_identity:
        status = "held_identity_conflict"
        blocks_release = True
    elif reasons:
        status = "blocked"
        blocks_release = True
    else:
        status = "valid"
        blocks_release = False

    return BindingDecision(
        script_id=script_input.script_id,
        student_ref=script_input.student_ref,
        status=status,
        blocks_release=blocks_release,
        observed_pages=observed_count,
        expected_pages=script_input.expected_pages,
        reasons=tuple(reasons),
        tutor_evidence_applied=evidence_applied,
    )


def _apply_batch_cross_student_conflict_pass(
    script_pages_list: list[ScriptPages],
    decisions: list[BindingDecision],
    *,
    tutor_evidence: Mapping[str, str] | None = None,
) -> tuple[list[ScriptPages], list[BindingDecision]]:
    """Ensure every script sharing an identical SHA-256 across different students is held."""
    hash_to_students: dict[str, set[str]] = {}
    for sp in script_pages_list:
        hash_to_students.setdefault(sp.document.sha256, set()).add(sp.script_input.student_ref)

    updated_pages: list[ScriptPages] = []
    updated_decisions: list[BindingDecision] = []

    for sp, dec in zip(script_pages_list, decisions):
        students = hash_to_students.get(sp.document.sha256, set())
        evidence_ok = bool(
            tutor_evidence and tutor_evidence.get(sp.script_input.script_id) == sp.script_input.student_ref
        )
        if len(students) > 1 and not evidence_ok:
            sp2 = ScriptPages(
                script_input=sp.script_input,
                document=sp.document,
                pages=sp.pages,
                deduplicated_for_student=sp.deduplicated_for_student,
                identity_conflict=True,
                conflicting_students=tuple(sorted(students)),
                content_conflict_for_student=sp.content_conflict_for_student,
            )
            others = ", ".join(sorted(s for s in students if s != sp.script_input.student_ref))
            conflict_msg = f"Identity conflict: identical PDF hash shared with student(s): {others}"
            reasons = dec.reasons if conflict_msg in dec.reasons else dec.reasons + (conflict_msg,)
            dec2 = BindingDecision(
                script_id=dec.script_id,
                student_ref=dec.student_ref,
                status="held_identity_conflict",
                blocks_release=True,
                observed_pages=dec.observed_pages,
                expected_pages=dec.expected_pages,
                reasons=reasons,
                tutor_evidence_applied=dec.tutor_evidence_applied,
            )
            updated_pages.append(sp2)
            updated_decisions.append(dec2)
        else:
            updated_pages.append(sp)
            updated_decisions.append(dec)

    return updated_pages, updated_decisions


# 5. commit_intake
def commit_intake(
    batch_id: str,
    script_pages_list: list[ScriptPages],
    decisions: list[BindingDecision],
    *,
    scope: Scope,
    db: DatabaseService,
    exam_id: str = "exam",
    exam_revision_id: str | None = None,
    manifest_sha256: str | None = None,
    page_qualities_by_script: Mapping[str, list[PageQuality]] | None = None,
    tutor_evidence: Mapping[str, str] | None = None,
) -> IntakeRevision:
    """Persist valid scripts, held conflicts, and issues together; re-uploads create new revisions."""
    if len(script_pages_list) != len(decisions):
        raise InvalidInputError("script_pages_list and decisions must have identical length")

    script_pages_list, decisions = _apply_batch_cross_student_conflict_pass(
        script_pages_list, decisions, tutor_evidence=tutor_evidence
    )

    committed: list[dict[str, Any]] = []
    invalidated: list[str] = []
    issues: list[dict[str, Any]] = []
    dedup_count = 0
    held_count = 0
    blocked_count = 0

    with db.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO batches (batch_id, centre_id, exam_id, exam_revision_id, state, manifest_sha256) "
                "VALUES (:bid, :cid, :eid, :erid, :state, :msha) "
                "ON CONFLICT (batch_id) DO UPDATE SET "
                "manifest_sha256 = COALESCE(EXCLUDED.manifest_sha256, batches.manifest_sha256), "
                "updated_at = NOW()"
            ),
            {
                "bid": batch_id,
                "cid": scope.centre_id,
                "eid": exam_id,
                "erid": exam_revision_id,
                "state": BatchState.RECEIVED.value,
                "msha": manifest_sha256,
            },
        )

        # First collect existing active bindings for this batch to detect cross-student hash conflicts
        # across separate commits as well.
        existing_batch_rows = conn.execute(
            text(
                "SELECT script_revision_id, script_id, student_ref, content_sha256, "
                "revision_number, binding_status, expected_pages "
                "FROM script_revisions "
                "WHERE centre_id = :cid AND batch_id = :bid AND is_current = TRUE "
                "FOR UPDATE"
            ),
            {"cid": scope.centre_id, "bid": batch_id},
        ).mappings().all()

        existing_by_student = {str(r["student_ref"]): dict(r) for r in existing_batch_rows}

        for sp, dec in zip(script_pages_list, decisions):
            if sp.deduplicated_for_student:
                dedup_count += 1

            sref = sp.script_input.student_ref
            sid = sp.script_input.script_id
            qualities = [
                q.to_dict()
                for q in (page_qualities_by_script.get(sid, []) if page_qualities_by_script else [])
            ]
            has_quality_issue = any(
                q["unreadable"] or q["clipped"] or q["duplicate_candidate"] for q in qualities
            )

            script_state = (
                ScriptRevisionState.NEEDS_REVIEW.value
                if (dec.blocks_release or has_quality_issue)
                else ScriptRevisionState.RECEIVED.value
            )

            prior = existing_by_student.get(sref)
            if (
                prior is not None
                and str(prior["content_sha256"]) == sp.document.sha256
                and str(prior["script_id"]) == sid
                and str(prior["binding_status"]) == dec.status
                and prior["expected_pages"] == dec.expected_pages
            ):
                # Identical same-student retry: create no extra binding
                dedup_count += 1
                committed.append(
                    {
                        "script_revision_id": str(prior["script_revision_id"]),
                        "script_id": sid,
                        "student_ref": sref,
                        "revision_number": int(prior["revision_number"]),
                        "binding_status": dec.status,
                        "blocks_release": dec.blocks_release,
                        "reused": True,
                    }
                )
            else:
                next_rev = 1
                if prior is not None:
                    prior_id = str(prior["script_revision_id"])
                    next_rev = int(prior["revision_number"]) + 1
                    conn.execute(
                        text(
                            "UPDATE script_revisions "
                            "SET is_current = FALSE, state = :superseded, invalidated_at = NOW() "
                            "WHERE script_revision_id = :prid"
                        ),
                        {
                            "superseded": ScriptRevisionState.SUPERSEDED.value,
                            "prid": prior_id,
                        },
                    )
                    invalidated.append(prior_id)

                max_rev_row = conn.execute(
                    text(
                        "SELECT COALESCE(MAX(revision_number), 0) FROM script_revisions "
                        "WHERE centre_id = :cid AND batch_id = :bid AND script_id = :sid"
                    ),
                    {"cid": scope.centre_id, "bid": batch_id, "sid": sid},
                ).first()
                next_rev = max(next_rev, int(max_rev_row[0] if max_rev_row else 0) + 1)

                rev_id = f"srev_{batch_id}_{sid}_r{next_rev}_{uuid.uuid4().hex[:8]}"
                script_issues = [
                    {"script_id": sid, "reason": r} for r in dec.reasons
                ]
                conn.execute(
                    text(
                        "INSERT INTO script_revisions "
                        "(script_revision_id, centre_id, batch_id, script_id, student_ref, "
                        "revision_number, is_current, state, document_id, content_sha256, "
                        "page_count, expected_pages, binding_status, blocks_release, "
                        "page_qualities_json, binding_decision_json, issues_json) "
                        "VALUES (:srid, :cid, :bid, :sid, :sref, :rev, TRUE, :state, :did, :sha, "
                        ":pcnt, :exp, :bstat, :blk, CAST(:pq AS jsonb), CAST(:bd AS jsonb), CAST(:iss AS jsonb))"
                    ),
                    {
                        "srid": rev_id,
                        "cid": scope.centre_id,
                        "bid": batch_id,
                        "sid": sid,
                        "sref": sref,
                        "rev": next_rev,
                        "state": script_state,
                        "did": sp.document.document_id,
                        "sha": sp.document.sha256,
                        "pcnt": len(sp.pages),
                        "exp": dec.expected_pages,
                        "bstat": dec.status,
                        "blk": dec.blocks_release,
                        "pq": json.dumps(qualities),
                        "bd": json.dumps(dec.to_dict()),
                        "iss": json.dumps(script_issues),
                    },
                )
                committed.append(
                    {
                        "script_revision_id": rev_id,
                        "script_id": sid,
                        "student_ref": sref,
                        "revision_number": next_rev,
                        "binding_status": dec.status,
                        "blocks_release": dec.blocks_release,
                        "reused": False,
                    }
                )

            if dec.status == "held_identity_conflict":
                held_count += 1
            elif dec.blocks_release:
                blocked_count += 1

            for reason in dec.reasons:
                issues.append({"script_id": sid, "status": dec.status, "message": reason})

        # Also check if any prior active rows in DB share a content_sha256 with a newly committed different student
        all_active = conn.execute(
            text(
                "SELECT script_revision_id, script_id, student_ref, content_sha256 "
                "FROM script_revisions "
                "WHERE centre_id = :cid AND batch_id = :bid AND is_current = TRUE"
            ),
            {"cid": scope.centre_id, "bid": batch_id},
        ).mappings().all()

        db_hash_students: dict[str, list[dict[str, Any]]] = {}
        for row in all_active:
            db_hash_students.setdefault(str(row["content_sha256"]), []).append(dict(row))

        for sha, rows_for_sha in db_hash_students.items():
            distinct_students = {str(r["student_ref"]) for r in rows_for_sha}
            if len(distinct_students) > 1:
                for row in rows_for_sha:
                    sid = str(row["script_id"])
                    sref = str(row["student_ref"])
                    ev_ok = bool(tutor_evidence and tutor_evidence.get(sid) == sref)
                    if not ev_ok:
                        conn.execute(
                            text(
                                "UPDATE script_revisions "
                                "SET binding_status = 'held_identity_conflict', "
                                "blocks_release = TRUE, state = :nrev "
                                "WHERE script_revision_id = :srid"
                            ),
                            {
                                "nrev": ScriptRevisionState.NEEDS_REVIEW.value,
                                "srid": str(row["script_revision_id"]),
                            },
                        )

        needs_review_total = conn.execute(
            text(
                "SELECT COUNT(*) FROM script_revisions "
                "WHERE centre_id = :cid AND batch_id = :bid AND is_current = TRUE "
                "AND (blocks_release = TRUE OR state = :nrev)"
            ),
            {
                "cid": scope.centre_id,
                "bid": batch_id,
                "nrev": ScriptRevisionState.NEEDS_REVIEW.value,
            },
        ).scalar_one()

        batch_state = (
            BatchState.NEEDS_REVIEW.value if int(needs_review_total) > 0 else BatchState.RECEIVED.value
        )
        conn.execute(
            text("UPDATE batches SET state = :st, updated_at = NOW() WHERE batch_id = :bid"),
            {"st": batch_state, "bid": batch_id},
        )
        conn.execute(
            text(
                "INSERT INTO audit_entries "
                "(audit_id, centre_id, actor_id, entity_type, entity_id, action, details_json) "
                "VALUES (:aid, :cid, :actor, 'batch', :bid, 'commit_intake', CAST(:djson AS jsonb))"
            ),
            {
                "aid": f"aud_{uuid.uuid4().hex}",
                "cid": scope.centre_id,
                "actor": scope.actor_id,
                "bid": batch_id,
                "djson": json.dumps(
                    {
                        "scripts_committed": len(committed),
                        "invalidated_revisions": invalidated,
                        "held_conflicts": held_count,
                        "blocked": blocked_count,
                    }
                ),
            },
        )

    return IntakeRevision(
        batch_id=batch_id,
        centre_id=scope.centre_id,
        batch_state=batch_state,
        committed_revisions=tuple(committed),
        deduplicated_count=dedup_count,
        held_conflict_count=held_count,
        blocked_count=blocked_count,
        invalidated_prior_revisions=tuple(invalidated),
        issues=tuple(issues),
    )


def build_private_contact_sheet(
    script_pages_list: list[ScriptPages],
    out_path: Path,
    *,
    scope: Scope,
    storage: PrivateBlobStorage,
    qualities_by_script: Mapping[str, list[PageQuality]] | None = None,
) -> Path:
    """Render a private thumbnail contact sheet (omitting student display names) for visual inspection."""
    thumb_w, thumb_h = 180, 240
    pad = 12
    header_h = 26
    cols = max(1, max((len(sp.pages) for sp in script_pages_list), default=1))
    rows = max(1, len(script_pages_list))

    sheet_w = pad + cols * (thumb_w + pad)
    sheet_h = pad + rows * (thumb_h + header_h + pad)
    canvas_img = Image.new("RGB", (sheet_w, sheet_h), color=(248, 249, 251))
    draw = ImageDraw.Draw(canvas_img)

    for r_idx, sp in enumerate(script_pages_list):
        q_list = qualities_by_script.get(sp.script_input.script_id, []) if qualities_by_script else []
        q_by_page = {q.page_number: q for q in q_list}
        for c_idx, pg in enumerate(sp.pages):
            x = pad + c_idx * (thumb_w + pad)
            y = pad + r_idx * (thumb_h + header_h + pad)
            thumb_bytes = storage.read_bytes(scope, pg.thumbnail_blob_key)
            with Image.open(BytesIO(thumb_bytes)) as t_img:
                resized = t_img.convert("RGB").resize((thumb_w, thumb_h))
                canvas_img.paste(resized, (x, y + header_h))

            pq = q_by_page.get(pg.page_number)
            flag_txt = f" [{','.join(pq.flags)}]" if pq and pq.flags else ""
            label = f"{sp.script_input.script_id} p{pg.page_number}{flag_txt}"
            draw.text((x, y + 4), label[:32], fill=(20, 20, 20))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas_img.save(out_path, format="PNG")
    return out_path
