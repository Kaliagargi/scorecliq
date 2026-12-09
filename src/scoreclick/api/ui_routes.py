"""Extended HTTP API routes powering full end-to-end React UI + PostgreSQL pipeline workflows."""

from __future__ import annotations

import dataclasses
import json
import mimetypes
import tempfile
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import text

from scoreclick.core.auth import Scope
from scoreclick.core.domain import AnswerDisposition, Role
from scoreclick.core.errors import InvalidInputError, PrerequisiteBlockedError
from scoreclick.core.services import Services
from scoreclick.gateway import ExecutionMode, GatewayPolicy, RateCard
from scoreclick.pipeline.answer_mapping import (
    AnswerMap,
    assemble_answer_regions,
    detect_answer_regions,
    finalize_answer_map_dispositions,
    propose_question_matches,
    save_answer_map_revision,
)
from scoreclick.pipeline.exam_intake import (
    ExamDraft,
    KeyMapping,
    RenderProfile,
    check_exam_structure,
    map_key_to_questions,
    read_exam_structure,
    register_document,
    render_pages,
    save_exam_draft_revision,
)
from scoreclick.pipeline.grading import (
    CriterionDraft,
    aggregate_marks,
    assess_diagram,
    assess_equation,
    assess_numerical,
    assess_objective,
    assess_theory,
    build_grading_input,
    persist_grading_results,
    read_answer_evidence,
    validate_criterion_drafts,
)
from scoreclick.pipeline.ocr_routing import (
    AnswerEvidence,
    EvidenceRegion,
    LocalPageOcrBackend,
    build_answer_evidence_json,
    run_paddleocr_page,
)
from scoreclick.pipeline.release import (
    amend_release,
    build_student_report,
    deliver_report,
    get_released_report,
    render_student_report_pdf,
    validate_release,
)
from scoreclick.pipeline.review_feedback import (
    ApprovedScore,
    apply_feedback_edit,
    plan_feedback,
    render_feedback,
    save_feedback_draft_revision,
    validate_feedback,
)
from scoreclick.pipeline.rubric import RubricDraft, draft_criteria, validate_rubric
from scoreclick.pipeline.script_intake import (
    BatchContext,
    ScriptInput,
    ScriptPages,
    assess_page_quality,
    commit_intake,
    import_script,
    validate_script_binding,
)
from scoreclick.pipeline.textbook import IndexRevision, build_section_index, extract_book_pages
from scoreclick.pipeline.verification import (
    RoutingPolicy,
    find_disagreement,
    persist_verification_results,
    route_review,
)


class OpenReviewItemBody(BaseModel):
    question_id: str
    criterion_id: str | None = None
    reason: str | None = None


class RemapEvidenceBody(BaseModel):
    region_id: str
    from_question_id: str
    to_question_id: str


class FeedbackEditBody(BaseModel):
    feedback_revision_id: str
    edit: dict[str, Any]


class ReleasePreviewBody(BaseModel):
    report_revision_ids: list[str]
    next_test_at: str | None = None


class AmendReleaseBody(BaseModel):
    reason: str
    correction: dict[str, Any] = Field(default_factory=dict)


def _decode_evidence_jsonl(raw_text: str) -> dict[str, AnswerEvidence]:
    out: dict[str, AnswerEvidence] = {}
    for ln in raw_text.splitlines():
        if not ln.strip():
            continue
        obj = json.loads(ln)
        regs = tuple(
            EvidenceRegion(
                region_id=str(r["region_id"]),
                page=int(r["page"]),
                polygon=tuple((float(p[0]), float(p[1])) for p in r.get("polygon", [])),
                bbox=tuple(float(x) for x in r["bbox"]),  # type: ignore[arg-type]
                line_text=str(r.get("line_text", "")),
                confidence=float(r.get("confidence", 0.0)),
                kind=str(r.get("kind", "text")),
            )
            for r in obj.get("regions", [])
        )
        ev = AnswerEvidence(
            schema_version=str(obj.get("schema_version", "1.0")),
            script_ref=str(obj["script_ref"]),
            answer_id=str(obj["answer_id"]),
            question_id=str(obj["question_id"]),
            answer_type=str(obj["answer_type"]),
            status=str(obj["status"]),
            raw_ocr_text=str(obj.get("raw_ocr_text", "")),
            regions=regs,
            crop_refs=tuple(str(c) for c in obj.get("crop_refs", [])),
            uncertainty_flags=tuple(str(f) for f in obj.get("uncertainty_flags", [])),
        )
        out[ev.question_id] = ev
    return out


