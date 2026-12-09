"""Integration tests for Stage 04 textbook indexing and lookup against PostgreSQL."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path

from sqlalchemy import text

from scoreclick.cli.main import run_book_index, run_book_lookup
from scoreclick.core.errors import EXIT_OK
from scoreclick.core.services import open_services
from scoreclick.core.settings import load_settings
from tests.unit.test_textbook import _build_textbook_pdf


@unittest.skipUnless(
    os.environ.get("SCORECLICK_TEST_DATABASE_URL"),
    "Set SCORECLICK_TEST_DATABASE_URL to run Stage 04 PostgreSQL textbook integration tests",
)
class TestTextbookIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.case_dir = Path(self._tmp.name) / "pilot-04"
        (self.case_dir / "inputs").mkdir(parents=True)
        self.centre_id = f"ctr_{uuid.uuid4().hex[:8]}"
        _build_textbook_pdf(self.case_dir / "inputs" / "ncert.pdf")
        (self.case_dir / "case.json").write_text(
            json.dumps(
                {
                    "centre_id": self.centre_id,
                    "exam_id": f"ex_{uuid.uuid4().hex[:8]}",
                    "batch_id": "bat_tb_1",
                    "paper_pdf": "inputs/paper.pdf",
                    "key_pdf": "inputs/key.pdf",
                    "textbook_pdf": "inputs/ncert.pdf",
                    "edition": "NCERT-Class10-2025",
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
            conn.execute(text("DELETE FROM book_sections WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM book_index_revisions WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM documents WHERE centre_id = :cid"), {"cid": self.centre_id})
        self.services.close()
        self._tmp.cleanup()

    def test_book_index_and_lookup_cli_persist_and_verify_citations(self) -> None:
        idx_code, idx_payload = run_book_index(self.case_dir, env=self.env)
        self.assertEqual(idx_code, EXIT_OK)
        self.assertEqual(idx_payload["status"], "indexed")
        self.assertEqual(idx_payload["counts"]["pages"], 3)
        self.assertGreaterEqual(idx_payload["counts"]["sections"], 3)

        look_code, look_payload = run_book_lookup(self.case_dir, query="Ohm law")
        self.assertEqual(look_code, EXIT_OK)
        self.assertEqual(look_payload["status"], "completed")
        self.assertGreaterEqual(look_payload["counts"]["matches"], 1)
        top_hit = look_payload["config"]["lookup_results"][0]
        self.assertEqual(top_hit["section_id"], "SEC_12_4")
        self.assertEqual(top_hit["pdf_page_start"], 2)
        self.assertEqual(top_hit["printed_page_start"], 112)
        self.assertTrue(top_hit["citation_verified"])

        with self.services.db.engine.connect() as conn:
            sec_count = conn.execute(
                text("SELECT COUNT(*) FROM book_sections WHERE centre_id = :cid"),
                {"cid": self.centre_id},
            ).scalar_one()
        self.assertGreaterEqual(sec_count, 3)


if __name__ == "__main__":
    unittest.main()
