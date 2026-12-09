"""Integration tests for Stage 07 CLI `grade run` and PostgreSQL persistence."""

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
    run_exam_ingest,
    run_grade_run,
    run_rubric_approve,
    run_rubric_draft,
    run_scripts_ingest,
)
from scoreclick.core.errors import EXIT_OK
from scoreclick.core.services import open_services
from scoreclick.core.settings import load_settings
from tests.integration.test_answer_mapping_integration import _build_student_80_mark_script
from tests.unit.test_exam_intake import _build_pdf, _sample_80_mark_paper_pages, _sample_key_pages


@unittest.skipUnless(
    os.environ.get("SCORECLICK_TEST_DATABASE_URL"),
    "Set SCORECLICK_TEST_DATABASE_URL to run Stage 07 PostgreSQL grading integration tests",
)
class TestGradingIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.case_dir = Path(self._tmp.name) / "pilot-07"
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
            conn.execute(text("DELETE FROM score_drafts WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM criterion_drafts WHERE centre_id = :cid"), {"cid": self.centre_id})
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

    def test_grade_run_cli_persists_criterion_drafts_and_score_draft(self) -> None:
        self.assertEqual(run_exam_ingest(self.case_dir, env=self.env)[0], EXIT_OK)
        self.assertEqual(run_rubric_draft(self.case_dir, env=self.env)[0], EXIT_OK)
        review_path = self.case_dir / "rubric-review.json"
        rev_data = json.loads(review_path.read_text(encoding="utf-8"))
        for item in rev_data["resolved_issues"]:
            item["resolution"] = "accepted"
        review_path.write_text(json.dumps(rev_data), encoding="utf-8")
        self.assertEqual(run_rubric_approve(self.case_dir, review_path=review_path, env=self.env)[0], EXIT_OK)
        self.assertEqual(run_scripts_ingest(self.case_dir, env=self.env)[0], EXIT_OK)
        self.assertEqual(run_answers_map(self.case_dir, env=self.env)[0], EXIT_OK)

        code, payload = run_grade_run(self.case_dir, env=self.env)
        self.assertEqual(code, EXIT_OK)
        self.assertEqual(payload["stage"], "07-criterion-grading")
        self.assertEqual(payload["status"], "graded")
        self.assertEqual(payload["counts"]["scripts_graded"], 1)
        self.assertEqual(payload["counts"]["validation_issues"], 0)
        self.assertGreater(payload["counts"]["criterion_drafts"], 0)
        self.assertTrue((self.case_dir / "out" / "07-criterion-grading" / "grade_drafts.json").is_file())

        with self.services.db.engine.connect() as conn:
            cd_cnt = conn.execute(
                text("SELECT COUNT(*) FROM criterion_drafts WHERE centre_id = :cid"),
                {"cid": self.centre_id},
            ).scalar_one()
            sd_row = conn.execute(
                text("SELECT max_half_marks, provisional FROM score_drafts WHERE centre_id = :cid"),
                {"cid": self.centre_id},
            ).first()
        self.assertGreater(cd_cnt, 0)
        self.assertIsNotNone(sd_row)
        self.assertEqual(sd_row[0], 160)


if __name__ == "__main__":
    unittest.main()
