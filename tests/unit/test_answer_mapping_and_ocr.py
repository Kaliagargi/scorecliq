"""Unit tests for Stage 06 answer mapping, PaddleOCR checkpointing, and Gemini routing."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from scoreclick.core.auth import Actor, Membership, scope_actor
from scoreclick.core.domain import AnswerDisposition, Role
from scoreclick.gateway import GatewayPolicy, RateCard
from scoreclick.pipeline.answer_mapping import (
    assemble_answer_regions,
    detect_answer_regions,
    finalize_answer_map_dispositions,
    propose_question_matches,
    resolve_blank_status,
)
from scoreclick.pipeline.exam_intake import ExamDraft, QuestionItem, RenderProfile, register_document, render_pages
from scoreclick.pipeline.ocr_routing import (
    GeminiBatchLimits,
    OcrLine,
    build_answer_evidence_json,
    build_gemini_batches,
    route_answer_evidence,
    run_paddleocr_page,
    validate_gemini_results,
)
from scoreclick.pipeline.rubric import Criterion
from scoreclick.pipeline.script_intake import PageQuality, ScriptInput, ScriptPages
from scoreclick.storage.blobs import PrivateBlobStorage


def _build_multi_page_answer_pdf(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=A4)
    _, height = A4
    c.drawString(50, height - 60, "Q1. (A)")
    c.drawString(50, height - 90, "Q2. Potential difference is directly proportional to current.")
    c.drawString(50, height - 115, "Continued explanation of resistance and temperature.")
    c.showPage()
    c.drawString(50, height - 60, "Continuation of Q2: V = I * R so R = 5 ohm.")
    c.drawString(50, height - 90, "Q3. 2H2 + O2 -> 2H2O")
    c.drawString(50, height - 120, "Q4. Draw labelled diagram of nephron")
    c.rect(80, height - 360, 220, 140)
    c.showPage()
    c.save()


class _CountingOcrBackend:
    ocr_version = "paddleocr-test-v1"

    def __init__(self) -> None:
        self.calls = 0

    def recognize_page(self, _image_bytes: bytes, page) -> list[OcrLine]:
        self.calls += 1
        return [
            OcrLine(
                page_number=page.page_number,
                text=ln.text,
                confidence=0.92,
                polygon=(
                    (ln.bbox[0], ln.bbox[1]),
                    (ln.bbox[2], ln.bbox[1]),
                    (ln.bbox[2], ln.bbox[3]),
                    (ln.bbox[0], ln.bbox[3]),
                ),
                bbox=ln.bbox,
            )
            for ln in page.lines
        ]


class TestAnswerMappingAndOcrUnit(unittest.TestCase):
    def setUp(self) -> None:
        self.scope = scope_actor(
            Actor("op_1", (Membership("ctr_1", Role.OPERATOR),)),
            "ctr_1",
            Role.OPERATOR,
        )
        self.exam = ExamDraft(
            exam_id="ex_6",
            paper_document_id="doc_p",
            advertised_total_half_marks=20,
            questions=(
                QuestionItem("Q1", "Q1", "Choose the correct option: (A) Volt (B) Ohm", 2),
                QuestionItem("Q2", "Q2", "State Ohm law and explain resistance.", 4),
                QuestionItem("Q3", "Q3", "Write balanced chemical equation for water formation.", 4),
                QuestionItem("Q4", "Q4", "Draw labelled diagram of nephron.", 6),
                QuestionItem("Q5", "Q5", "Unattempted short question.", 4),
            ),
        )

    def test_ocr_checkpoint_mapping_continuations_and_blank_safety(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf_path = root / "s1.pdf"
            _build_multi_page_answer_pdf(pdf_path)
            storage = PrivateBlobStorage.open(root / "blobs")
            doc = register_document(self.scope, pdf_path, "script", storage=storage)
            profile = RenderProfile()
            pages = render_pages(doc, profile, scope=self.scope, storage=storage)
            sp = ScriptPages(
                script_input=ScriptInput("scr_1", "stu_1", "s1.pdf", pdf_path),
                document=doc,
                pages=pages.pages,
            )

            backend = _CountingOcrBackend()
            ocrs_first = [
                run_paddleocr_page(pg, profile, scope=self.scope, storage=storage, ocr_backend=backend, content_sha256=doc.sha256)
                for pg in sp.pages
            ]
            self.assertEqual(backend.calls, 2)
            self.assertFalse(ocrs_first[0].reused_checkpoint)

            # Second pass resumes from persisted checkpoints
            ocrs_second = [
                run_paddleocr_page(pg, profile, scope=self.scope, storage=storage, ocr_backend=backend, content_sha256=doc.sha256)
                for pg in sp.pages
            ]
            self.assertEqual(backend.calls, 2)
            self.assertTrue(all(po.reused_checkpoint for po in ocrs_second))

            regions = detect_answer_regions(sp, page_ocrs=ocrs_first, scope=self.scope, storage=storage)
            cands = propose_question_matches(regions, self.exam)
            ans_map = assemble_answer_regions(cands, self.exam, script_id="scr_1")

            # Verify no double-counting of regions
            all_mapped_ids = [r.region_id for ma in ans_map.answers_by_question.values() for r in ma.regions]
            self.assertEqual(len(all_mapped_ids), len(set(all_mapped_ids)))

            # Verify Q2 joined continuation across page 1 and page 2
            q2_pages = {r.page_number for r in ans_map.answers_by_question["Q2"].regions}
            self.assertEqual(q2_pages, {1, 2})

            # Clean page quality -> Q5 is confirmed_blank; unreadable page -> needs_review
            clean_pq = {
                1: PageQuality(1, "h1", False, False, False, False, False, ()),
                2: PageQuality(2, "h2", False, False, False, False, False, ()),
            }
            final_map = finalize_answer_map_dispositions(ans_map, self.exam, clean_pq)
            self.assertEqual(final_map.dispositions["Q5"], AnswerDisposition.CONFIRMED_BLANK)
            self.assertEqual(final_map.dispositions["Q2"], AnswerDisposition.MATCHED)

            bad_pq = {
                1: PageQuality(1, "h1", True, False, False, False, False, ("unreadable",)),
                2: PageQuality(2, "h2", False, False, False, False, False, ()),
            }
            self.assertEqual(
                resolve_blank_status(self.exam.questions[4], ans_map, bad_pq),
                AnswerDisposition.NEEDS_REVIEW,
            )

    def test_routing_batching_isolation_and_gemini_result_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf_path = root / "s1.pdf"
            _build_multi_page_answer_pdf(pdf_path)
            storage = PrivateBlobStorage.open(root / "blobs")
            doc = register_document(self.scope, pdf_path, "script", storage=storage)
            profile = RenderProfile()
            pages = render_pages(doc, profile, scope=self.scope, storage=storage)
            sp = ScriptPages(
                script_input=ScriptInput("scr_1", "stu_1", "s1.pdf", pdf_path),
                document=doc,
                pages=pages.pages,
            )
            backend = _CountingOcrBackend()
            ocrs = [
                run_paddleocr_page(pg, profile, scope=self.scope, storage=storage, ocr_backend=backend)
                for pg in sp.pages
            ]
            regions = detect_answer_regions(sp, page_ocrs=ocrs, scope=self.scope, storage=storage)
            ans_map = finalize_answer_map_dispositions(
                assemble_answer_regions(propose_question_matches(regions, self.exam), self.exam, script_id="scr_1"),
                self.exam,
                {1: PageQuality(1, "h1", False, False, False, False, False, ()), 2: PageQuality(2, "h2", False, False, False, False, False, ())},
            )
            evidence = build_answer_evidence_json(ans_map, ocrs, script_ref="scr_1", exam=self.exam)
            ev_by_q = {e.question_id: e for e in evidence}

            criteria_map = {
                "Q1": [Criterion("Q1.C1", "Q1", None, "Option A", 2, accepted_phrases=("A",))],
                "Q2": [
                    Criterion(
                        "Q2.C1",
                        "Q2",
                        None,
                        "State Ohm law",
                        4,
                        accepted_phrases=("ohm", "proportional", "temperature"),
                        required_relationships=("V directly proportional to I at constant T",),
                    )
                ],
                "Q3": [Criterion("Q3.C1", "Q3", None, "Balanced H2 + O2 equation", 4)],
                "Q4": [Criterion("Q4.C1", "Q4", None, "Nephron diagram labels", 6)],
                "Q5": [Criterion("Q5.C1", "Q5", None, "Short answer", 4)],
            }
            routed = []
            for qid, crits in criteria_map.items():
                dec = route_answer_evidence(ev_by_q[qid], crits)
                routed.append((ev_by_q[qid], dec, crits))

            routes_by_q = {ev.question_id: dec.primary_route for ev, dec, _ in routed}
            self.assertEqual(routes_by_q["Q1"], "local")
            self.assertEqual(routes_by_q["Q2"], "gemini_text")
            self.assertEqual(routes_by_q["Q3"], "gemini_vision")
            self.assertEqual(routes_by_q["Q4"], "gemini_vision")
            self.assertEqual(routes_by_q["Q5"], "local")

            policy = GatewayPolicy(
                run_id="run_g_plan",
                centre_id="ctr_1",
                max_paid_calls=10,
                max_cost_micro_usd=100_000,
                rate_card=RateCard("rc1", "gemini", "gemini-2.5-flash", 100, 400, 250),
            )
            plan = build_gemini_batches(
                routed,
                GeminiBatchLimits(),
                policy=policy,
                scope=self.scope,
                storage=storage,
                rubric_revision="rub_v1",
            )
            self.assertEqual(plan.local_item_count, 2)
            self.assertGreaterEqual(plan.text_request_count, 1)
            self.assertGreaterEqual(plan.vision_request_count, 1)

            # Verify rubric-blind vision transcription batch omits rubric_revision and student identity
            blind_batches = [b for b in plan.batches if b.rubric_blind]
            self.assertEqual(len(blind_batches), 1)
            self.assertIsNone(blind_batches[0].provider_request.rubric_revision)
            self.assertNotIn("stu_1", json.dumps(blind_batches[0].provider_request.payload))

            # Validate Gemini grading reply checking bounds, duplicate IDs, and unsupported region refs
            text_batch = next(b for b in plan.batches if b.task_kind == "gemini_text_grading")
            q2_item = text_batch.items[0]
            valid_rid = q2_item.allowed_region_ids[0]
            all_crit_by_id = {c.criterion_id: c for cs in criteria_map.values() for c in cs}

            bad_and_good = {
                "results": [
                    {
                        "answer_id": q2_item.answer_id,
                        "criterion_id": "Q2.C1",
                        "awarded_half_marks": 4,
                        "evidence_region_ids": [valid_rid],
                        "rationale": "Clear Ohm law statement",
                    },
                    # Duplicate ID rejected
                    {
                        "answer_id": q2_item.answer_id,
                        "criterion_id": "Q2.C1",
                        "awarded_half_marks": 2,
                        "evidence_region_ids": [valid_rid],
                    },
                    # Unknown ID rejected
                    {
                        "answer_id": "ans_unknown",
                        "criterion_id": "Q99.C1",
                        "awarded_half_marks": 2,
                        "evidence_region_ids": [],
                    },
                ]
            }
            validated = validate_gemini_results(text_batch, bad_and_good, criteria_by_id=all_crit_by_id)
            self.assertEqual(len(validated.accepted), 1)
            self.assertEqual(validated.totals_by_answer[q2_item.answer_id], 4)
            self.assertEqual(len(validated.rejected_reasons), 2)

            # Out-of-bounds or fabricated region ref moves item to pending
            invalid_resp = {
                "results": [
                    {
                        "answer_id": q2_item.answer_id,
                        "criterion_id": "Q2.C1",
                        "awarded_half_marks": 99,
                        "evidence_region_ids": [valid_rid],
                    }
                ]
            }
            validated_bad = validate_gemini_results(text_batch, invalid_resp, criteria_by_id=all_crit_by_id)
            self.assertEqual(len(validated_bad.accepted), 0)
            self.assertEqual(len(validated_bad.pending), 1)
            self.assertEqual(validated_bad.totals_by_answer[q2_item.answer_id], 0)


if __name__ == "__main__":
    unittest.main()
