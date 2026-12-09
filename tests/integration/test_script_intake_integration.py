"""Integration tests for Stage 05 script intake and Revision 4 Design Review Check #05."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path

from sqlalchemy import text

from scoreclick.cli.main import run_scripts_ingest
from scoreclick.core.errors import EXIT_OK
from scoreclick.core.services import open_services
from scoreclick.core.settings import load_settings
from scoreclick.pipeline.script_intake import ObservedCover
from tests.unit.test_script_intake import _make_script_pdf


@unittest.skipUnless(
    os.environ.get("SCORECLICK_TEST_DATABASE_URL"),
    "Set SCORECLICK_TEST_DATABASE_URL to run Stage 05 PostgreSQL script intake integration tests",
)
class TestScriptIntakeIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.case_dir = Path(self._tmp.name) / "pilot-05"
        (self.case_dir / "scripts").mkdir(parents=True)
        self.centre_id = f"ctr_{uuid.uuid4().hex[:8]}"
        self.batch_id = f"bat_{uuid.uuid4().hex[:8]}"
        self.exam_id = f"ex_{uuid.uuid4().hex[:8]}"

        self.pdf_shared = self.case_dir / "scripts" / "shared.pdf"
        self.pdf_unique = self.case_dir / "scripts" / "stu2_unique.pdf"
        _make_script_pdf(self.pdf_shared)
        _make_script_pdf(self.pdf_unique, blank_page2=True)

        (self.case_dir / "case.json").write_text(
            json.dumps(
                {
                    "centre_id": self.centre_id,
                    "exam_id": self.exam_id,
                    "batch_id": self.batch_id,
                    "paper_pdf": "scripts/shared.pdf",
                    "key_pdf": "scripts/shared.pdf",
                    "textbook_pdf": "scripts/shared.pdf",
                    "edition": "NCERT-2025",
                    "timezone": "Asia/Kolkata",
                    "next_test_at": "2026-12-20T10:00:00+05:30",
                    "scripts_manifest": "scripts.csv",
                }
            ),
            encoding="utf-8",
        )
        (self.case_dir / "roster.json").write_text(
            json.dumps(["stu_1", "stu_2"]),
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
            conn.execute(text("DELETE FROM script_revisions WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM batches WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM rendered_pages WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM documents WHERE centre_id = :cid"), {"cid": self.centre_id})
        self.services.close()
        self._tmp.cleanup()

    def test_design_review_check_05_identity_conflict_retry_and_revalidation(self) -> None:
        # 1. List the SAME PDF under two students with an unreadable cover -> holds BOTH bindings
        (self.case_dir / "scripts.csv").write_text(
            "script_id,student_ref,relative_pdf_path,expected_pages\n"
            "scr_1,stu_1,scripts/shared.pdf,2\n"
            "scr_2,stu_2,scripts/shared.pdf,2\n",
            encoding="utf-8",
        )
        covers = {
            "scr_1": ObservedCover(cover_readable=False),
            "scr_2": ObservedCover(cover_readable=False),
        }
        code1, p1 = run_scripts_ingest(self.case_dir, env=self.env, observed_covers=covers)
        self.assertEqual(code1, EXIT_OK)
        self.assertEqual(p1["status"], "needs_review")
        self.assertEqual(p1["counts"]["held_identity_conflicts"], 2)
        self.assertTrue((self.case_dir / "out" / "05-script-intake" / "contact_sheet.png").is_file())

        with self.services.db.engine.connect() as conn:
            rows1 = conn.execute(
                text(
                    "SELECT script_id, student_ref, binding_status, blocks_release, revision_number "
                    "FROM script_revisions WHERE centre_id = :cid AND batch_id = :bid AND is_current = TRUE "
                    "ORDER BY script_id"
                ),
                {"cid": self.centre_id, "bid": self.batch_id},
            ).all()
        self.assertEqual(
            rows1,
            [
                ("scr_1", "stu_1", "held_identity_conflict", True, 1),
                ("scr_2", "stu_2", "held_identity_conflict", True, 1),
            ],
        )

        # 2. Repeat identical upload for the same student(s) -> creates NO extra binding / revision
        code2, p2 = run_scripts_ingest(self.case_dir, env=self.env, observed_covers=covers)
        self.assertEqual(code2, EXIT_OK)
        self.assertGreaterEqual(p2["counts"]["duplicates"], 2)
        with self.services.db.engine.connect() as conn:
            total_revs = conn.execute(
                text("SELECT COUNT(*) FROM script_revisions WHERE centre_id = :cid AND batch_id = :bid"),
                {"cid": self.centre_id, "bid": self.batch_id},
            ).scalar_one()
        self.assertEqual(total_revs, 2)

        # 3. Correct the manifest (assign unique PDF to stu_2) -> revalidates ownership cleanly!
        (self.case_dir / "scripts.csv").write_text(
            "script_id,student_ref,relative_pdf_path,expected_pages\n"
            "scr_1,stu_1,scripts/shared.pdf,2\n"
            "scr_2,stu_2,scripts/stu2_unique.pdf,2\n",
            encoding="utf-8",
        )
        code3, p3 = run_scripts_ingest(self.case_dir, env=self.env, observed_covers=covers)
        self.assertEqual(code3, EXIT_OK)
        self.assertEqual(p3["counts"]["held_identity_conflicts"], 0)
        self.assertEqual(p3["counts"]["blocked"], 0)

        with self.services.db.engine.connect() as conn:
            active_rows = conn.execute(
                text(
                    "SELECT script_id, student_ref, binding_status, blocks_release, revision_number "
                    "FROM script_revisions WHERE centre_id = :cid AND batch_id = :bid AND is_current = TRUE "
                    "ORDER BY script_id"
                ),
                {"cid": self.centre_id, "bid": self.batch_id},
            ).all()
            superseded_count = conn.execute(
                text(
                    "SELECT COUNT(*) FROM script_revisions "
                    "WHERE centre_id = :cid AND batch_id = :bid AND is_current = FALSE AND state = 'superseded'"
                ),
                {"cid": self.centre_id, "bid": self.batch_id},
            ).scalar_one()

        self.assertEqual(
            active_rows,
            [
                ("scr_1", "stu_1", "valid", False, 2),
                ("scr_2", "stu_2", "valid", False, 2),
            ],
        )
        self.assertEqual(superseded_count, 2)


if __name__ == "__main__":
    unittest.main()
