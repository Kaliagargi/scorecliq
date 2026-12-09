"""Integration tests for Stage 09 tutor review & feedback CLI, locking, and Design Review Check #09."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path

from sqlalchemy import text

from scoreclick.cli.main import (
    run_answers_map,
    run_book_index,
    run_exam_ingest,
    run_feedback_approve,
    run_feedback_generate,
    run_grade_run,
    run_grade_verify,
    run_review_apply,
    run_review_approve,
    run_review_export,
    run_rubric_approve,
    run_rubric_draft,
    run_scripts_ingest,
)
from scoreclick.core.auth import Actor, Membership, scope_actor
from scoreclick.core.domain import Role
from scoreclick.core.errors import ConflictError, Denied, EXIT_BLOCKED_PREREQUISITE, EXIT_OK
from scoreclick.core.services import open_services
from scoreclick.core.settings import load_settings
from scoreclick.pipeline.review_feedback import (
    apply_feedback_edit,
    apply_review_decision,
    approve_feedback,
)
from tests.integration.test_answer_mapping_integration import _build_student_80_mark_script
from tests.unit.test_exam_intake import _build_pdf, _sample_80_mark_paper_pages, _sample_key_pages


@unittest.skipUnless(
    os.environ.get("SCORECLICK_TEST_DATABASE_URL"),
    "Set SCORECLICK_TEST_DATABASE_URL to run Stage 09 PostgreSQL review/feedback integration tests",
)
class TestReviewFeedbackIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.case_dir = Path(self._tmp.name) / "pilot-09"
        (self.case_dir / "inputs").mkdir(parents=True)
        (self.case_dir / "scripts").mkdir(parents=True)
        self.centre_id = f"ctr_{uuid.uuid4().hex[:8]}"
        self.exam_id = f"ex_{uuid.uuid4().hex[:8]}"
        self.batch_id = f"bat_{uuid.uuid4().hex[:8]}"

        _build_pdf(self.case_dir / "inputs" / "paper.pdf", _sample_80_mark_paper_pages())
        _build_pdf(self.case_dir / "inputs" / "key.pdf", _sample_key_pages())
        _build_pdf(
            self.case_dir / "inputs" / "book.pdf",
            [
                [
                    "Chapter 12 Electricity",
                    "12.1 Ohm Law and Resistance",
                    "Page 203",
                    "Ohm's law states V = I * R and SI unit of resistance is ohm.",
                ]
            ],
        )
        _build_student_80_mark_script(self.case_dir / "scripts" / "stu_1.pdf")
        _build_pdf(
            self.case_dir / "scripts" / "stu_2.pdf",
            [["Q1. Option B", "Q17A. V = I * R"], ["Q35. Diagram"]],
        )

        (self.case_dir / "case.json").write_text(
            json.dumps(
                {
                    "centre_id": self.centre_id,
                    "exam_id": self.exam_id,
                    "batch_id": self.batch_id,
                    "paper_pdf": "inputs/paper.pdf",
                    "key_pdf": "inputs/key.pdf",
                    "textbook_pdf": "inputs/book.pdf",
                    "edition": "NCERT-2025",
                    "timezone": "Asia/Kolkata",
                    "next_test_at": "2026-12-20T10:00:00+05:30",
                    "scripts_manifest": "scripts.csv",
                }
            ),
            encoding="utf-8",
        )
        (self.case_dir / "roster.json").write_text(json.dumps(["stu_1", "stu_2"]), encoding="utf-8")
        (self.case_dir / "scripts.csv").write_text(
            "script_id,student_ref,relative_pdf_path,expected_pages\n"
            "scr_1,stu_1,scripts/stu_1.pdf,2\n"
            "scr_2,stu_2,scripts/stu_2.pdf,2\n",
            encoding="utf-8",
        )
        self.env = {
            "SCORECLICK_DEPLOYMENT_MODE": "local",
            "SCORECLICK_DATABASE_URL": os.environ["SCORECLICK_TEST_DATABASE_URL"],
            "SCORECLICK_BLOB_ROOT": str(self.case_dir / "blobs"),
            "SCORECLICK_PROVIDER_ALIAS": "stub",
        }
        self.services = open_services(load_settings(self.env))
        self.services.db.apply_bootstrap_migration()

    def tearDown(self) -> None:
        with self.services.db.engine.begin() as conn:
            conn.execute(text("DELETE FROM audit_entries WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM feedback_approvals WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM feedback_revisions WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM criterion_decisions WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM score_snapshots WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM score_approvals WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM review_decisions WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM run_usage_telemetry WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM second_read_records WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM review_items WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM score_drafts WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM criterion_drafts WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM question_evaluations WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM answer_map_revisions WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM ocr_checkpoints WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM script_revisions WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM batches WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM book_sections WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM book_index_revisions WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM rubric_revisions WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM exam_revisions WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM rendered_pages WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM documents WHERE centre_id = :cid"), {"cid": self.centre_id})
        self.services.close()
        self._tmp.cleanup()

    def test_design_review_check_09_and_full_cli_flow(self) -> None:
        self.assertEqual(run_exam_ingest(self.case_dir, env=self.env)[0], EXIT_OK)
        self.assertEqual(run_rubric_draft(self.case_dir, env=self.env)[0], EXIT_OK)
        review_path = self.case_dir / "rubric-review.json"
        rev_data = json.loads(review_path.read_text(encoding="utf-8"))
        for item in rev_data["resolved_issues"]:
            item["resolution"] = "accepted"
        review_path.write_text(json.dumps(rev_data), encoding="utf-8")
        self.assertEqual(run_rubric_approve(self.case_dir, review_path=review_path, env=self.env)[0], EXIT_OK)
        self.assertEqual(run_book_index(self.case_dir, env=self.env)[0], EXIT_OK)
        self.assertEqual(run_scripts_ingest(self.case_dir, env=self.env)[0], EXIT_OK)
        self.assertEqual(run_answers_map(self.case_dir, env=self.env)[0], EXIT_OK)
        self.assertEqual(run_grade_run(self.case_dir, env=self.env, mode="dry_run")[0], EXIT_OK)
        self.assertEqual(run_grade_verify(self.case_dir, env=self.env, mode="dry_run")[0], EXIT_OK)

        # 1. review export -> exports queue strictly for this centre/batch
        self.assertEqual(run_review_export(self.case_dir, env=self.env)[0], EXIT_OK)
        exported = json.loads(
            (self.case_dir / "out" / "09-tutor-review-and-feedback" / "review_queue_export.json").read_text(encoding="utf-8")
        )
        self.assertGreater(len(exported), 0)

        with self.services.db.engine.connect() as conn:
            scr1_rev = conn.execute(
                text(
                    "SELECT script_revision_id FROM script_revisions "
                    "WHERE centre_id = :cid AND script_id = 'scr_1' AND is_current = TRUE"
                ),
                {"cid": self.centre_id},
            ).scalar_one()
            scr2_rev = conn.execute(
                text(
                    "SELECT script_revision_id, state FROM script_revisions "
                    "WHERE centre_id = :cid AND script_id = 'scr_2' AND is_current = TRUE"
                ),
                {"cid": self.centre_id},
            ).first()
        self.assertIsNotNone(scr2_rev)
        scr2_rev_id = str(scr2_rev[0])

        # Resolve ALL review items on scr_1 ONLY (leave scr_2 unresolved/pending)
        scr1_items = [it for it in exported if it["script_revision_id"] == scr1_rev]
        self.assertGreater(len(scr1_items), 0)
        decisions_list = []
        target_mark_item = None
        for it in scr1_items:
            if it["criterion_id"]:
                if target_mark_item is None:
                    target_mark_item = it
                decisions_list.append(
                    {
                        "review_item_id": it["review_item_id"],
                        "expected_version": it["version"],
                        "decision_type": "mark_update",
                        "question_id": it["question_id"],
                        "criterion_id": it["criterion_id"],
                        "awarded_half_marks": 1 if it["max_half_marks"] and it["max_half_marks"] >= 1 else 0,
                        "reason": "Reviewed handwritten step",
                    }
                )
            else:
                decisions_list.append(
                    {
                        "review_item_id": it["review_item_id"],
                        "expected_version": it["version"],
                        "decision_type": "dismiss",
                        "reason": "Verified no extra blocker",
                    }
                )
        decisions_path = self.case_dir / "review-decisions.json"
        decisions_path.write_text(json.dumps(decisions_list, indent=2), encoding="utf-8")
        self.assertEqual(run_review_apply(self.case_dir, decisions_path, env=self.env, tutor="tutor_a")[0], EXIT_OK)

        # Stale edit rejected (ConflictError) when reusing expected_version=1
        tutor_scope = scope_actor(
            Actor("tutor_a", (Membership(self.centre_id, Role.TUTOR),)),
            self.centre_id,
            Role.TUTOR,
            action="approve",
        )
        reviewer_scope = scope_actor(
            Actor("rev_1", (Membership(self.centre_id, Role.REVIEWER),)),
            self.centre_id,
            Role.REVIEWER,
        )
        if target_mark_item is not None:
            with self.assertRaises(ConflictError):
                apply_review_decision(
                    tutor_scope,
                    {
                        "review_item_id": target_mark_item["review_item_id"],
                        "decision_type": "mark_update",
                        "criterion_id": target_mark_item["criterion_id"],
                        "awarded_half_marks": 0,
                        "reason": "Stale edit attempt",
                    },
                    expected_version=1,
                    db=self.services.db,
                )

        # Role enforcement: reviewer cannot lock/approve scores
        sel_path = self.case_dir / "ready-scripts.json"
        sel_path.write_text(json.dumps({"script_revision_ids": [scr1_rev]}), encoding="utf-8")
        code_rev, _ = run_review_approve(self.case_dir, sel_path, env=self.env, tutor="rev_1", role="reviewer")
        self.assertEqual(code_rev, EXIT_BLOCKED_PREREQUISITE)

        # Tutor approves ONLY scr_1; verify scr_2 retains pending state (needs_review)
        self.assertEqual(run_review_approve(self.case_dir, sel_path, env=self.env, tutor="tutor_a")[0], EXIT_OK)
        approved_payload = json.loads(
            (self.case_dir / "out" / "09-tutor-review-and-feedback" / "approved_scores.json").read_text(encoding="utf-8")
        )
        score_rev_1 = approved_payload["approved_scores"][0]["score_revision"]

        with self.services.db.engine.connect() as conn:
            scr2_state_after = conn.execute(
                text("SELECT state FROM script_revisions WHERE script_revision_id = :srid"),
                {"srid": scr2_rev_id},
            ).scalar_one()
        self.assertEqual(scr2_state_after, "needs_review")

        # 2. Generate template feedback, then edit it cleanly (Design Review Check #09)
        self.assertEqual(run_feedback_generate(self.case_dir, env=self.env)[0], EXIT_OK)
        fb_drafts = json.loads(
            (self.case_dir / "out" / "09-tutor-review-and-feedback" / "feedback_drafts.json").read_text(encoding="utf-8")
        )
        frev_v1 = fb_drafts[0]["feedback_revision_id"]
        edited_fb = apply_feedback_edit(
            tutor_scope,
            scr1_rev,
            frev_v1,
            {"summary_note": "Clarified half-mark deduction for unit omission."},
            "tutor_a",
            db=self.services.db,
        )
        self.assertEqual(edited_fb.version, 2)

        # Stale feedback v1 cannot be approved
        with self.assertRaises(ConflictError):
            approve_feedback(tutor_scope, scr1_rev, score_rev_1, frev_v1, "tutor_a", db=self.services.db)

        # Reviewer cannot approve feedback
        fb_sel_path = self.case_dir / "reviewed-feedback.json"
        fb_sel_path.write_text(
            json.dumps(
                [
                    {
                        "script_revision_id": scr1_rev,
                        "score_revision": score_rev_1,
                        "feedback_revision_id": edited_fb.feedback_revision_id,
                    }
                ]
            ),
            encoding="utf-8",
        )
        self.assertEqual(
            run_feedback_approve(self.case_dir, fb_sel_path, env=self.env, tutor="rev_1", role="reviewer")[0],
            EXIT_BLOCKED_PREREQUISITE,
        )

        # Tutor approves exact score_rev_1 + edited_fb v2
        self.assertEqual(run_feedback_approve(self.case_dir, fb_sel_path, env=self.env, tutor="tutor_a")[0], EXIT_OK)
        fb_app_json = json.loads(
            (self.case_dir / "out" / "09-tutor-review-and-feedback" / "feedback_approvals.json").read_text(encoding="utf-8")
        )
        self.assertEqual(fb_app_json[0]["score_revision"], score_rev_1)
        self.assertEqual(fb_app_json[0]["feedback_revision_id"], edited_fb.feedback_revision_id)

        # 3. Design Review Check #09: Now change a mark -> invalidates score & feedback approvals!
        self.assertIsNotNone(target_mark_item)
        mark_rev_2 = apply_review_decision(
            tutor_scope,
            {
                "review_item_id": target_mark_item["review_item_id"],
                "decision_type": "mark_update",
                "question_id": target_mark_item["question_id"],
                "criterion_id": target_mark_item["criterion_id"],
                "awarded_half_marks": 0,
                "reason": "Post-approval mark correction per Design Review Check #09",
            },
            expected_version=2,
            db=self.services.db,
        )
        self.assertGreater(mark_rev_2.invalidated_approvals, 0)

        # Old feedback approval & old score approval are invalidated; script reverted to needs_review;
        # stale feedback approval with old score_rev_1 is rejected!
        with self.services.db.engine.connect() as conn:
            valid_sa = conn.execute(
                text("SELECT COUNT(*) FROM score_approvals WHERE centre_id = :cid AND script_revision_id = :srid AND valid = TRUE"),
                {"cid": self.centre_id, "srid": scr1_rev},
            ).scalar_one()
            valid_fa = conn.execute(
                text("SELECT COUNT(*) FROM feedback_approvals WHERE centre_id = :cid AND script_revision_id = :srid AND valid = TRUE"),
                {"cid": self.centre_id, "srid": scr1_rev},
            ).scalar_one()
            scr1_state = conn.execute(
                text("SELECT state FROM script_revisions WHERE script_revision_id = :srid"),
                {"srid": scr1_rev},
            ).scalar_one()
        self.assertEqual(valid_sa, 0)
        self.assertEqual(valid_fa, 0)
        self.assertEqual(scr1_state, "needs_review")

        with self.assertRaises(ConflictError):
            approve_feedback(
                tutor_scope,
                scr1_rev,
                score_rev_1,
                edited_fb.feedback_revision_id,
                "tutor_a",
                db=self.services.db,
            )

        # Fresh score approval -> regenerated feedback -> fresh feedback approval succeeds!
        self.assertEqual(run_review_approve(self.case_dir, sel_path, env=self.env, tutor="tutor_a")[0], EXIT_OK)
        new_score_rev = json.loads(
            (self.case_dir / "out" / "09-tutor-review-and-feedback" / "approved_scores.json").read_text(encoding="utf-8")
        )["approved_scores"][0]["score_revision"]
        self.assertNotEqual(new_score_rev, score_rev_1)
        self.assertEqual(run_feedback_generate(self.case_dir, env=self.env)[0], EXIT_OK)
        new_fb_rev = json.loads(
            (self.case_dir / "out" / "09-tutor-review-and-feedback" / "feedback_drafts.json").read_text(encoding="utf-8")
        )[0]["feedback_revision_id"]
        fb_sel_path.write_text(
            json.dumps(
                [
                    {
                        "script_revision_id": scr1_rev,
                        "score_revision": new_score_rev,
                        "feedback_revision_id": new_fb_rev,
                    }
                ]
            ),
            encoding="utf-8",
        )
        self.assertEqual(run_feedback_approve(self.case_dir, fb_sel_path, env=self.env, tutor="tutor_a")[0], EXIT_OK)


if __name__ == "__main__":
    unittest.main()
