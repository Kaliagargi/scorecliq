"""Unit tests for Stage 10 report assembly and separation of display names."""

from __future__ import annotations

import json
import unittest

from scoreclick.core.errors import InvalidInputError, PrerequisiteBlockedError
from scoreclick.pipeline.release import build_student_report, render_student_report_pdf
from scoreclick.pipeline.review_feedback import ApprovedScore, FeedbackDraft, FeedbackDraftItem, FeedbackRevision


class TestReleaseUnit(unittest.TestCase):
    def _sample_score(self) -> ApprovedScore:
        return ApprovedScore(
            score_revision="srev_1_v1",
            approval_id="sapp_1",
            script_revision_id="srev_1",
            script_id="scr_1",
            rubric_revision_id="rr_1",
            version=1,
            total_half_marks=6,
            max_half_marks=8,
            question_scores={
                "Q1": {"question_id": "Q1", "awarded_half_marks": 2, "max_half_marks": 2},
                "Q26": {"question_id": "Q26", "awarded_half_marks": 4, "max_half_marks": 6},
            },
            criterion_scores={},
            approved_by="tutor_1",
        )

    def _sample_feedback(self, *, total_hm: int = 6) -> FeedbackRevision:
        draft = FeedbackDraft(
            script_revision_id="srev_1",
            script_id="scr_1",
            score_revision="srev_1_v1",
            total_half_marks=total_hm,
            max_half_marks=8,
            question_marks={"Q1": 2, "Q26": 4},
            summary_note="Good effort; check SI units on Q26.",
            items=(
                FeedbackDraftItem(
                    question_id="Q26",
                    issue_kind="slip",
                    diagnosis_pending=False,
                    awarded_half_marks=4,
                    max_half_marks=6,
                    what_student_wrote="V = 6.5",
                    earned_and_lost="Earned 4/6 half-marks",
                    practical_correction="Include unit V.",
                ),
            ),
        )
        return FeedbackRevision(
            feedback_revision_id="frev_1_v1",
            script_revision_id="srev_1",
            score_revision="srev_1_v1",
            version=1,
            valid=True,
            validation_status="valid",
            draft=draft,
        )

    def test_build_student_report_keeps_display_name_separate_and_validates_totals(self) -> None:
        score = self._sample_score()
        fb = self._sample_feedback()
        binding = {
            "script_revision_id": "srev_1",
            "batch_id": "bat_1",
            "student_ref": "stu_anon_01",
            "display_name": "Aarav Sharma",
            "binding_status": "valid",
            "blocks_release": False,
        }
        rep = build_student_report(score, fb, binding)
        self.assertEqual(rep.recipient_ref, "stu_anon_01")
        self.assertEqual(rep.total_half_marks, 6)
        self.assertEqual(rep.max_half_marks, 8)
        payload_json = json.dumps(rep.to_report_payload())
        self.assertNotIn("Aarav Sharma", payload_json)
        self.assertNotIn("stu_anon_01", payload_json)

        with self.assertRaises(InvalidInputError):
            build_student_report(score, self._sample_feedback(total_hm=8), binding)

        with self.assertRaises(PrerequisiteBlockedError):
            build_student_report(
                score,
                fb,
                {**binding, "binding_status": "held_identity_conflict", "blocks_release": True},
            )

    def test_render_student_report_pdf_generates_valid_pdf_without_display_name(self) -> None:
        import tempfile
        from pathlib import Path
        import pypdfium2 as pdfium

        score = self._sample_score()
        fb = self._sample_feedback()
        binding = {
            "script_revision_id": "srev_1",
            "batch_id": "bat_1",
            "student_ref": "stu_anon_01",
            "display_name": "Aarav Sharma",
            "binding_status": "valid",
            "blocks_release": False,
        }
        rep = build_student_report(score, fb, binding)
        with tempfile.TemporaryDirectory() as td:
            out_pdf = Path(td) / "student_report.pdf"
            pdf_bytes = render_student_report_pdf(rep, out_path=out_pdf)
            self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
            self.assertTrue(out_pdf.exists())
            doc = pdfium.PdfDocument(str(out_pdf))
            try:
                extracted = "\n".join(doc[i].get_textpage().get_text_range() for i in range(len(doc)))
            finally:
                doc.close()
            self.assertIn("ScoreClick Student Assessment Report", extracted)
            self.assertIn("Q26", extracted)
            self.assertIn("Include unit V.", extracted)
            self.assertNotIn("Aarav Sharma", extracted)
            self.assertNotIn("stu_anon_01", extracted)


if __name__ == "__main__":
    unittest.main()
