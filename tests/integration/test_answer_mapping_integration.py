"""Integration tests for Stage 06 CLI mapping, PaddleOCR checkpoints, and Design Review Check #06."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from sqlalchemy import text

from scoreclick.cli.main import (
    run_answers_map,
    run_budget_plan,
    run_exam_ingest,
    run_rubric_approve,
    run_rubric_draft,
    run_scripts_ingest,
)
from scoreclick.core.auth import Actor, Membership, scope_actor
from scoreclick.core.domain import Role
from scoreclick.core.errors import EXIT_OK
from scoreclick.core.services import open_services
from scoreclick.core.settings import load_settings
from scoreclick.pipeline.answer_mapping import AnswerMap, MapRevision, MappingEdit, apply_mapping_override
from scoreclick.pipeline.exam_intake import ExamDraft
from tests.unit.test_exam_intake import _build_pdf, _sample_80_mark_paper_pages, _sample_key_pages


def _build_student_80_mark_script(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=A4)
    _, height = A4
    c.drawString(50, height - 50, "Q1. Option A")
    c.drawString(50, height - 75, "Q12. Respiration takes place in mitochondria.")
    c.drawString(50, height - 100, "Continuation line actually answering Q13A: V = I * R")
    c.drawString(50, height - 125, "Q17A. V is proportional to I; unit is ohm.")
    c.showPage()
    c.drawString(50, height - 50, "Q35. Labelled diagram of nephron")
    c.rect(70, height - 300, 200, 130)
    c.showPage()
    c.save()


@unittest.skipUnless(
    os.environ.get("SCORECLICK_TEST_DATABASE_URL"),
    "Set SCORECLICK_TEST_DATABASE_URL to run Stage 06 PostgreSQL answer mapping integration tests",
)
class TestAnswerMappingIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.case_dir = Path(self._tmp.name) / "pilot-06"
        (self.case_dir / "inputs").mkdir(parents=True)
        (self.case_dir / "scripts").mkdir(parents=True)
        self.centre_id = f"ctr_{uuid.uuid4().hex[:8]}"
        self.exam_id = f"ex_{uuid.uuid4().hex[:8]}"
        self.batch_id = f"bat_{uuid.uuid4().hex[:8]}"

        _build_pdf(self.case_dir / "inputs" / "paper.pdf", _sample_80_mark_paper_pages())
        _build_pdf(self.case_dir / "inputs" / "key.pdf", _sample_key_pages())
        _build_student_80_mark_script(self.case_dir / "scripts" / "stu_1.pdf")

        (self.case_dir / "case.json").write_text(
            json.dumps(
                {
                    "centre_id": self.centre_id,
                    "exam_id": self.exam_id,
                    "batch_id": self.batch_id,
                    "paper_pdf": "inputs/paper.pdf",
                    "key_pdf": "inputs/key.pdf",
                    "textbook_pdf": "inputs/paper.pdf",
                    "edition": "NCERT-2025",
                    "timezone": "Asia/Kolkata",
                    "next_test_at": "2026-12-20T10:00:00+05:30",
                    "scripts_manifest": "scripts.csv",
                }
            ),
            encoding="utf-8",
        )
        (self.case_dir / "roster.json").write_text(json.dumps(["stu_1"]), encoding="utf-8")
        (self.case_dir / "scripts.csv").write_text(
            "script_id,student_ref,relative_pdf_path,expected_pages\n"
            "scr_1,stu_1,scripts/stu_1.pdf,2\n",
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
            conn.execute(text("DELETE FROM score_approvals WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM question_evaluations WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM answer_map_revisions WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM ocr_checkpoints WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM script_revisions WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM batches WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM rubric_revisions WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM exam_revisions WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM rendered_pages WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM documents WHERE centre_id = :cid"), {"cid": self.centre_id})
        self.services.close()
        self._tmp.cleanup()

    def test_answers_map_dry_run_grading_plan_and_design_review_check_06(self) -> None:
        self.assertEqual(run_exam_ingest(self.case_dir, env=self.env)[0], EXIT_OK)
        self.assertEqual(run_rubric_draft(self.case_dir, env=self.env)[0], EXIT_OK)
        review_path = self.case_dir / "rubric-review.json"
        rev_data = json.loads(review_path.read_text(encoding="utf-8"))
        for item in rev_data["resolved_issues"]:
            item["resolution"] = "accepted"
        review_path.write_text(json.dumps(rev_data), encoding="utf-8")
        self.assertEqual(run_rubric_approve(self.case_dir, review_path=review_path, env=self.env)[0], EXIT_OK)
        self.assertEqual(run_scripts_ingest(self.case_dir, env=self.env)[0], EXIT_OK)

        # 1. Run Stage 06 `answers map`
        map_code, map_payload = run_answers_map(self.case_dir, env=self.env)
        self.assertEqual(map_code, EXIT_OK)
        self.assertEqual(map_payload["counts"]["scripts_mapped"], 1)
        self.assertEqual(map_payload["counts"]["pages_ocr"], 2)
        self.assertEqual(map_payload["counts"]["checkpoints_reused"], 0)
        evidence_file = self.case_dir / "out" / "06-answer-mapping" / "answer-evidence.jsonl"
        self.assertTrue(evidence_file.is_file())
        self.assertGreaterEqual(len(evidence_file.read_text(encoding="utf-8").splitlines()), 1)

        # 2. Second `answers map` run reuses persisted PaddleOCR checkpoints
        map_code_2, map_payload_2 = run_answers_map(self.case_dir, env=self.env)
        self.assertEqual(map_code_2, EXIT_OK)
        self.assertEqual(map_payload_2["counts"]["checkpoints_reused"], 2)

        # 3. `budget plan --stage grading --dry-run` shows local + Gemini routes and 0 attempts
        plan_code, plan_payload = run_budget_plan(
            self.case_dir, stage_name="grading", dry_run=True, env=self.env
        )
        self.assertEqual(plan_code, EXIT_OK)
        self.assertEqual(plan_payload["counts"]["attempts"], 0)
        self.assertIn("local_item_count", plan_payload["config"])
        self.assertIn("text_request_count", plan_payload["config"])
        self.assertIn("vision_request_count", plan_payload["config"])

        # 4. Design Review Acceptance Check #06:
        # Move continuation from Q12 to Q13 (with Q17.A/Q17.B OR-group test or Q13 in OR group).
        # Let's test moving continuation from Q12 -> Q17.A (which is in OR group CG_Q17!)
        # after prior score & feedback approval.
        exam_draft = ExamDraft.from_dict(
            json.loads((self.case_dir / "out" / "02-exam-intake" / "exam_draft.json").read_text(encoding="utf-8"))
        )
        with self.services.db.engine.connect() as conn:
            amap_row = conn.execute(
                text(
                    "SELECT map_revision_id, script_revision_id, version, map_json "
                    "FROM answer_map_revisions WHERE centre_id = :cid AND is_current = TRUE LIMIT 1"
                ),
                {"cid": self.centre_id},
            ).mappings().one()

        map_rev = MapRevision(
            map_revision_id=str(amap_row["map_revision_id"]),
            script_revision_id=str(amap_row["script_revision_id"]),
            script_id="scr_1",
            version=int(amap_row["version"]),
            answer_map=AnswerMap.from_dict(amap_row["map_json"]),
        )
        q12_regions = map_rev.answer_map.answers_by_question["Q12"].regions
        cont_region_id = q12_regions[-1].region_id

        # Seed downstream approved evaluations, score approval, feedback, and feedback approval
        srev_id = map_rev.script_revision_id
        with self.services.db.engine.begin() as conn:
            conn.execute(
                text("UPDATE script_revisions SET state = 'approved' WHERE script_revision_id = :srid"),
                {"srid": srev_id},
            )
            for eid, qid, cg, marks in [
                ("ev_q12", "Q12", None, 2),
                ("ev_q17a", "Q17.A", "CG_Q17", 4),
                ("ev_q17b", "Q17.B", "CG_Q17", 0),
                ("ev_q1", "Q1", None, 2),
            ]:
                conn.execute(
                    text(
                        "INSERT INTO question_evaluations "
                        "(eval_id, centre_id, script_revision_id, question_id, choice_group_id, awarded_half_marks, state) "
                        "VALUES (:eid, :cid, :srid, :qid, :cg, :m, 'approved')"
                    ),
                    {"eid": eid, "cid": self.centre_id, "srid": srev_id, "qid": qid, "cg": cg, "m": marks},
                )
            conn.execute(
                text(
                    "INSERT INTO score_approvals "
                    "(approval_id, centre_id, script_revision_id, score_revision, total_half_marks, valid, approved_by) "
                    "VALUES ('sa_1', :cid, :srid, 'sc_v1', 8, TRUE, 'tutor_1')"
                ),
                {"cid": self.centre_id, "srid": srev_id},
            )
            conn.execute(
                text(
                    "INSERT INTO feedback_revisions "
                    "(feedback_revision_id, centre_id, script_revision_id, score_revision, version, valid) "
                    "VALUES ('fb_1', :cid, :srid, 'sc_v1', 1, TRUE)"
                ),
                {"cid": self.centre_id, "srid": srev_id},
            )
            conn.execute(
                text(
                    "INSERT INTO feedback_approvals "
                    "(approval_id, centre_id, script_revision_id, score_revision, feedback_revision_id, valid, approved_by) "
                    "VALUES ('fa_1', :cid, :srid, 'sc_v1', 'fb_1', TRUE, 'tutor_1')"
                ),
                {"cid": self.centre_id, "srid": srev_id},
            )

        tutor_scope = scope_actor(
            Actor("tutor_1", (Membership(self.centre_id, Role.TUTOR),)),
            self.centre_id,
            Role.TUTOR,
        )
        updated_map_rev = apply_mapping_override(
            map_rev,
            MappingEdit(
                source_question_id="Q12",
                destination_question_id="Q17.A",
                region_ids=(cont_region_id,),
                reason="Move continuation from Q12 to OR-group question Q17.A",
            ),
            "tutor_1",
            exam=exam_draft,
            scope=tutor_scope,
            db=self.services.db,
        )

        self.assertTrue(updated_map_rev.requires_fresh_approval)
        self.assertEqual(set(updated_map_rev.invalidated_question_ids), {"Q12", "Q17.A", "Q17.B"})
        self.assertEqual(updated_map_rev.invalidated_choice_groups, ("CG_Q17",))
        self.assertEqual(updated_map_rev.invalidated_approvals_count, 2)
        self.assertEqual(updated_map_rev.recomputed_total_half_marks, 2)  # Only Q1 remains valid

        with self.services.db.engine.connect() as conn:
            script_state = conn.execute(
                text("SELECT state FROM script_revisions WHERE script_revision_id = :srid"),
                {"srid": srev_id},
            ).scalar_one()
            eval_states = dict(
                conn.execute(
                    text(
                        "SELECT question_id, state FROM question_evaluations "
                        "WHERE script_revision_id = :srid"
                    ),
                    {"srid": srev_id},
                ).all()
            )
            sa_valid = conn.execute(
                text("SELECT valid FROM score_approvals WHERE approval_id = 'sa_1'")
            ).scalar_one()
            fa_valid = conn.execute(
                text("SELECT valid FROM feedback_approvals WHERE approval_id = 'fa_1'")
            ).scalar_one()
            fb_valid = conn.execute(
                text("SELECT valid FROM feedback_revisions WHERE feedback_revision_id = 'fb_1'")
            ).scalar_one()

        self.assertEqual(script_state, "needs_review")
        self.assertEqual(eval_states["Q12"], "invalidated")
        self.assertEqual(eval_states["Q17.A"], "invalidated")
        self.assertEqual(eval_states["Q17.B"], "invalidated")
        self.assertEqual(eval_states["Q1"], "approved")
        self.assertFalse(sa_valid)
        self.assertFalse(fa_valid)
        self.assertFalse(fb_valid)


if __name__ == "__main__":
    unittest.main()
