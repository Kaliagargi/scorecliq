"""Integration tests for Stage 03 rubric approval, optimistic concurrency, and CLI flow."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path

from sqlalchemy import text

from scoreclick.cli.main import run_exam_ingest, run_rubric_approve, run_rubric_draft
from scoreclick.core.auth import Actor, Membership, scope_actor
from scoreclick.core.domain import Role
from scoreclick.core.errors import ConflictError, Denied, EXIT_OK
from scoreclick.core.services import open_services
from scoreclick.core.settings import load_settings
from scoreclick.pipeline.rubric import RubricDraft, apply_rubric_edits, approve_rubric
from tests.unit.test_exam_intake import _build_pdf, _sample_80_mark_paper_pages, _sample_key_pages


@unittest.skipUnless(
    os.environ.get("SCORECLICK_TEST_DATABASE_URL"),
    "Set SCORECLICK_TEST_DATABASE_URL to run Stage 03 PostgreSQL rubric integration tests",
)
class TestRubricIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.case_dir = Path(self._tmp.name) / "pilot-03"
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
                    "batch_id": "bat_rub_1",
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
            conn.execute(text("DELETE FROM audit_entries WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM rubric_revisions WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM exam_revisions WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM rendered_pages WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM documents WHERE centre_id = :cid"), {"cid": self.centre_id})
        self.services.close()
        self._tmp.cleanup()

    def test_rubric_draft_review_approve_concurrency_and_role_enforcement(self) -> None:
        # 1. Stage 02 exam ingest
        ingest_code, _ = run_exam_ingest(self.case_dir, env=self.env)
        self.assertEqual(ingest_code, EXIT_OK)

        # 2. Stage 03 rubric draft
        draft_code, draft_payload = run_rubric_draft(self.case_dir, env=self.env)
        self.assertEqual(draft_code, EXIT_OK)
        self.assertEqual(draft_payload["counts"]["min_path_half_marks"], 160)
        self.assertGreater(draft_payload["counts"]["open_issues"], 0)

        review_path = self.case_dir / "rubric-review.json"
        self.assertTrue(review_path.is_file())

        # Resolve all open issues as tutor
        review_data = json.loads(review_path.read_text(encoding="utf-8"))
        for item in review_data["resolved_issues"]:
            item["resolution"] = "accepted"
        review_path.write_text(json.dumps(review_data, indent=2), encoding="utf-8")

        # 3. Non-tutor role cannot approve
        reviewer_scope = scope_actor(
            Actor("rev_1", (Membership(self.centre_id, Role.REVIEWER),)),
            self.centre_id,
            Role.REVIEWER,
        )
        draft_obj = RubricDraft.from_dict(
            json.loads((self.case_dir / "out" / "03-rubric-approval" / "rubric_draft.json").read_text(encoding="utf-8"))
        )
        edited_obj = apply_rubric_edits(draft_obj, review_path, "tutor_1")
        with self.assertRaises(Denied):
            approve_rubric(reviewer_scope, edited_obj, 0, db=self.services.db)

        # 4. CLI rubric approve commits version 1 and marks exam_revision approved
        app_code, app_payload = run_rubric_approve(
            self.case_dir, review_path=review_path, tutor="tutor_1", env=self.env
        )
        self.assertEqual(app_code, EXIT_OK)
        self.assertEqual(app_payload["status"], "approved")
        self.assertEqual(app_payload["input_ids"]["version"], 1)
        self.assertEqual(app_payload["counts"]["total_half_marks"], 160)

        # 5. Stale expected_version=0 triggers ConflictError; expected_version=1 supersedes v1
        tutor_scope = scope_actor(
            Actor("tutor_1", (Membership(self.centre_id, Role.TUTOR),)),
            self.centre_id,
            Role.TUTOR,
        )
        with self.assertRaises(ConflictError):
            approve_rubric(tutor_scope, edited_obj, 0, db=self.services.db)

        rev2 = approve_rubric(
            tutor_scope, edited_obj, 1, db=self.services.db, storage=self.services.storage
        )
        self.assertEqual(rev2.version, 2)

        with self.services.db.engine.connect() as conn:
            states = conn.execute(
                text(
                    "SELECT version, state FROM rubric_revisions "
                    "WHERE centre_id = :cid AND exam_id = :eid ORDER BY version"
                ),
                {"cid": self.centre_id, "eid": self.exam_id},
            ).all()
            exam_state = conn.execute(
                text("SELECT state FROM exam_revisions WHERE centre_id = :cid AND exam_id = :eid"),
                {"cid": self.centre_id, "eid": self.exam_id},
            ).scalar_one()
            audit_count = conn.execute(
                text("SELECT COUNT(*) FROM audit_entries WHERE centre_id = :cid AND action = 'approve_rubric'"),
                {"cid": self.centre_id},
            ).scalar_one()

        self.assertEqual(states, [(1, "superseded"), (2, "approved")])
        self.assertEqual(exam_state, "approved")
        self.assertEqual(audit_count, 2)


if __name__ == "__main__":
    unittest.main()