def create_ui_router(
    services: Services,
    resolve_scope: Callable[..., Scope],
) -> APIRouter:
    """Create APIRouter exposing full end-to-end UI + pipeline workflows."""
    router = APIRouter()

    def _scope_operator(
        x_actor_id: str | None = Header(default=None),
        x_centre_id: str | None = Header(default=None),
    ) -> Scope:
        return resolve_scope(Role.OPERATOR, x_actor_id=x_actor_id, x_centre_id=x_centre_id)

    def _scope_reviewer(
        x_actor_id: str | None = Header(default=None),
        x_centre_id: str | None = Header(default=None),
    ) -> Scope:
        return resolve_scope(Role.REVIEWER, x_actor_id=x_actor_id, x_centre_id=x_centre_id)

    def _scope_releaser(
        x_actor_id: str | None = Header(default=None),
        x_centre_id: str | None = Header(default=None),
    ) -> Scope:
        return resolve_scope(Role.TUTOR, action="release", x_actor_id=x_actor_id, x_centre_id=x_centre_id)

    def _scope_any(
        x_actor_id: str | None = Header(default=None),
        x_centre_id: str | None = Header(default=None),
        x_role: str | None = Header(default="tutor"),
    ) -> Scope:
        try:
            role_enum = Role((x_role or "tutor").strip().lower())
        except ValueError as exc:
            raise HTTPException(status_code=403, detail={"code": "access_denied", "message": "Invalid X-Role"}) from exc
        return resolve_scope(role_enum, x_actor_id=x_actor_id, x_centre_id=x_centre_id)

    @router.get("/v1/session", status_code=200)
    def get_session(scope: Scope = Depends(_scope_any)) -> dict[str, Any]:
        return {
            "actor_id": scope.actor_id,
            "centre_id": scope.centre_id,
            "role": scope.granted_role.value,
        }

    @router.get("/v1/exams", status_code=200)
    def list_exams(scope: Scope = Depends(_scope_reviewer)) -> dict[str, Any]:
        with services.db.engine.connect() as conn:
            exam_rows = conn.execute(
                text(
                    "SELECT er.exam_revision_id, er.exam_id, er.revision_number, er.state, er.advertised_total_half_marks, "
                    "er.computed_total_half_marks, er.structure_json, er.key_mapping_json, er.created_at, "
                    "dp.original_filename AS paper_filename, dp.page_count AS paper_pages, "
                    "dk.original_filename AS key_filename, dk.page_count AS key_pages "
                    "FROM exam_revisions er "
                    "JOIN documents dp ON dp.document_id = er.paper_document_id "
                    "LEFT JOIN documents dk ON dk.document_id = er.key_document_id "
                    "WHERE er.centre_id = :cid ORDER BY er.created_at DESC"
                ),
                {"cid": scope.centre_id},
            ).mappings().all()

            rub_rows = conn.execute(
                text(
                    "SELECT DISTINCT ON (exam_id) exam_id, rubric_revision_id, version, state, total_half_marks, rubric_json "
                    "FROM rubric_revisions WHERE centre_id = :cid ORDER BY exam_id, version DESC"
                ),
                {"cid": scope.centre_id},
            ).mappings().all()
            rub_by_exam = {str(r["exam_id"]): dict(r) for r in rub_rows}

            book_rows = conn.execute(
                text(
                    "SELECT index_revision_id, edition, page_count, section_count "
                    "FROM book_index_revisions WHERE centre_id = :cid ORDER BY created_at DESC"
                ),
                {"cid": scope.centre_id},
            ).mappings().all()

        seen_exams: set[str] = set()
        items: list[dict[str, Any]] = []
        for er in exam_rows:
            eid = str(er["exam_id"])
            if eid in seen_exams:
                continue
            seen_exams.add(eid)
            rub = rub_by_exam.get(eid)
            rub_draft_dict = dict(rub["rubric_json"]) if rub else None
            if rub_draft_dict is None and er["key_mapping_json"] is not None:
                rub_draft_dict = draft_criteria(
                    ExamDraft.from_dict(er["structure_json"]),
                    KeyMapping.from_dict(er["key_mapping_json"]),
                    exam_revision_id=str(er["exam_revision_id"]),
                    expected_version=0,
                    expected_total_half_marks=int(er["computed_total_half_marks"]),
                ).to_dict()
            items.append(
                {
                    "exam_id": eid,
                    "exam_revision_id": str(er["exam_revision_id"]),
                    "state": str(er["state"]),
                    "total_half_marks": int(er["computed_total_half_marks"]),
                    "paper_filename": str(er["paper_filename"]),
                    "paper_pages": int(er["paper_pages"]),
                    "key_filename": str(er["key_filename"] or ""),
                    "key_pages": int(er["key_pages"] or 0),
                    "structure": dict(er["structure_json"]),
                    "key_mapping": dict(er["key_mapping_json"]) if er["key_mapping_json"] else None,
                    "rubric_revision_id": str(rub["rubric_revision_id"]) if rub else None,
                    "rubric_state": str(rub["state"]) if rub else "needs_review",
                    "rubric_version": int(rub["version"]) if rub else 0,
                    "rubric_draft": rub_draft_dict,
                }
            )
        return {
            "exams": items,
            "books": [dict(b) for b in book_rows],
        }

    @router.post("/v1/exams/ingest", status_code=201)
    async def ingest_exam_upload(
        exam_id: str = Form(...),
        edition: str = Form("NCERT-2025"),
        expected_total_half_marks: int = Form(160),
        paper_pdf: UploadFile = File(...),
        key_pdf: UploadFile = File(...),
        textbook_pdf: UploadFile | None = File(default=None),
        scope: Scope = Depends(_scope_operator),
    ) -> dict[str, Any]:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            p_path = root / (paper_pdf.filename or "paper.pdf")
            k_path = root / (key_pdf.filename or "key.pdf")
            p_path.write_bytes(await paper_pdf.read())
            k_path.write_bytes(await key_pdf.read())

            profile = RenderProfile()
            paper_doc = register_document(scope, p_path, "paper", storage=services.storage, db=services.db)
            paper_pages = render_pages(paper_doc, profile, scope=scope, storage=services.storage, db=services.db)
            exam_draft = read_exam_structure(paper_pages, exam_id=exam_id.strip())

            key_doc = register_document(scope, k_path, "key", storage=services.storage, db=services.db)
            key_pages = render_pages(key_doc, profile, scope=scope, storage=services.storage, db=services.db)
            key_mapping = map_key_to_questions(exam_draft, key_pages)

            check_report = check_exam_structure(exam_draft, expected_total_half_marks=expected_total_half_marks)
            exam_rev_id = save_exam_draft_revision(services.db, scope, exam_draft, key_mapping, check_report)

            rub_draft = draft_criteria(
                exam_draft,
                key_mapping,
                exam_revision_id=exam_rev_id,
                expected_version=0,
                expected_total_half_marks=expected_total_half_marks,
            )
            rub_val = validate_rubric(rub_draft)

            book_summary: dict[str, Any] | None = None
            if textbook_pdf is not None:
                b_path = root / (textbook_pdf.filename or "textbook.pdf")
                b_path.write_bytes(await textbook_pdf.read())
                b_doc = register_document(scope, b_path, "textbook", storage=services.storage, db=services.db)
                b_pages = extract_book_pages(b_doc, scope=scope, storage=services.storage)
                idx_rev = build_section_index(b_pages, edition, document_id=b_doc.document_id, scope=scope, db=services.db)
                book_summary = {
                    "index_revision_id": idx_rev.index_revision_id,
                    "edition": idx_rev.edition,
                    "page_count": idx_rev.page_count,
                    "section_count": len(idx_rev.sections),
                }

        return {
            "exam_id": exam_draft.exam_id,
            "exam_revision_id": exam_rev_id,
            "exam_draft": exam_draft.to_dict(),
            "key_mapping": key_mapping.to_dict(),
            "structure_issues": [i.to_dict() for i in check_report.issues],
            "rubric_draft": rub_draft.to_dict(),
            "rubric_validation": {
                "issues": [i.to_dict() if hasattr(i, "to_dict") else dataclasses.asdict(i) for i in rub_val.issues],
                "question_totals": rub_val.question_totals,
                "min_path_half_marks": rub_val.min_path_half_marks,
                "max_path_half_marks": rub_val.max_path_half_marks,
                "criterion_count": rub_val.criterion_count,
            },
            "book_index": book_summary,
        }

    @router.get("/v1/books/lookup", status_code=200)
    def lookup_books(
        edition: str = Query("NCERT-2025"),
        query: str = Query(""),
        scope: Scope = Depends(_scope_reviewer),
    ) -> dict[str, Any]:
        with services.db.engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT section_id, title, chapter_number, section_number, pdf_page_start, pdf_page_end, "
                    "printed_page_start, printed_page_end, content_text "
                    "FROM book_sections WHERE centre_id = :cid AND edition = :ed "
                    "ORDER BY pdf_page_start LIMIT 50"
                ),
                {"cid": scope.centre_id, "ed": edition},
            ).mappings().all()
        q_low = query.strip().lower()
        filtered = [
            dict(r)
            for r in rows
            if not q_low or q_low in f"{r['title']} {r['content_text']}".lower()
        ]
        return {"edition": edition, "sections": filtered[:20]}

    @router.get("/v1/batches", status_code=200)
    def list_batches(scope: Scope = Depends(_scope_reviewer)) -> dict[str, Any]:
        with services.db.engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT b.batch_id, b.exam_id, b.exam_revision_id, b.state, b.created_at, b.updated_at, "
                    "(SELECT COUNT(*) FROM script_revisions sr WHERE sr.batch_id = b.batch_id AND sr.centre_id = b.centre_id AND sr.is_current = TRUE) AS submitted_count, "
                    "(SELECT COUNT(*) FROM script_revisions sr WHERE sr.batch_id = b.batch_id AND sr.centre_id = b.centre_id AND sr.is_current = TRUE AND sr.state = 'released') AS released_count, "
                    "(SELECT COUNT(*) FROM review_items ri WHERE ri.batch_id = b.batch_id AND ri.centre_id = b.centre_id AND ri.status = 'open') AS open_review_items "
                    "FROM batches b WHERE b.centre_id = :cid ORDER BY b.created_at DESC"
                ),
                {"cid": scope.centre_id},
            ).mappings().all()
        return {
            "batches": [
                {
                    "batch_id": str(r["batch_id"]),
                    "exam_id": str(r["exam_id"]),
                    "exam_revision_id": str(r["exam_revision_id"]) if r["exam_revision_id"] else None,
                    "state": str(r["state"]),
                    "submitted_count": int(r["submitted_count"]),
                    "released_count": int(r["released_count"]),
                    "open_review_items": int(r["open_review_items"]),
                    "created_at": r["created_at"].isoformat() if r["created_at"] else None,
                    "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
                }
                for r in rows
            ]
        }

    @router.post("/v1/batches/{batch_id}/scripts/upload", status_code=201)
    async def upload_and_process_script(
        batch_id: str,
        student_ref: str = Form(...),
        script_id: str | None = Form(default=None),
        expected_pages: int | None = Form(default=None),
        file: UploadFile = File(...),
        scope: Scope = Depends(_scope_operator),
    ) -> dict[str, Any]:
        clean_sref = student_ref.strip()
        clean_sid = (script_id or f"scr_{clean_sref.lower()}").strip()

        with services.db.engine.begin() as conn:
            batch_row = conn.execute(
                text("SELECT exam_id, exam_revision_id FROM batches WHERE centre_id = :cid AND batch_id = :bid"),
                {"cid": scope.centre_id, "bid": batch_id},
            ).mappings().first()
            if batch_row is None:
                raise InvalidInputError(f"Batch '{batch_id}' not found")
            exam_id = str(batch_row["exam_id"])

            exam_row = conn.execute(
                text(
                    "SELECT exam_revision_id, structure_json FROM exam_revisions "
                    "WHERE centre_id = :cid AND exam_id = :eid ORDER BY revision_number DESC LIMIT 1"
                ),
                {"cid": scope.centre_id, "eid": exam_id},
            ).mappings().first()
            if exam_row is None:
                raise PrerequisiteBlockedError(f"Exam structure for '{exam_id}' not found")
            exam_draft = ExamDraft.from_dict(exam_row["structure_json"])

            rub_row = conn.execute(
                text(
                    "SELECT rubric_revision_id, rubric_json FROM rubric_revisions "
                    "WHERE centre_id = :cid AND exam_id = :eid AND state = 'approved' ORDER BY version DESC LIMIT 1"
                ),
                {"cid": scope.centre_id, "eid": exam_id},
            ).mappings().first()
            if rub_row is None:
                raise PrerequisiteBlockedError(f"Approved rubric for '{exam_id}' is required before processing scripts")
            rubric_rev_id = str(rub_row["rubric_revision_id"])
            rubric_obj = RubricDraft.from_dict(rub_row["rubric_json"])

            # Ensure roster member exists for pilot upload ergonomics
            conn.execute(
                text(
                    "INSERT INTO roster_members (roster_id, centre_id, student_ref, active) "
                    "VALUES (:rid, :cid, :sref, TRUE) ON CONFLICT (centre_id, student_ref) DO NOTHING"
                ),
                {"rid": f"ros_{uuid.uuid4().hex[:10]}", "cid": scope.centre_id, "sref": clean_sref},
            )
            roster_rows = conn.execute(
                text("SELECT student_ref FROM roster_members WHERE centre_id = :cid AND active = TRUE"),
                {"cid": scope.centre_id},
            ).scalars().all()
            seen_hashes_rows = conn.execute(
                text("SELECT student_ref, content_sha256 FROM script_revisions WHERE centre_id = :cid AND batch_id = :bid AND is_current = TRUE"),
                {"cid": scope.centre_id, "bid": batch_id},
            ).mappings().all()

        hash_to_students: dict[str, set[str]] = {}
        student_to_hashes: dict[str, set[str]] = {}
        for r in seen_hashes_rows:
            sref_r = str(r["student_ref"])
            sha_r = str(r["content_sha256"])
            hash_to_students.setdefault(sha_r, set()).add(sref_r)
            student_to_hashes.setdefault(sref_r, set()).add(sha_r)
        ctx = BatchContext(
            batch_id=batch_id,
            hash_to_students=hash_to_students,
            student_to_hashes=student_to_hashes,
        )

        with tempfile.TemporaryDirectory() as td:
            pdf_path = Path(td) / (file.filename or f"{clean_sref}.pdf")
            pdf_path.write_bytes(await file.read())
            s_in = ScriptInput(
                script_id=clean_sid,
                student_ref=clean_sref,
                relative_pdf_path="",
                pdf_path=pdf_path,
                expected_pages=expected_pages,
            )
            profile = RenderProfile()
            sp = import_script(scope, s_in, storage=services.storage, db=services.db, batch_context=ctx, render_profile=profile)

            seen_pg_hashes: set[str] = set()
            pqs = []
            for pg in sp.pages:
                pq = assess_page_quality(pg, scope=scope, storage=services.storage, seen_page_hashes=seen_pg_hashes)
                seen_pg_hashes.add(pq.page_sha256)
                pqs.append(pq)
            pq_map = {pq.page_number: pq for pq in pqs}

            decision = validate_script_binding(s_in, sp)
            intake_rev = commit_intake(
                batch_id,
                [sp],
                [decision],
                scope=scope,
                db=services.db,
                exam_id=exam_id,
                exam_revision_id=str(exam_row["exam_revision_id"]),
                page_qualities_by_script={clean_sid: pqs},
            )
            if intake_rev.committed_revisions:
                first_comm = intake_rev.committed_revisions[0]
                if isinstance(first_comm, Mapping):
                    srev_id = str(first_comm["script_revision_id"])
                else:
                    srev_id = str(getattr(first_comm, "script_revision_id", first_comm))
            else:
                with services.db.engine.connect() as conn:
                    srev_id = str(
                        conn.execute(
                            text(
                                "SELECT script_revision_id FROM script_revisions "
                                "WHERE centre_id = :cid AND batch_id = :bid AND script_id = :sid AND is_current = TRUE"
                            ),
                            {"cid": scope.centre_id, "bid": batch_id, "sid": clean_sid},
                        ).scalar_one()
                    )

            # Stage 06: OCR + Region Mapping
            ocr_backend = LocalPageOcrBackend()
            page_ocrs = [
                run_paddleocr_page(
                    pg,
                    profile,
                    scope=scope,
                    storage=services.storage,
                    db=services.db,
                    ocr_backend=ocr_backend,
                    content_sha256=sp.document.sha256,
                )
                for pg in sp.pages
            ]
            regions = detect_answer_regions(sp, page_ocrs=page_ocrs, scope=scope, storage=services.storage)
            candidates = propose_question_matches(regions, exam_draft)
            ans_map = assemble_answer_regions(candidates, exam_draft, script_id=clean_sid)
            ans_map = finalize_answer_map_dispositions(ans_map, exam_draft, pq_map)

            ev_list = build_answer_evidence_json(
                ans_map,
                page_ocrs,
                script_ref=clean_sid,
                exam=exam_draft,
                page_qualities=pq_map,
            )
            ev_jsonl = "\n".join(json.dumps(ev.to_dict()) for ev in ev_list) + "\n"
            ev_blob_key = f"answer_evidence/{batch_id}/{srev_id}_evidence.jsonl"
            services.storage.write_bytes(scope, ev_blob_key, ev_jsonl.encode("utf-8"))
            save_answer_map_revision(services.db, scope, batch_id, srev_id, ans_map, evidence_blob_key=ev_blob_key)

            # Stage 07: Criterion Grading (dry_run deterministic)
            ev_by_q = {ev.question_id: ev for ev in ev_list}
            q_rubric_by_id = {qr.question_id: qr for qr in rubric_obj.questions}
            policy = GatewayPolicy(
                run_id=f"api_up_{uuid.uuid4().hex[:8]}",
                centre_id=scope.centre_id,
                max_paid_calls=0,
                max_cost_micro_usd=0,
                rate_card=RateCard(
                    revision="rc-api-v1",
                    provider_alias="stub",
                    model_name="gemini-2.5-flash",
                    input_micro_usd_per_1k_tokens=150,
                    output_micro_usd_per_1k_tokens=600,
                    image_micro_usd_per_image=250,
                ),
            )
            all_drafts: list[CriterionDraft] = []
            obs_by_q: dict[str, Any] = {}
            for q in exam_draft.questions:
                qrub = q_rubric_by_id.get(q.question_id)
                if qrub is None:
                    continue
                ev = ev_by_q.get(q.question_id) or AnswerEvidence(
                    schema_version="1.0",
                    script_ref=clean_sid,
                    answer_id=f"ans_{clean_sid}_{q.question_id}",
                    question_id=q.question_id,
                    answer_type="theory",
                    status="missing",
                    raw_ocr_text="",
                    regions=(),
                    crop_refs=(),
                )
                g_in = build_grading_input(q, qrub, ev, scope=scope, storage=services.storage)
                obs = read_answer_evidence(
                    g_in,
                    provider=services.provider,
                    scope=scope,
                    policy=policy,
                    db=services.db,
                    storage=services.storage,
                    mode=ExecutionMode.DRY_RUN,
                )
                obs_by_q[q.question_id] = obs
                if ev.answer_type == "mcq":
                    q_drafts = assess_objective(q, obs, qrub)
                elif ev.answer_type == "numerical":
                    q_drafts = assess_numerical(q, obs, qrub)
                elif ev.answer_type == "equation":
                    q_drafts = assess_equation(q, obs, qrub)
                elif ev.answer_type == "diagram":
                    q_drafts = assess_diagram(
                        q,
                        ev.crop_refs,
                        qrub,
                        provider=services.provider,
                        observations=obs,
                        scope=scope,
                        policy=policy,
                        db=services.db,
                        storage=services.storage,
                        mode=ExecutionMode.DRY_RUN,
                    )
                else:
                    q_drafts = assess_theory(q, obs, qrub)
                all_drafts.extend(q_drafts)

            val_issues = validate_criterion_drafts(all_drafts, rubric_obj, ans_map)
            score_draft = aggregate_marks(all_drafts, rubric_obj)
            persist_grading_results(
                services.db,
                scope,
                batch_id=batch_id,
                script_revision_id=srev_id,
                rubric_revision_id=rubric_rev_id,
                drafts=all_drafts,
                score_draft=score_draft,
            )

            # Stage 08: Verification & Review Routing
            signals = find_disagreement(
                all_drafts,
                obs_by_q,
                val_issues,
                answer_map=ans_map,
                evidence_by_question=ev_by_q,
                script_meta={
                    "binding_status": decision.status,
                    "blocks_release": decision.blocks_release,
                    "page_qualities": [
                        {
                            "page_number": pq.page_number,
                            "clipped": pq.clipped,
                            "rotated": pq.rotated,
                            "unreadable": pq.unreadable,
                            "blank_looking": pq.blank_looking,
                            "flags": list(pq.flags),
                        }
                        for pq in pqs
                    ],
                },
                rubric=rubric_obj,
                question_types={q.question_id: ev_by_q[q.question_id].answer_type for q in exam_draft.questions if q.question_id in ev_by_q},
            )
            ritems = route_review(
                score_draft,
                signals,
                RoutingPolicy(),
                observations=obs_by_q,
                rubric=rubric_obj,
                centre_id=scope.centre_id,
                batch_id=batch_id,
                script_revision_id=srev_id,
                rubric_revision_id=rubric_rev_id,
            )
            persist_verification_results(
                services.db,
                scope,
                run_id=policy.run_id,
                batch_id=batch_id,
                script_revision_id=srev_id,
                rubric_revision_id=rubric_rev_id,
                review_items=ritems,
            )

        return {
            "batch_id": batch_id,
            "script_id": clean_sid,
            "script_revision_id": srev_id,
            "student_ref": clean_sref,
            "binding_status": decision.status,
            "blocks_release": decision.blocks_release,
            "page_count": sp.document.page_count,
            "review_items_created": len(ritems.items),
        }

    @router.get("/v1/batches/{batch_id}/scripts", status_code=200)
    def list_batch_scripts(batch_id: str, scope: Scope = Depends(_scope_reviewer)) -> dict[str, Any]:
        with services.db.engine.connect() as conn:
            batch_row = conn.execute(
                text("SELECT batch_id, exam_id, exam_revision_id, state FROM batches WHERE centre_id = :cid AND batch_id = :bid"),
                {"cid": scope.centre_id, "bid": batch_id},
            ).mappings().first()
            if batch_row is None:
                raise InvalidInputError(f"Batch '{batch_id}' not found")

            script_rows = conn.execute(
                text(
                    "SELECT sr.script_revision_id, sr.script_id, sr.student_ref, sr.document_id, sr.content_sha256, "
                    "sr.page_count, sr.expected_pages, sr.binding_status, sr.blocks_release, sr.state, "
                    "d.original_filename "
                    "FROM script_revisions sr "
                    "JOIN documents d ON d.document_id = sr.document_id "
                    "WHERE sr.centre_id = :cid AND sr.batch_id = :bid AND sr.is_current = TRUE "
                    "ORDER BY sr.script_id"
                ),
                {"cid": scope.centre_id, "bid": batch_id},
            ).mappings().all()

            open_counts_rows = conn.execute(
                text(
                    "SELECT script_revision_id, COUNT(*) AS open_count "
                    "FROM review_items WHERE centre_id = :cid AND batch_id = :bid AND status = 'open' "
                    "GROUP BY script_revision_id"
                ),
                {"cid": scope.centre_id, "bid": batch_id},
            ).mappings().all()
            open_by_srev = {str(r["script_revision_id"]): int(r["open_count"]) for r in open_counts_rows}

            score_rows = conn.execute(
                text(
                    "SELECT score_revision, script_revision_id, total_half_marks, max_half_marks "
                    "FROM score_snapshots WHERE centre_id = :cid AND batch_id = :bid AND is_current = TRUE AND valid = TRUE"
                ),
                {"cid": scope.centre_id, "bid": batch_id},
            ).mappings().all()
            score_by_srev = {str(r["script_revision_id"]): dict(r) for r in score_rows}

            fb_rows = conn.execute(
                text(
                    "SELECT DISTINCT ON (fr.script_revision_id) fr.script_revision_id, fr.feedback_revision_id, fr.score_revision, "
                    "fr.feedback_json, fa.approval_id "
                    "FROM feedback_revisions fr "
                    "LEFT JOIN feedback_approvals fa ON fa.feedback_revision_id = fr.feedback_revision_id AND fa.valid = TRUE "
                    "WHERE fr.centre_id = :cid AND fr.valid = TRUE "
                    "ORDER BY fr.script_revision_id, fr.version DESC"
                ),
                {"cid": scope.centre_id},
            ).mappings().all()
            fb_by_srev = {str(r["script_revision_id"]): dict(r) for r in fb_rows}

            rep_rows = conn.execute(
                text(
                    "SELECT report_revision_id, script_revision_id "
                    "FROM report_revisions WHERE centre_id = :cid AND batch_id = :bid AND is_current = TRUE"
                ),
                {"cid": scope.centre_id, "bid": batch_id},
            ).mappings().all()
            rep_by_srev = {str(r["script_revision_id"]): str(r["report_revision_id"]) for r in rep_rows}

        scripts_out = []
        for sr in script_rows:
            srev = str(sr["script_revision_id"])
            sc = score_by_srev.get(srev)
            fb = fb_by_srev.get(srev)
            scripts_out.append(
                {
                    "script_id": str(sr["script_id"]),
                    "script_revision_id": srev,
                    "batch_id": batch_id,
                    "student_ref": str(sr["student_ref"]),
                    "filename": str(sr["original_filename"]),
                    "sha256": str(sr["content_sha256"]),
                    "page_count": int(sr["page_count"]),
                    "expected_pages": sr["expected_pages"],
                    "binding_status": str(sr["binding_status"]),
                    "blocks_release": bool(sr["blocks_release"]),
                    "state": str(sr["state"]),
                    "open_review_items": open_by_srev.get(srev, 0),
                    "score_revision": str(sc["score_revision"]) if sc else None,
                    "total_half_marks": int(sc["total_half_marks"]) if sc else None,
                    "max_half_marks": int(sc["max_half_marks"]) if sc else None,
                    "feedback_revision_id": str(fb["feedback_revision_id"]) if fb else None,
                    "feedback_approved": bool(fb and fb.get("approval_id")),
                    "latest_report_revision_id": rep_by_srev.get(srev),
                    "released": str(sr["state"]) == "released",
                }
            )
        return {"batch_id": batch_id, "exam_id": str(batch_row["exam_id"]), "scripts": scripts_out}

    @router.get("/v1/batches/{batch_id}/scripts/{script_id}", status_code=200)
    def get_script_detail(batch_id: str, script_id: str, scope: Scope = Depends(_scope_reviewer)) -> dict[str, Any]:
        with services.db.engine.connect() as conn:
            sr = conn.execute(
                text(
                    "SELECT sr.script_revision_id, sr.script_id, sr.student_ref, sr.document_id, sr.binding_status, "
                    "sr.blocks_release, sr.state, sr.page_count, sr.expected_pages, sr.page_qualities_json, b.exam_id "
                    "FROM script_revisions sr "
                    "JOIN batches b ON b.batch_id = sr.batch_id "
                    "WHERE sr.centre_id = :cid AND sr.batch_id = :bid AND sr.script_id = :sid AND sr.is_current = TRUE"
                ),
                {"cid": scope.centre_id, "bid": batch_id, "sid": script_id},
            ).mappings().first()
            if sr is None:
                raise InvalidInputError(f"Script '{script_id}' not found in batch '{batch_id}'")
            srev = str(sr["script_revision_id"])

            page_rows = conn.execute(
                text(
                    "SELECT page_number, page_blob_key, width_px, height_px "
                    "FROM rendered_pages WHERE centre_id = :cid AND document_id = :did ORDER BY page_number"
                ),
                {"cid": scope.centre_id, "did": str(sr["document_id"])},
            ).mappings().all()

            am_row = conn.execute(
                text(
                    "SELECT map_revision_id, version, map_json, evidence_blob_key "
                    "FROM answer_map_revisions WHERE centre_id = :cid AND script_revision_id = :srev AND is_current = TRUE"
                ),
                {"cid": scope.centre_id, "srev": srev},
            ).mappings().first()

            cdrafts = conn.execute(
                text(
                    "SELECT question_id, criterion_id, status, awarded_half_marks, rationale, review_reason "
                    "FROM criterion_drafts WHERE centre_id = :cid AND script_revision_id = :srev"
                ),
                {"cid": scope.centre_id, "srev": srev},
            ).mappings().all()

            cdecisions = conn.execute(
                text(
                    "SELECT DISTINCT ON (criterion_id) question_id, criterion_id, awarded_half_marks, reason "
                    "FROM criterion_decisions WHERE centre_id = :cid AND script_revision_id = :srev "
                    "ORDER BY criterion_id, created_at DESC"
                ),
                {"cid": scope.centre_id, "srev": srev},
            ).mappings().all()

            ritems = conn.execute(
                text(
                    "SELECT review_item_id, question_id, criterion_id, signal_type, severity, status, version, reason, blocks_release "
                    "FROM review_items WHERE centre_id = :cid AND script_revision_id = :srev ORDER BY priority_score DESC"
                ),
                {"cid": scope.centre_id, "srev": srev},
            ).mappings().all()

            sc_row = conn.execute(
                text(
                    "SELECT score_revision, total_half_marks, max_half_marks FROM score_snapshots "
                    "WHERE centre_id = :cid AND script_revision_id = :srev AND is_current = TRUE AND valid = TRUE"
                ),
                {"cid": scope.centre_id, "srev": srev},
            ).mappings().first()

            fb_row = conn.execute(
                text(
                    "SELECT fr.feedback_revision_id, fr.score_revision, fr.feedback_json, fa.approval_id "
                    "FROM feedback_revisions fr "
                    "LEFT JOIN feedback_approvals fa ON fa.feedback_revision_id = fr.feedback_revision_id AND fa.valid = TRUE "
                    "WHERE fr.centre_id = :cid AND fr.script_revision_id = :srev AND fr.valid = TRUE ORDER BY fr.version DESC LIMIT 1"
                ),
                {"cid": scope.centre_id, "srev": srev},
            ).mappings().first()

            rep_row = conn.execute(
                text(
                    "SELECT report_revision_id FROM report_revisions "
                    "WHERE centre_id = :cid AND script_revision_id = :srev AND is_current = TRUE LIMIT 1"
                ),
                {"cid": scope.centre_id, "srev": srev},
            ).mappings().first()

        ev_map: dict[str, Any] = {}
        if am_row and am_row["evidence_blob_key"]:
            raw_ev = services.storage.read_bytes(scope, str(am_row["evidence_blob_key"])).decode("utf-8")
            ev_map = {k: v.to_dict() for k, v in _decode_evidence_jsonl(raw_ev).items()}

        return {
            "script_id": str(sr["script_id"]),
            "script_revision_id": srev,
            "batch_id": batch_id,
            "exam_id": str(sr["exam_id"]),
            "student_ref": str(sr["student_ref"]),
            "binding_status": str(sr["binding_status"]),
            "blocks_release": bool(sr["blocks_release"]),
            "state": str(sr["state"]),
            "page_count": int(sr["page_count"]),
            "expected_pages": sr["expected_pages"],
            "score_revision": str(sc_row["score_revision"]) if sc_row else None,
            "feedback": {
                "feedback_revision_id": str(fb_row["feedback_revision_id"]),
                "score_revision": str(fb_row["score_revision"]),
                "approved": bool(fb_row["approval_id"]),
                "draft": dict(fb_row["feedback_json"]),
            }
            if fb_row
            else None,
            "latest_report_revision_id": str(rep_row["report_revision_id"]) if rep_row else None,
            "pages": [
                {
                    "page_number": int(p["page_number"]),
                    "image_url": f"/v1/blobs/{p['page_blob_key']}",
                    "width_px": int(p["width_px"]),
                    "height_px": int(p["height_px"]),
                }
                for p in page_rows
            ],
            "answer_map": dict(am_row["map_json"]) if am_row else None,
            "evidence_by_question": ev_map,
            "criterion_drafts": [dict(d) for d in cdrafts],
            "criterion_decisions": [dict(d) for d in cdecisions],
            "review_items": [dict(r) for r in ritems],
        }

    @router.post("/v1/scripts/{script_revision_id}/review-items/open", status_code=200)
    def open_or_reuse_review_item(
        script_revision_id: str,
        body: OpenReviewItemBody,
        scope: Scope = Depends(_scope_reviewer),
    ) -> dict[str, Any]:
        crit = body.criterion_id or ""
        with services.db.engine.begin() as conn:
            sr = conn.execute(
                text(
                    "SELECT sr.batch_id, sd.rubric_revision_id "
                    "FROM script_revisions sr "
                    "LEFT JOIN score_drafts sd ON sd.script_revision_id = sr.script_revision_id "
                    "WHERE sr.centre_id = :cid AND sr.script_revision_id = :srev"
                ),
                {"cid": scope.centre_id, "srev": script_revision_id},
            ).mappings().first()
            if sr is None:
                raise InvalidInputError(f"Script revision '{script_revision_id}' not found")

            existing = conn.execute(
                text(
                    "SELECT review_item_id, version, status, reason "
                    "FROM review_items WHERE centre_id = :cid AND script_revision_id = :srev "
                    "AND question_id = :qid AND criterion_id = :crid AND status = 'open' LIMIT 1"
                ),
                {"cid": scope.centre_id, "srev": script_revision_id, "qid": body.question_id, "crid": crit},
            ).mappings().first()
            if existing is not None:
                return {"reused": True, **dict(existing)}

            rid = f"rev_{uuid.uuid4().hex[:14]}"
            reason = body.reason or f"Tutor opened manual edit for {body.question_id}"
            conn.execute(
                text(
                    "INSERT INTO review_items "
                    "(review_item_id, centre_id, batch_id, script_revision_id, rubric_revision_id, "
                    "question_id, criterion_id, signal_type, severity, blocks_release, priority_score, status, version, reason) "
                    "VALUES (:rid, :cid, :bid, :srev, :rrid, :qid, :crid, 'manual_edit', 'medium', FALSE, 50.0, 'open', 1, :rsn) "
                    "ON CONFLICT (centre_id, script_revision_id, question_id, criterion_id, signal_type) "
                    "DO UPDATE SET status = 'open', version = review_items.version + 1, reason = EXCLUDED.reason, updated_at = NOW()"
                ),
                {
                    "rid": rid,
                    "cid": scope.centre_id,
                    "bid": str(sr["batch_id"]),
                    "srev": script_revision_id,
                    "rrid": sr["rubric_revision_id"],
                    "qid": body.question_id,
                    "crid": crit,
                    "rsn": reason,
                },
            )
            row = conn.execute(
                text(
                    "SELECT review_item_id, version, status, reason FROM review_items "
                    "WHERE centre_id = :cid AND script_revision_id = :srev AND question_id = :qid AND criterion_id = :crid AND signal_type = 'manual_edit'"
                ),
                {"cid": scope.centre_id, "srev": script_revision_id, "qid": body.question_id, "crid": crit},
            ).mappings().first()
            return {"reused": False, **dict(row)}

    @router.post("/v1/scripts/{script_revision_id}/answers/remap", status_code=200)
    def remap_answer_region(
        script_revision_id: str,
        body: RemapEvidenceBody,
        scope: Scope = Depends(_scope_reviewer),
    ) -> dict[str, Any]:
        with services.db.engine.begin() as conn:
            am_row = conn.execute(
                text(
                    "SELECT batch_id, script_id, version, map_json, evidence_blob_key "
                    "FROM answer_map_revisions WHERE centre_id = :cid AND script_revision_id = :srev AND is_current = TRUE"
                ),
                {"cid": scope.centre_id, "srev": script_revision_id},
            ).mappings().first()
            if am_row is None:
                raise InvalidInputError(f"Answer map for '{script_revision_id}' not found")

        ans_map = AnswerMap.from_dict(am_row["map_json"])
        from_regs = list(ans_map.mappings.get(body.from_question_id, ()))
        moved = [r for r in from_regs if r.region_id == body.region_id]
        if not moved:
            raise InvalidInputError(f"Region '{body.region_id}' not found in '{body.from_question_id}'")
        new_mappings = dict(ans_map.mappings)
        new_mappings[body.from_question_id] = tuple(r for r in from_regs if r.region_id != body.region_id)
        new_mappings[body.to_question_id] = tuple(list(new_mappings.get(body.to_question_id, ())) + moved)
        new_disp = dict(ans_map.dispositions)
        new_disp[body.from_question_id] = AnswerDisposition.NEEDS_REVIEW
        new_disp[body.to_question_id] = AnswerDisposition.NEEDS_REVIEW
        updated_map = AnswerMap(
            script_id=ans_map.script_id,
            mappings=new_mappings,
            dispositions=new_disp,
            ambiguous_choice_groups=ans_map.ambiguous_choice_groups,
        )
        mrev = save_answer_map_revision(
            services.db,
            scope,
            str(am_row["batch_id"]),
            script_revision_id,
            updated_map,
            evidence_blob_key=am_row["evidence_blob_key"],
        )

        # Invalidate downstream approvals and reopen both affected questions
        with services.db.engine.begin() as conn:
            conn.execute(
                text("UPDATE score_approvals SET valid = FALSE, invalidated_at = NOW() WHERE centre_id = :cid AND script_revision_id = :srev AND valid = TRUE"),
                {"cid": scope.centre_id, "srev": script_revision_id},
            )
            conn.execute(
                text("UPDATE score_snapshots SET valid = FALSE, invalidated_at = NOW() WHERE centre_id = :cid AND script_revision_id = :srev AND valid = TRUE"),
                {"cid": scope.centre_id, "srev": script_revision_id},
            )
            conn.execute(
                text("UPDATE feedback_approvals SET valid = FALSE, invalidated_at = NOW() WHERE centre_id = :cid AND script_revision_id = :srev AND valid = TRUE"),
                {"cid": scope.centre_id, "srev": script_revision_id},
            )
            conn.execute(
                text("UPDATE script_revisions SET state = 'needs_review' WHERE centre_id = :cid AND script_revision_id = :srev"),
                {"cid": scope.centre_id, "srev": script_revision_id},
            )
            for qid in (body.from_question_id, body.to_question_id):
                conn.execute(
                    text(
                        "INSERT INTO review_items "
                        "(review_item_id, centre_id, batch_id, script_revision_id, question_id, criterion_id, "
                        "signal_type, severity, blocks_release, priority_score, status, version, reason) "
                        "VALUES (:rid, :cid, :bid, :srev, :qid, '', 'remap_affected', 'high', FALSE, 120.0, 'open', 1, :rsn) "
                        "ON CONFLICT (centre_id, script_revision_id, question_id, criterion_id, signal_type) "
                        "DO UPDATE SET status = 'open', version = review_items.version + 1, reason = EXCLUDED.reason, updated_at = NOW()"
                    ),
                    {
                        "rid": f"rev_{uuid.uuid4().hex[:14]}",
                        "cid": scope.centre_id,
                        "bid": str(am_row["batch_id"]),
                        "srev": script_revision_id,
                        "qid": qid,
                        "rsn": f"Evidence moved from {body.from_question_id} to {body.to_question_id}",
                    },
                )
        return {"map_revision_id": mrev.map_revision_id, "version": mrev.version, "affected_questions": [body.from_question_id, body.to_question_id]}

    @router.post("/v1/scripts/{script_revision_id}/feedback/generate", status_code=200)
    def generate_script_feedback(script_revision_id: str, scope: Scope = Depends(_scope_reviewer)) -> dict[str, Any]:
        with services.db.engine.connect() as conn:
            ss = conn.execute(
                text(
                    "SELECT ss.score_revision, ss.approval_id, ss.script_revision_id, sr.script_id, ss.rubric_revision_id, "
                    "ss.version, ss.total_half_marks, ss.max_half_marks, ss.question_scores_json, ss.criterion_scores_json, "
                    "ss.approved_by, b.exam_id "
                    "FROM score_snapshots ss "
                    "JOIN script_revisions sr ON sr.script_revision_id = ss.script_revision_id "
                    "JOIN batches b ON b.batch_id = sr.batch_id "
                    "WHERE ss.centre_id = :cid AND ss.script_revision_id = :srev AND ss.is_current = TRUE AND ss.valid = TRUE"
                ),
                {"cid": scope.centre_id, "srev": script_revision_id},
            ).mappings().first()
            if ss is None:
                raise PrerequisiteBlockedError("Score must be approved before generating feedback")

            am = conn.execute(
                text(
                    "SELECT evidence_blob_key FROM answer_map_revisions "
                    "WHERE centre_id = :cid AND script_revision_id = :srev AND is_current = TRUE"
                ),
                {"cid": scope.centre_id, "srev": script_revision_id},
            ).mappings().first()
            rub_row = conn.execute(
                text("SELECT rubric_json FROM rubric_revisions WHERE centre_id = :cid AND rubric_revision_id = :rrid"),
                {"cid": scope.centre_id, "rrid": str(ss["rubric_revision_id"])},
            ).mappings().first()
            exam_row = conn.execute(
                text("SELECT structure_json FROM exam_revisions WHERE centre_id = :cid AND exam_id = :eid ORDER BY revision_number DESC LIMIT 1"),
                {"cid": scope.centre_id, "eid": str(ss["exam_id"])},
            ).mappings().first()
            book_row = conn.execute(
                text("SELECT index_revision_id, document_id, edition, index_hash, page_count, index_json FROM book_index_revisions WHERE centre_id = :cid ORDER BY created_at DESC LIMIT 1"),
                {"cid": scope.centre_id},
            ).mappings().first()

        ev_map = (
            _decode_evidence_jsonl(services.storage.read_bytes(scope, str(am["evidence_blob_key"])).decode("utf-8"))
            if am and am["evidence_blob_key"]
            else {}
        )
        book_idx = (
            IndexRevision.from_dict(
                {
                    **(dict(book_row["index_json"] or {})),
                    "index_revision_id": book_row["index_revision_id"],
                    "document_id": book_row["document_id"],
                    "edition": book_row["edition"],
                    "index_hash": book_row["index_hash"],
                    "page_count": book_row["page_count"],
                }
            )
            if book_row
            else None
        )
        score_obj = ApprovedScore(
            score_revision=str(ss["score_revision"]),
            approval_id=str(ss["approval_id"]),
            script_revision_id=str(ss["script_revision_id"]),
            script_id=str(ss["script_id"]),
            rubric_revision_id=str(ss["rubric_revision_id"]),
            version=int(ss["version"]),
            total_half_marks=int(ss["total_half_marks"]),
            max_half_marks=int(ss["max_half_marks"]),
            question_scores=dict(ss["question_scores_json"]),
            criterion_scores=dict(ss["criterion_scores_json"]),
            approved_by=str(ss["approved_by"]),
        )
        rub_obj = RubricDraft.from_dict(rub_row["rubric_json"]) if rub_row else None
        ex_obj = ExamDraft.from_dict(exam_row["structure_json"]) if exam_row else None

        plan = plan_feedback(score_obj, ev_map, book_idx, rubric=rub_obj, exam=ex_obj)
        draft = render_feedback(plan, services.provider, scope=scope, db=services.db, storage=services.storage, mode=ExecutionMode.DRY_RUN, book_index=book_idx)
        val = validate_feedback(draft, score_obj, book_idx)
        rev = save_feedback_draft_revision(services.db, scope, val)
        return rev.to_dict()

    @router.post("/v1/scripts/{script_revision_id}/feedback/edit", status_code=200)
    def edit_script_feedback(
        script_revision_id: str,
        body: FeedbackEditBody,
        scope: Scope = Depends(_scope_reviewer),
    ) -> dict[str, Any]:
        rev = apply_feedback_edit(
            scope,
            script_revision_id,
            body.feedback_revision_id,
            body.edit,
            scope.actor_id,
            db=services.db,
        )
        return rev.to_dict()

    @router.post("/v1/batches/{batch_id}/reports/assemble", status_code=200)
    def assemble_batch_reports(batch_id: str, scope: Scope = Depends(_scope_releaser)) -> dict[str, Any]:
        with services.db.engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT sr.script_revision_id, sr.script_id, sr.batch_id, sr.student_ref, sr.binding_status, sr.blocks_release, "
                    "ss.score_revision, ss.approval_id, ss.rubric_revision_id, ss.version AS sver, ss.total_half_marks, "
                    "ss.max_half_marks, ss.question_scores_json, ss.criterion_scores_json, ss.approved_by, "
                    "fr.feedback_revision_id, fr.version AS fver, fr.feedback_json "
                    "FROM script_revisions sr "
                    "JOIN score_snapshots ss ON ss.script_revision_id = sr.script_revision_id AND ss.is_current = TRUE AND ss.valid = TRUE "
                    "JOIN feedback_approvals fa ON fa.script_revision_id = sr.script_revision_id AND fa.score_revision = ss.score_revision AND fa.valid = TRUE "
                    "JOIN feedback_revisions fr ON fr.feedback_revision_id = fa.feedback_revision_id AND fr.valid = TRUE "
                    "WHERE sr.centre_id = :cid AND sr.batch_id = :bid AND sr.is_current = TRUE AND sr.blocks_release = FALSE"
                ),
                {"cid": scope.centre_id, "bid": batch_id},
            ).mappings().all()

        assembled: list[dict[str, Any]] = []
        for r in rows:
            score_obj = ApprovedScore(
                score_revision=str(r["score_revision"]),
                approval_id=str(r["approval_id"]),
                script_revision_id=str(r["script_revision_id"]),
                script_id=str(r["script_id"]),
                rubric_revision_id=str(r["rubric_revision_id"]),
                version=int(r["sver"]),
                total_half_marks=int(r["total_half_marks"]),
                max_half_marks=int(r["max_half_marks"]),
                question_scores=dict(r["question_scores_json"]),
                criterion_scores=dict(r["criterion_scores_json"]),
                approved_by=str(r["approved_by"]),
            )
            fb_payload = {
                "feedback_revision_id": str(r["feedback_revision_id"]),
                "valid": True,
                "draft": dict(r["feedback_json"]),
            }
            binding = {
                "script_revision_id": str(r["script_revision_id"]),
                "batch_id": str(r["batch_id"]),
                "student_ref": str(r["student_ref"]),
                "binding_status": str(r["binding_status"]),
                "blocks_release": bool(r["blocks_release"]),
            }
            rep = build_student_report(score_obj, fb_payload, binding, scope=scope, db=services.db)
            assembled.append(rep.to_dict())
        return {"batch_id": batch_id, "reports": assembled}

    @router.post("/v1/batches/{batch_id}/releases/preview", status_code=200)
    def preview_batch_release(
        batch_id: str,
        body: ReleasePreviewBody,
        scope: Scope = Depends(_scope_releaser),
    ) -> dict[str, Any]:
        plan = validate_release(scope, batch_id, body.report_revision_ids, db=services.db, next_test_at=body.next_test_at)
        return plan.to_dict()

    @router.get("/v1/releases", status_code=200)
    def list_releases(scope: Scope = Depends(_scope_reviewer)) -> dict[str, Any]:
        with services.db.engine.connect() as conn:
            rec_rows = conn.execute(
                text(
                    "SELECT release_id, batch_id, request_key, destination, released_by, created_at "
                    "FROM release_receipts WHERE centre_id = :cid ORDER BY created_at DESC"
                ),
                {"cid": scope.centre_id},
            ).mappings().all()
            del_rows = conn.execute(
                text(
                    "SELECT delivery_id, release_id, batch_id, script_revision_id, report_revision_id, recipient_ref, destination, status, snapshot_json "
                    "FROM delivery_records WHERE centre_id = :cid ORDER BY created_at DESC"
                ),
                {"cid": scope.centre_id},
            ).mappings().all()
        return {
            "releases": [
                {
                    **dict(r),
                    "created_at": r["created_at"].isoformat() if r["created_at"] else None,
                }
                for r in rec_rows
            ],
            "deliveries": [dict(d) for d in del_rows],
        }

    @router.post("/v1/deliveries/{delivery_id}/deliver", status_code=200)
    def trigger_delivery(delivery_id: str, destination: str = Query("sandbox"), scope: Scope = Depends(_scope_releaser)) -> dict[str, Any]:
        with services.db.engine.connect() as conn:
            drow = conn.execute(
                text(
                    "SELECT delivery_id, release_id, centre_id, batch_id, script_revision_id, report_revision_id, "
                    "recipient_ref, destination, status, attempt_count, blob_key, external_ref, error_detail "
                    "FROM delivery_records WHERE centre_id = :cid AND delivery_id = :did"
                ),
                {"cid": scope.centre_id, "did": delivery_id},
            ).mappings().first()
            if drow is None:
                raise InvalidInputError(f"Delivery '{delivery_id}' not found")
        res = deliver_report(dict(drow), destination, scope=scope, db=services.db, storage=services.storage)
        return res.to_dict()

    @router.get("/v1/releases/{release_id}/reports/{report_id}/pdf", status_code=200)
    def download_released_report_pdf(
        release_id: str,
        report_id: str,
        scope: Scope = Depends(_scope_any),
    ) -> Response:
        rep_data = get_released_report(scope, release_id, report_id, db=services.db)
        pdf_bytes = render_student_report_pdf(rep_data["report"])
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f'inline; filename="{report_id}.pdf"'},
        )

    @router.post("/v1/releases/{release_id}/reports/{report_id}/amend", status_code=200)
    def post_amend_report(
        release_id: str,
        report_id: str,
        body: AmendReleaseBody,
        scope: Scope = Depends(_scope_releaser),
    ) -> dict[str, Any]:
        rev = amend_release(
            scope,
            {"release_id": release_id, "report_revision_id": report_id},
            {"reason": body.reason, **body.correction},
            db=services.db,
        )
        return rev.to_dict()

    @router.get("/v1/blobs/{blob_key:path}", status_code=200)
    def get_scoped_blob(blob_key: str, scope: Scope = Depends(_scope_reviewer)) -> Response:
        try:
            raw = services.storage.read_bytes(scope, blob_key)
        except Exception as exc:
            raise HTTPException(status_code=404, detail={"code": "blob_not_found", "message": str(exc)}) from exc
        mime, _ = mimetypes.guess_type(blob_key)
        return Response(content=raw, media_type=mime or "application/octet-stream")

    return router
