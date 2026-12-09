"""Unit tests for Stage 09 feedback planning, rendering, citation checks, and validation."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from scoreclick.core.auth import Scope
from scoreclick.core.domain import Role
from scoreclick.gateway import GatewayPolicy, GatewayResult, RateCard
from scoreclick.pipeline.ocr_routing import AnswerEvidence, EvidenceRegion
from scoreclick.pipeline.review_feedback import (
    ApprovedScore,
    FeedbackDraft,
    FeedbackDraftItem,
    plan_feedback,
    render_feedback,
    validate_feedback,
)
from scoreclick.pipeline.rubric import Criterion, QuestionRubric, RubricDraft
from scoreclick.pipeline.textbook import (
    BookSection,
    IndexRevision,
    PageNumberMapping,
    VerifiedRef,
)


def _sample_book_index(edition: str = "NCERT-2025") -> IndexRevision:
    sec = BookSection(
        section_id="sec_12_1",
        title="12.1 Ohm Law and Resistance",
        chapter_number="12",
        section_number="12.1",
        pdf_page_start=15,
        pdf_page_end=16,
        printed_page_start=203,
        printed_page_end=204,
        page_mappings=(
            PageNumberMapping(15, 203),
            PageNumberMapping(16, 204),
        ),
        content_text=(
            "Ohm's law states that potential difference V across a conductor is directly "
            "proportional to current I at constant temperature: V = I * R. The SI unit of resistance is ohm."
        ),
    )
    return IndexRevision(
        index_revision_id="bidx_1",
        document_id="doc_book",
        edition=edition,
        index_hash="hash_b1",
        page_count=20,
        sections=(sec,),
    )


class TestReviewFeedbackUnit(unittest.TestCase):
    def _approved_score(self) -> ApprovedScore:
        return ApprovedScore(
            score_revision="srev_1_v1",
            approval_id="sapp_1",
            script_revision_id="srev_1",
            script_id="scr_1",
            rubric_revision_id="rr_1",
            version=1,
            total_half_marks=10,
            max_half_marks=14,
            question_scores={
                "Q1": {"question_id": "Q1", "awarded_half_marks": 2, "max_half_marks": 2},
                "Q26": {"question_id": "Q26", "awarded_half_marks": 4, "max_half_marks": 6},
                "Q33": {"question_id": "Q33", "awarded_half_marks": 0, "max_half_marks": 6},
                "Q34": {"question_id": "Q34", "awarded_half_marks": 4, "max_half_marks": 6},
            },
            criterion_scores={
                "Q1.C1": {"criterion_id": "Q1.C1", "question_id": "Q1", "awarded_half_marks": 2, "max_half_marks": 2},
                "Q26.C1": {"criterion_id": "Q26.C1", "question_id": "Q26", "awarded_half_marks": 4, "max_half_marks": 4},
                "Q26.C2": {"criterion_id": "Q26.C2", "question_id": "Q26", "awarded_half_marks": 0, "max_half_marks": 2},
                "Q33.C1": {"criterion_id": "Q33.C1", "question_id": "Q33", "awarded_half_marks": 0, "max_half_marks": 6},
                "Q34.C1": {"criterion_id": "Q34.C1", "question_id": "Q34", "awarded_half_marks": 4, "max_half_marks": 4},
                "Q34.C2": {"criterion_id": "Q34.C2", "question_id": "Q34", "awarded_half_marks": 0, "max_half_marks": 2},
            },
            approved_by="tutor_1",
        )

    def _rubric(self) -> RubricDraft:
        return RubricDraft(
            exam_id="ex_1",
            paper_document_id="doc_p",
            key_document_id="doc_k",
            expected_total_half_marks=14,
            questions=(
                QuestionRubric("Q1", 2, criteria=(Criterion("Q1.C1", "Q1", None, "Option A", 2),)),
                QuestionRubric(
                    "Q26",
                    6,
                    criteria=(
                        Criterion("Q26.C1", "Q26", None, "Ohm law formula V = I * R", 4),
                        Criterion("Q26.C2", "Q26", None, "State SI unit ohm", 2),
                    ),
                ),
                QuestionRubric(
                    "Q33",
                    6,
                    criteria=(Criterion("Q33.C1", "Q33", None, "Potential difference proportional to current", 6),),
                ),
                QuestionRubric(
                    "Q34",
                    6,
                    criteria=(
                        Criterion("Q34.C1", "Q34", None, "Mirror formula step", 4),
                        Criterion("Q34.C2", "Q34", None, "Final focal length unit", 2),
                    ),
                ),
            ),
        )

    def test_plan_render_and_validate_feedback_slip_gap_unreadable_and_citation(self) -> None:
        scores = self._approved_score()
        rubric = self._rubric()
        index = _sample_book_index("NCERT-2025")
        evidence = {
            "Q1": AnswerEvidence("1.0", "scr_1", "a1", "Q1", "mcq", "matched", "Option A", (), ()),
            "Q26": AnswerEvidence("1.0", "scr_1", "a26", "Q26", "numerical", "matched", "V = I * R = 12", (), ()),
            "Q33": AnswerEvidence("1.0", "scr_1", "a33", "Q33", "theory", "matched", "Resistance depends on length", (), ()),
            "Q34": AnswerEvidence(
                "1.0",
                "scr_1",
                "a34",
                "Q34",
                "numerical",
                "needs_review",
                "f = -15.? cm",
                (EvidenceRegion("r34", 1, ((0, 0), (1, 0), (1, 1), (0, 1)), (0, 0, 1, 1), "f = -15.? cm", 0.5, "text"),),
                ("crops/q34.png",),
                ("unclear_symbol",),
            ),
        }

        plan = plan_feedback(scores, evidence, index, rubric=rubric)
        by_q = {it.question_id: it for it in plan.items}
        self.assertNotIn("Q1", by_q)  # full marks -> no deduction item
        self.assertEqual(by_q["Q26"].issue_kind, "slip")
        self.assertEqual(by_q["Q33"].issue_kind, "conceptual_gap")
        self.assertTrue(by_q["Q34"].diagnosis_pending)
        self.assertEqual(by_q["Q34"].issue_kind, "unreadable_pending")
        self.assertIsNone(by_q["Q34"].proposed_citation)

        draft = render_feedback(plan, book_index=index)
        d_by_q = {it.question_id: it for it in draft.items}
        self.assertIsNotNone(d_by_q["Q26"].citation)
        self.assertEqual(d_by_q["Q26"].citation.edition, "NCERT-2025")
        self.assertTrue(d_by_q["Q34"].diagnosis_pending)
        self.assertIsNone(d_by_q["Q34"].citation)

        val = validate_feedback(draft, scores, index=index)
        self.assertTrue(val.valid)
        self.assertEqual(val.issues, ())

    def test_validate_feedback_rejects_changed_marks_unreadable_diagnosis_and_wrong_edition_citation(self) -> None:
        scores = self._approved_score()
        index = _sample_book_index("NCERT-2025")

        bad_draft = FeedbackDraft(
            script_revision_id="srev_1",
            script_id="scr_1",
            score_revision="srev_1_v1",
            total_half_marks=12,  # altered total!
            max_half_marks=14,
            question_marks={"Q1": 2, "Q26": 6, "Q33": 0, "Q34": 4},  # altered Q26!
            summary_note="Bad marks",
            items=(
                FeedbackDraftItem(
                    question_id="Q1",  # full-mark question cannot get deduction diagnosis!
                    issue_kind="slip",
                    diagnosis_pending=False,
                    awarded_half_marks=2,
                    max_half_marks=2,
                    what_student_wrote="Option A",
                    earned_and_lost="Full marks",
                    practical_correction="None",
                ),
                FeedbackDraftItem(
                    question_id="Q34",
                    issue_kind="conceptual_gap",  # diagnosis_pending cannot diagnose or cite!
                    diagnosis_pending=True,
                    awarded_half_marks=4,
                    max_half_marks=6,
                    what_student_wrote="?",
                    earned_and_lost="...",
                    practical_correction="...",
                    citation=VerifiedRef(True, "OTHER-EDITION", "bidx_x", "sec_12_1", "12.1", 15, 203, "Ohm's law"),
                ),
            ),
        )
        val = validate_feedback(bad_draft, scores, index=index)
        self.assertFalse(val.valid)
        self.assertTrue(val.route_to_review)
        codes = {i["code"] for i in val.issues}
        self.assertIn("changed_total_marks", codes)
        self.assertIn("changed_question_marks", codes)
        self.assertIn("unsupported_deduction_diagnosis", codes)
        self.assertIn("diagnosis_on_unreadable_evidence", codes)

    def test_render_feedback_routes_optional_paid_rewrite_through_gateway(self) -> None:
        scores = self._approved_score()
        rubric = self._rubric()
        plan = plan_feedback(scores, {}, None, rubric=rubric)
        policy = GatewayPolicy("run_fb", "ctr_1", 1, 5000, RateCard("rc1", "stub", "gemini-2.5-flash", 100, 200, 0))
        scope = Scope("tutor_1", "ctr_1", Role.TUTOR, Role.TUTOR)

        class _Dummy:
            alias = "stub"

        with patch(
            "scoreclick.pipeline.review_feedback.run_provider_call",
            return_value=GatewayResult(status="succeeded", cache_key="ck", response_payload={"summary_note": "Polished note."}),
        ) as mock_gw:
            draft = render_feedback(
                plan,
                provider=_Dummy(),  # type: ignore[arg-type]
                scope=scope,
                policy=policy,
                db=_Dummy(),  # type: ignore[arg-type]
                storage=_Dummy(),  # type: ignore[arg-type]
                mode="live",  # type: ignore[arg-type]
            )
        mock_gw.assert_called_once()
        self.assertEqual(draft.source_mode, "gateway_rewrite")
        self.assertEqual(draft.summary_note, "Polished note.")
        self.assertEqual(draft.total_half_marks, scores.total_half_marks)


if __name__ == "__main__":
    unittest.main()
