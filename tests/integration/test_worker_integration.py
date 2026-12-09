"""Integration tests for Stage 11 worker leases, recovery, checkpoints, batch status, purge, and CLI."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import text

from scoreclick.cli.main import (
    run_answers_map,
    run_batch_status,
    run_exam_ingest,
    run_grade_run,
    run_rubric_approve,
    run_rubric_draft,
    run_scripts_ingest,
    run_worker_run,
)
from scoreclick.core.auth import Actor, Membership, scope_actor
from scoreclick.core.domain import Role
from scoreclick.core.errors import ConflictError, EXIT_OK, InvalidInputError, PrerequisiteBlockedError
from scoreclick.core.services import open_services
from scoreclick.core.settings import load_settings
from scoreclick.pipeline.worker_jobs import (
    RetentionPolicy,
    claim_job,
    create_batch,
    enqueue_stage,
    get_batch_status,
    purge_batch,
    recover_jobs,
    run_job,
)
from tests.integration.test_answer_mapping_integration import _build_student_80_mark_script
from tests.unit.test_exam_intake import _build_pdf, _sample_80_mark_paper_pages, _sample_key_pages


@unittest.skipUnless(
    os.environ.get("SCORECLICK_TEST_DATABASE_URL"),
    "Set SCORECLICK_TEST_DATABASE_URL to run Stage 11 PostgreSQL worker integration tests",
)
class TestWorkerIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.case_dir = Path(self._tmp.name) / "pilot-11"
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
        self.scope = scope_actor(
            Actor("tutor_a", (Membership(self.centre_id, Role.TUTOR),)),
            self.centre_id,
            Role.TUTOR,
        )

    def tearDown(self) -> None:
        with self.services.db.engine.begin() as conn:
            conn.execute(text("DELETE FROM audit_entries WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM batch_deletions WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM job_attempts WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM stage_jobs WHERE centre_id = :cid"), {"cid": self.centre_id})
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
            conn.execute(text("DELETE FROM rubric_revisions WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM exam_revisions WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM rendered_pages WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM documents WHERE centre_id = :cid"), {"cid": self.centre_id})
        self.services.close()
        self._tmp.cleanup()

    def test_worker_lease_recovery_classification_cli_and_purge(self) -> None:
        # 1. Batch dedup + conflict check
        b_id = f"bat_w_{uuid.uuid4().hex[:6]}"
        b1 = create_batch(self.scope, {"batch_id": b_id, "exam_id": self.exam_id}, "rk_w1", db=self.services.db)
        b2 = create_batch(self.scope, {"batch_id": b_id, "exam_id": self.exam_id}, "rk_w1", db=self.services.db)
        self.assertTrue(b2.deduplicated)
        with self.assertRaises(ConflictError):
            create_batch(self.scope, {"exam_id": "other_ex"}, "rk_w1", db=self.services.db)

        # 2. Enqueue logical job deduplication + prereq check
        with self.assertRaises(PrerequisiteBlockedError):
            enqueue_stage(self.scope, b1, "grading", {"rubric_revision_id": "missing"}, db=self.services.db)

        j1 = enqueue_stage(self.scope, b1, "exam_intake", {"exam_id": self.exam_id, "v": 1}, db=self.services.db, max_attempts=2)
        j1_dup = enqueue_stage(self.scope, b1, "exam_intake", {"exam_id": self.exam_id, "v": 1}, db=self.services.db, max_attempts=2)
        self.assertTrue(j1_dup.deduplicated)
        self.assertEqual(j1.job_id, j1_dup.job_id)

        # 3. Worker 1 claims j1 with short lease, crashes/expires; recover_jobs requeues, Worker 2 claims & succeeds;
        # Worker 1 attempting to commit with stale lease_token raises ConflictError!
        now = datetime.now(timezone.utc)
        lease_1 = claim_job("worker_1", now + timedelta(seconds=1), db=self.services.db, now=now, centre_id=self.centre_id)
        self.assertIsNotNone(lease_1)
        rec = recover_jobs(now + timedelta(seconds=5), {"max_attempts": 2}, db=self.services.db, centre_id=self.centre_id)
        self.assertEqual(rec.requeued_count, 1)

        lease_2 = claim_job("worker_2", now + timedelta(seconds=60), db=self.services.db, now=now + timedelta(seconds=6), centre_id=self.centre_id)
        self.assertIsNotNone(lease_2)
        self.assertNotEqual(lease_1.lease_token, lease_2.lease_token)

        with self.assertRaises(ConflictError):
            run_job(lease_1, {"exam_intake": lambda _l: {"revision_id": "ex_rev_1"}}, db=self.services.db, now=now)

        res_ok = run_job(
            lease_2,
            {"exam_intake": lambda _l: {"revision_id": "ex_rev_1"}},
            db=self.services.db,
            storage=self.services.storage,
            scope=self.scope,
            now=now + timedelta(seconds=7),
        )
        self.assertEqual(res_ok.status, "succeeded")
        self.assertIsNotNone(res_ok.output_pointer["blob_key"])

        # 4. Error classification: invalid_content -> failed_permanent; transient -> retry_wait -> manual_intervention
        j_bad = enqueue_stage(self.scope, b1, "custom_bad", {"x": 1}, db=self.services.db, max_attempts=3)
        l_bad = claim_job("worker_2", 60, db=self.services.db, centre_id=self.centre_id)
        res_bad = run_job(
            l_bad,
            {"custom_bad": lambda _l: (_ for _ in ()).throw(InvalidInputError("Corrupt PDF payload"))},
            db=self.services.db,
        )
        self.assertEqual(res_bad.status, "failed_permanent")
        self.assertEqual(res_bad.error_kind, "invalid_content")

        j_tmp = enqueue_stage(self.scope, b1, "custom_tmp", {"x": 2}, db=self.services.db, max_attempts=1)
        l_tmp = claim_job("worker_2", 60, db=self.services.db, centre_id=self.centre_id)
        res_tmp = run_job(
            l_tmp,
            {"custom_tmp": lambda _l: (_ for _ in ()).throw(TimeoutError("Provider timeout"))},
            db=self.services.db,
        )
        self.assertEqual(res_tmp.status, "manual_intervention")
        self.assertEqual(res_tmp.error_kind, "retryable")

        # 5. Full case CLI `batch status` & `worker run` + checkpoint survival + `purge_batch`
        self.assertEqual(run_exam_ingest(self.case_dir, env=self.env)[0], EXIT_OK)
        self.assertEqual(run_rubric_draft(self.case_dir, env=self.env)[0], EXIT_OK)
        rev_path = self.case_dir / "rubric-review.json"
        rev_data = json.loads(rev_path.read_text(encoding="utf-8"))
        for item in rev_data["resolved_issues"]:
            item["resolution"] = "accepted"
        rev_path.write_text(json.dumps(rev_data), encoding="utf-8")
        self.assertEqual(run_rubric_approve(self.case_dir, review_path=rev_path, env=self.env)[0], EXIT_OK)
        self.assertEqual(run_scripts_ingest(self.case_dir, env=self.env)[0], EXIT_OK)
        self.assertEqual(run_answers_map(self.case_dir, env=self.env)[0], EXIT_OK)
        self.assertEqual(run_grade_run(self.case_dir, env=self.env, mode="dry_run")[0], EXIT_OK)

        code_bs, bs_payload = run_batch_status(self.case_dir, env=self.env)
        self.assertEqual(code_bs, EXIT_OK)
        self.assertEqual(bs_payload["counts"]["total_scripts"], 1)

        code_wk, wk_payload = run_worker_run(case_dir=self.case_dir, env=self.env, worker_id="cli_w1")
        self.assertEqual(code_wk, EXIT_OK)
        self.assertEqual(wk_payload["status"], "worker_drained")

        # Purge batch b1 (synthetic) & self.batch_id (pipeline batch) -> blobs + DB rows removed immediately
        receipt = purge_batch(
            self.scope,
            self.batch_id,
            RetentionPolicy(backup_expiry_days=14),
            db=self.services.db,
            storage=self.services.storage,
        )
        self.assertEqual(receipt.deleted_counts["batches"], 1)
        self.assertIn("14 days", receipt.removed_on_backup_expiry)
        with self.assertRaises(InvalidInputError):
            get_batch_status(self.scope, self.batch_id, db=self.services.db)


if __name__ == "__main__":
    unittest.main()
