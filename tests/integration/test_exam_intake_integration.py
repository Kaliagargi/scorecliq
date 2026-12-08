"""Integration tests for Stage 02 exam intake against live PostgreSQL."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path

from sqlalchemy import text

from scoreclick.cli.main import run_exam_ingest
from scoreclick.core.errors import EXIT_OK
from scoreclick.core.services import open_services
from scoreclick.core.settings import load_settings
from tests.unit.test_exam_intake import _build_pdf, _sample_80_mark_paper_pages, _sample_key_pages


@unittest.skipUnless(
    os.environ.get("SCORECLICK_TEST_DATABASE_URL"),
    "Set SCORECLICK_TEST_DATABASE_URL to run Stage 02 PostgreSQL exam intake integration tests",
)
class TestExamIntakeIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.case_dir = Path(self._tmp.name) / "pilot-02"
        (self.case_dir / "inputs").mkdir(parents=True)
        self.centre_id = f"ctr_{uuid.uuid4().hex[:8]}"
        self.exam_id = f"ex_{uuid.uuid4().hex[:8]}"

        _build_pdf(self.case_dir / "inputs" / "paper.pdf", _sample_80_mark_paper_pages())
        _build_pdf(self.case_dir / "inputs" / "key.pdf", _sample_key_pages())

        (self.case_dir / "case.json").write_text(
            json.dumps(
                {
                    "centre_id": self.centre_id,
                    "exam_id": self.exam_id,
                    "batch_id": "bat_int_1",
                    "paper_pdf": "inputs/paper.pdf",
                    "key_pdf": "inputs/key.pdf",
                    "textbook_pdf": "inputs/ncert.pdf",
                    "edition": "NCERT-2025",
                    "timezone": "Asia/Kolkata",
                    "next_test_at": "2026-12-20T10:00:00+05:30",
                    "scripts_manifest": "scripts.csv",
                }
            ),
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
            conn.execute(text("DELETE FROM exam_revisions WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM rendered_pages WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM documents WHERE centre_id = :cid"), {"cid": self.centre_id})
        self.services.close()
        self._tmp.cleanup()

    def test_exam_ingest_cli_persists_draft_and_validates_160_half_marks(self) -> None:
        exit_code, payload = run_exam_ingest(self.case_dir, env=self.env)
        self.assertEqual(exit_code, EXIT_OK)
        self.assertEqual(payload["stage"], "02-exam-intake")
        self.assertEqual(payload["status"], "completed")
        self.assertEqual(payload["counts"]["min_path_half_marks"], 160)
        self.assertEqual(payload["counts"]["max_path_half_marks"], 160)
        self.assertEqual(payload["counts"]["choice_groups"], 2)
        self.assertEqual(payload["counts"]["legal_paths"], 4)

        summary_file = self.case_dir / "out" / "02-exam-intake" / "summary.json"
        self.assertTrue(summary_file.is_file())
        self.assertTrue((self.case_dir / "out" / "02-exam-intake" / "exam_draft.json").is_file())
        self.assertTrue((self.case_dir / "out" / "02-exam-intake" / "key_mapping.json").is_file())

        with self.services.db.engine.connect() as conn:
            rev_row = conn.execute(
                text(
                    "SELECT state, computed_total_half_marks FROM exam_revisions "
                    "WHERE centre_id = :cid AND exam_id = :eid"
                ),
                {"cid": self.centre_id, "eid": self.exam_id},
            ).first()
        self.assertIsNotNone(rev_row)
        self.assertEqual(rev_row[0], "draft")
        self.assertEqual(rev_row[1], 160)


if __name__ == "__main__":
    unittest.main()
