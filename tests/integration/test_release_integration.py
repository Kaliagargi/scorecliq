"""Integration tests for Stage 10 release, idempotency, delivery reconciliation, amendment, and Design Review Check #10."""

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
    run_release_preview,
    run_release_publish,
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
from scoreclick.pipeline.release import (
    DeliveryRecord,
    amend_release,
    build_student_report,
    deliver_report,
    get_released_report,
)
from scoreclick.pipeline.review_feedback import (
    apply_review_decision,
    approve_feedback,
    lock_reviewed_scores,
    plan_feedback,
    render_feedback,
    save_feedback_draft_revision,
    validate_feedback,
)
from tests.integration.test_answer_mapping_integration import _build_student_80_mark_script
from tests.unit.test_exam_intake import _build_pdf, _sample_80_mark_paper_pages, _sample_key_pages


@unittest.skipUnless(
    os.environ.get("SCORECLICK_TEST_DATABASE_URL"),
    "Set SCORECLICK_TEST_DATABASE_URL to run Stage 10 PostgreSQL release integration tests",
)
class TestReleaseIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.case_dir = Path(self._tmp.name) / "pilot-10"
        (self.case_dir / "inputs").mkdir(parents=True)
        (self.case_dir / "scripts").mkdir(parents=True)
        self.centre_id = f"ctr_{uuid.uuid4().hex[:8]}"
        self.exam_id = f"ex_{uuid.uuid4().hex[:8]}"
        self.batch_id = f"bat_{uuid.uuid4().hex[:8]}"

        _build_pdf(self.case_dir / "inputs" / "paper.pdf", _sample_80_mark_paper_pages())
        _build_pdf(self.case_dir / "inputs" / "key.pdf", _sample_key_pages())
        _build_pdf(
            self.case_dir / "inputs" / "book.pdf",
            [["Chapter 12", "12.1 Ohm Law", "Page 203", "V = I * R"]],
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
            conn.execute(text("DELETE FROM release_amendments WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM delivery_records WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM release_receipts WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM report_revisions WHERE centre_id = :cid"), {"cid": self.centre_id})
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

    def _resolve_script_items(self, exported: list[dict], srev_id: str, decisions_file: Path) -> None:
        decs = []
        for it in exported:
            if it["script_revision_id"] != srev_id:
                continue
            if it["criterion_id"]:
                decs.append(
                    {
                        "review_item_id": it["review_item_id"],
                        "expected_version": it["version"],
                        "decision_type": "mark_update",
                        "question_id": it["question_id"],
                        "criterion_id": it["criterion_id"],
                        "awarded_half_marks": 1 if (it["max_half_marks"] or 0) >= 1 else 0,
                        "reason": "Tutor reviewed ready script",
                    }
                )
            else:
                decs.append(
                    {
                        "review_item_id": it["review_item_id"],
                        "expected_version": it["version"],
                        "decision_type": "dismiss",
                        "reason": "Cleared non-blocker item",
                    }
                )
        decisions_file.write_text(json.dumps(decs, indent=2), encoding="utf-8")
        self.assertEqual(run_review_apply(self.case_dir, decisions_file, env=self.env, tutor="tutor_a")[0], EXIT_OK)

    def test_design_review_check_10_partial_release_idempotency_reconciliation_and_amend(self) -> None:
        self.assertEqual(run_exam_ingest(self.case_dir, env=self.env)[0], EXIT_OK)
        self.assertEqual(run_rubric_draft(self.case_dir, env=self.env)[0], EXIT_OK)
        rev_path = self.case_dir / "rubric-review.json"
        rev_data = json.loads(rev_path.read_text(encoding="utf-8"))
        for item in rev_data["resolved_issues"]:
            item["resolution"] = "accepted"
        rev_path.write_text(json.dumps(rev_data), encoding="utf-8")
        self.assertEqual(run_rubric_approve(self.case_dir, review_path=rev_path, env=self.env)[0], EXIT_OK)
        self.assertEqual(run_book_index(self.case_dir, env=self.env)[0], EXIT_OK)
        self.assertEqual(run_scripts_ingest(self.case_dir, env=self.env)[0], EXIT_OK)
        self.assertEqual(run_answers_map(self.case_dir, env=self.env)[0], EXIT_OK)
        self.assertEqual(run_grade_run(self.case_dir, env=self.env, mode="dry_run")[0], EXIT_OK)
        self.assertEqual(run_grade_verify(self.case_dir, env=self.env, mode="dry_run")[0], EXIT_OK)
        self.assertEqual(run_review_export(self.case_dir, env=self.env)[0], EXIT_OK)

        exported = json.loads(
            (self.case_dir / "out" / "09-tutor-review-and-feedback" / "review_queue_export.json").read_text(encoding="utf-8")
        )
        with self.services.db.engine.connect() as conn:
            scr1_rev = conn.execute(
                text("SELECT script_revision_id FROM script_revisions WHERE centre_id = :cid AND script_id = 'scr_1' AND is_current = TRUE"),
                {"cid": self.centre_id},
            ).scalar_one()
            scr2_rev = conn.execute(
                text("SELECT script_revision_id FROM script_revisions WHERE centre_id = :cid AND script_id = 'scr_2' AND is_current = TRUE"),
                {"cid": self.centre_id},
            ).scalar_one()

        # Resolve scr_1 to ready, and put scr_2 into `request_rescan` (Design Review Check #10!)
        self._resolve_script_items(exported, scr1_rev, self.case_dir / "dec1.json")
        scr2_first_item = next(it for it in exported if it["script_revision_id"] == scr2_rev)
        rescan_dec_path = self.case_dir / "dec_rescan.json"
        rescan_dec_path.write_text(
            json.dumps(
                [
                    {
                        "review_item_id": scr2_first_item["review_item_id"],
                        "expected_version": scr2_first_item["version"],
                        "decision_type": "request_rescan",
                        "reason": "Blurry page 2 awaits rescan",
                    }
                ]
            ),
            encoding="utf-8",
        )
        self.assertEqual(run_review_apply(self.case_dir, rescan_dec_path, env=self.env, tutor="tutor_a")[0], EXIT_OK)

        # Approve scr_1 score & feedback
        ready_scr_path = self.case_dir / "ready-scripts.json"
        ready_scr_path.write_text(json.dumps([scr1_rev]), encoding="utf-8")
        self.assertEqual(run_review_approve(self.case_dir, ready_scr_path, env=self.env, tutor="tutor_a")[0], EXIT_OK)
        self.assertEqual(run_feedback_generate(self.case_dir, env=self.env)[0], EXIT_OK)
        fb_drafts = json.loads(
            (self.case_dir / "out" / "09-tutor-review-and-feedback" / "feedback_drafts.json").read_text(encoding="utf-8")
        )
        fb_sel_path = self.case_dir / "reviewed-feedback.json"
        fb_sel_path.write_text(
            json.dumps(
                [
                    {
                        "script_revision_id": scr1_rev,
                        "score_revision": fb_drafts[0]["score_revision"],
                        "feedback_revision_id": fb_drafts[0]["feedback_revision_id"],
                    }
                ]
            ),
            encoding="utf-8",
        )
        self.assertEqual(run_feedback_approve(self.case_dir, fb_sel_path, env=self.env, tutor="tutor_a")[0], EXIT_OK)

        # Build explicit report_revision_id for scr_1 via build_student_report or CLI triplets
        tutor_scope = scope_actor(
            Actor("tutor_a", (Membership(self.centre_id, Role.TUTOR),)),
            self.centre_id,
            Role.TUTOR,
            action="release",
        )
        ready_reports_path = self.case_dir / "ready-reports.json"
        ready_reports_path.write_text(
            json.dumps(
                [
                    {
                        "script_revision_id": scr1_rev,
                        "score_revision": fb_drafts[0]["score_revision"],
                        "feedback_revision_id": fb_drafts[0]["feedback_revision_id"],
                    }
                ]
            ),
            encoding="utf-8",
        )

        # 1. Release preview shows 1 ready and scr_2 pending (`awaiting_rescan`)
        code_prev, prev_payload = run_release_preview(self.case_dir, ready_reports_path, env=self.env, tutor="tutor_a")
        self.assertEqual(code_prev, EXIT_OK)
        self.assertEqual(prev_payload["status"], "ready_for_release")
        plan_json = json.loads(
            (self.case_dir / "out" / "10-release-and-correction" / "release_plan.json").read_text(encoding="utf-8")
        )
        rep1_id = plan_json["selected_report_ids"][0]
        self.assertEqual(len(plan_json["pending_unselected"]), 1)
        self.assertEqual(plan_json["pending_unselected"][0]["pending_reason"], "awaiting_rescan")

        # Update ready-reports.json to exact report_revision_id list
        ready_reports_path.write_text(json.dumps({"report_revision_ids": [rep1_id]}), encoding="utf-8")

        # 2. First partial release publish -> batch state `partially_released`
        code_pub1, pub1_payload = run_release_publish(
            self.case_dir,
            ready_reports_path,
            env=self.env,
            destination="sandbox",
            request_key="pilot-10-rel-1",
            tutor="tutor_a",
        )
        self.assertEqual(code_pub1, EXIT_OK)
        self.assertEqual(pub1_payload["status"], "partially_released")
        receipt1 = json.loads(
            (self.case_dir / "out" / "10-release-and-correction" / "release_receipt.json").read_text(encoding="utf-8")
        )
        rel1_id = receipt1["release_id"]
        self.assertFalse(receipt1["idempotent_replay"])
        self.assertEqual(receipt1["delivery_results"][0]["status"], "confirmed")

        # 3. Same request_key -> idempotent replay, zero duplicate delivery
        code_rep, rep_payload = run_release_publish(
            self.case_dir,
            ready_reports_path,
            env=self.env,
            destination="sandbox",
            request_key="pilot-10-rel-1",
            tutor="tutor_a",
        )
        self.assertEqual(code_rep, EXIT_OK)
        self.assertEqual(rep_payload["counts"]["idempotent_replay"], 1)

        # 4. New request_key on already-released report is blocked!
        code_dup, _ = run_release_publish(
            self.case_dir,
            ready_reports_path,
            env=self.env,
            destination="sandbox",
            request_key="pilot-10-rel-dup",
            tutor="tutor_a",
        )
        self.assertEqual(code_dup, EXIT_BLOCKED_PREREQUISITE)

        # 5. Scoped report retrieval: intended recipient + tutor allowed, other student denied
        stu1_scope = scope_actor(
            Actor("stu_1", (Membership(self.centre_id, Role.STUDENT),)),
            self.centre_id,
            Role.STUDENT,
        )
        stu2_scope = scope_actor(
            Actor("stu_2", (Membership(self.centre_id, Role.STUDENT),)),
            self.centre_id,
            Role.STUDENT,
        )
        self.assertEqual(
            get_released_report(stu1_scope, rel1_id, rep1_id, db=self.services.db)["report_revision_id"],
            rep1_id,
        )
        with self.assertRaises(Denied):
            get_released_report(stu2_scope, rel1_id, rep1_id, db=self.services.db)

        # 6. Now resolve scr_2 rescan & release ONLY scr_2 -> batch state transitions to `released`!
        with self.services.db.engine.begin() as conn:
            conn.execute(
                text("UPDATE script_revisions SET binding_status = 'valid', blocks_release = FALSE WHERE script_revision_id = :srid"),
                {"srid": scr2_rev},
            )
            conn.execute(
                text(
                    "UPDATE review_items SET status = 'resolved', blocks_release = FALSE, version = version + 1 "
                    "WHERE script_revision_id = :srid AND status = 'open'"
                ),
                {"srid": scr2_rev},
            )
            conn.execute(
                text(
                    "UPDATE criterion_drafts SET status = 'scored', awarded_half_marks = 0, method = 'blank' "
                    "WHERE script_revision_id = :srid AND status != 'scored'"
                ),
                {"srid": scr2_rev},
            )
        lock_reviewed_scores(tutor_scope, [scr2_rev], "tutor_a", db=self.services.db, batch_id=self.batch_id)
        self.assertEqual(run_feedback_generate(self.case_dir, env=self.env)[0], EXIT_OK)
        fb2_drafts = json.loads(
            (self.case_dir / "out" / "09-tutor-review-and-feedback" / "feedback_drafts.json").read_text(encoding="utf-8")
        )
        fb2 = next(f for f in fb2_drafts if f["script_revision_id"] == scr2_rev)
        fb2_sel = self.case_dir / "fb2.json"
        fb2_sel.write_text(
            json.dumps(
                [
                    {
                        "script_revision_id": scr2_rev,
                        "score_revision": fb2["score_revision"],
                        "feedback_revision_id": fb2["feedback_revision_id"],
                    }
                ]
            ),
            encoding="utf-8",
        )
        self.assertEqual(run_feedback_approve(self.case_dir, fb2_sel, env=self.env, tutor="tutor_a")[0], EXIT_OK)
        rep2_sel = self.case_dir / "rep2.json"
        rep2_sel.write_text(
            json.dumps(
                [
                    {
                        "script_revision_id": scr2_rev,
                        "score_revision": fb2["score_revision"],
                        "feedback_revision_id": fb2["feedback_revision_id"],
                    }
                ]
            ),
            encoding="utf-8",
        )
        code_pub2, pub2_payload = run_release_publish(
            self.case_dir,
            rep2_sel,
            env=self.env,
            destination="sandbox",
            request_key="pilot-10-rel-2",
            tutor="tutor_a",
        )
        self.assertEqual(code_pub2, EXIT_OK)
        self.assertEqual(pub2_payload["status"], "released")
        self.assertEqual(pub2_payload["counts"]["released_reports"], 1)  # ONLY scr_2 released in second pass

        # Reuse pilot-10-rel-1 with rep2 selection -> ConflictError!
        code_conflict, _ = run_release_publish(
            self.case_dir,
            rep2_sel,
            env=self.env,
            destination="sandbox",
            request_key="pilot-10-rel-1",
            tutor="tutor_a",
        )
        self.assertEqual(code_conflict, EXIT_BLOCKED_PREREQUISITE)

        # 7. Test uncertain delivery reconciliation via deliver_report
        with self.services.db.engine.begin() as conn:
            del1_id = conn.execute(
                text("SELECT delivery_id FROM delivery_records WHERE release_id = :rel_id AND report_revision_id = :rep_id"),
                {"rel_id": rel1_id, "rep_id": rep1_id},
            ).scalar_one()
            conn.execute(
                text("UPDATE delivery_records SET status = 'uncertain' WHERE delivery_id = :did"),
                {"did": del1_id},
            )
        sent_calls = 0

        def _fake_transport(_rec, _dest):
            nonlocal sent_calls
            sent_calls += 1
            return {"status": "confirmed"}

        rec_res = deliver_report(
            {"delivery_id": del1_id},
            "email_stub",
            scope=tutor_scope,
            db=self.services.db,
            transport=_fake_transport,
            reconciler=lambda _r, _d: {"status": "confirmed", "external_ref": "smtp:msg-confirmed-1"},
        )
        self.assertEqual(rec_res.status, "confirmed")
        self.assertTrue(rec_res.reconciled)
        self.assertEqual(sent_calls, 0)  # Reconciled without re-sending!

        # 8. Test amend_release -> old version preserved, approvals invalidated, requires fresh approval!
        amd = amend_release(
            tutor_scope,
            rep1_id,
            {"reason": "Correcting Q26 arithmetic total after post-release review"},
            db=self.services.db,
        )
        self.assertEqual(amd.new_state, "needs_review")
        self.assertGreater(amd.invalidated_approvals, 0)
        with self.services.db.engine.connect() as conn:
            r1_flags = conn.execute(
                text("SELECT is_amended, is_current FROM report_revisions WHERE report_revision_id = :rrid"),
                {"rrid": rep1_id},
            ).first()
        self.assertEqual((r1_flags[0], r1_flags[1]), (True, False))


if __name__ == "__main__":
    unittest.main()
