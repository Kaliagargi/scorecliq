"""Integration tests for Stage 08 CLI `grade verify` and PostgreSQL persistence."""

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
    run_grade_verify,
    run_rubric_approve,
    run_rubric_draft,
    run_scripts_ingest,
)
from scoreclick.core.errors import EXIT_OK
from scoreclick.core.services import open_services
from scoreclick.core.settings import load_settings
from scoreclick.gateway import ProviderResult, ProviderUsage
from tests.integration.test_answer_mapping_integration import _build_student_80_mark_script
from tests.unit.test_exam_intake import _build_pdf, _sample_80_mark_paper_pages, _sample_key_pages


class _VerificationStubAdapter:
    alias = "stub"
    sdk_retries_disabled = True
    live_capable = True

    def __init__(self) -> None:
        self.calls = 0

    def dispatch(self, reservation, request) -> ProviderResult:
        self.calls += 1
        return ProviderResult(
            attempt_id=reservation.attempt_id,
            status="succeeded",
            response_payload={
                "text": "V = 6.5 V",
                "proposed_half_marks": 6,
                "confidence": 0.72,
                "rationale": "Digit remains ambiguous in second read",
            },
            usage=ProviderUsage(input_tokens=180, output_tokens=45, image_count=1, actual_cost_micro_usd=90),
        )


@unittest.skipUnless(
    os.environ.get("SCORECLICK_TEST_DATABASE_URL"),
    "Set SCORECLICK_TEST_DATABASE_URL to run Stage 08 PostgreSQL verification integration tests",
)
class TestVerificationIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.case_dir = Path(self._tmp.name) / "pilot-08"
        (self.case_dir / "inputs").mkdir(parents=True)
        (self.case_dir / "scripts").mkdir(parents=True)
        self.centre_id = f"ctr_{uuid.uuid4().hex[:8]}"
        self.exam_id = f"ex_{uuid.uuid4().hex[:8]}"
        self.batch_id = f"bat_{uuid.uuid4().hex[:8]}"

        _build_pdf(self.case_dir / "inputs" / "paper.pdf", _sample_80_mark_paper_pages())
        _build_pdf(self.case_dir / "inputs" / "key.pdf", _sample_key_pages())
        _build_student_80_mark_script(self.case_dir / "scripts" / "stu_1.pdf")
        _build_pdf(
            self.case_dir / "scripts" / "stu_2.pdf",
            [
                [
                    "Q1. Option A",
                    "Q34. f = -15.? cm; u = -30 cm; v = -30 cm",
                ],
                [
                    "Q35. Labelled diagram of nephron",
                ],
            ],
        )
        # Duplicate content under stu_3 and stu_4 -> identity conflict blocker
        shared_bytes = (self.case_dir / "scripts" / "stu_1.pdf").read_bytes() + b"\n%dup\n"
        (self.case_dir / "scripts" / "stu_3.pdf").write_bytes(shared_bytes)
        (self.case_dir / "scripts" / "stu_4.pdf").write_bytes(shared_bytes)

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
        (self.case_dir / "roster.json").write_text(
            json.dumps(["stu_1", "stu_2", "stu_3", "stu_4"]),
            encoding="utf-8",
        )
        # stu_2 declares expected_pages=4 while PDF has 2 pages -> missing_page blocker + unclear numerical symbol
        # stu_3 and stu_4 share the exact PDF hash -> held_identity_conflict blocker
        (self.case_dir / "scripts.csv").write_text(
            "script_id,student_ref,relative_pdf_path,expected_pages\n"
            "scr_1,stu_1,scripts/stu_1.pdf,2\n"
            "scr_2,stu_2,scripts/stu_2.pdf,4\n"
            "scr_3,stu_3,scripts/stu_3.pdf,2\n"
            "scr_4,stu_4,scripts/stu_4.pdf,2\n",
            encoding="utf-8",
        )
        self.env = {
            "SCORECLICK_DEPLOYMENT_MODE": "local",
            "SCORECLICK_DATABASE_URL": os.environ["SCORECLICK_TEST_DATABASE_URL"],
            "SCORECLICK_BLOB_ROOT": str(self.case_dir / "blobs"),
            "SCORECLICK_PROVIDER_ALIAS": "stub",
            "SCORECLICK_MAX_PAID_CALLS": "2",
            "SCORECLICK_MAX_COST_MICRO_USD": "5000",
        }
        self.services = open_services(load_settings(self.env))
        self.services.db.apply_bootstrap_migration()

    def tearDown(self) -> None:
        with self.services.db.engine.begin() as conn:
            conn.execute(text("DELETE FROM audit_entries WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM run_usage_telemetry WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM second_read_records WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM review_items WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM provider_usage_ledger WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM provider_attempts WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM budget_windows WHERE centre_id = :cid"), {"cid": self.centre_id})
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

    def test_grade_verify_blocks_missing_pages_and_identity_conflicts_and_attaches_crop(self) -> None:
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
        self.assertEqual(run_grade_run(self.case_dir, env=self.env, mode="dry_run")[0], EXIT_OK)

        # Force low OCR confidence on scr_2 Q34 in answer-evidence.jsonl to simulate unclear numerical symbol
        ev_file = self.case_dir / "out" / "06-answer-mapping" / "answer-evidence.jsonl"
        updated_lines = []
        for raw in ev_file.read_text(encoding="utf-8").splitlines():
            if not raw.strip():
                continue
            obj = json.loads(raw)
            if obj["script_ref"] == "scr_2" and obj["question_id"] == "Q34":
                obj["raw_ocr_text"] = "f = -15.? cm"
                for reg in obj["regions"]:
                    reg["confidence"] = 0.55
            updated_lines.append(json.dumps(obj))
        ev_file.write_text("\n".join(updated_lines) + "\n", encoding="utf-8")

        adapter = _VerificationStubAdapter()
        code, payload = run_grade_verify(
            self.case_dir,
            env=self.env,
            mode="live",
            adapter_override=adapter,
        )
        self.assertEqual(code, EXIT_OK)
        self.assertEqual(payload["stage"], "08-verification-and-routing")
        self.assertEqual(payload["status"], "blocked_for_review")
        self.assertGreaterEqual(payload["counts"]["release_blockers"], 3)
        self.assertGreater(adapter.calls, 0)

        queue_data = json.loads(
            (self.case_dir / "out" / "08-verification-and-routing" / "review_queue.json").read_text(encoding="utf-8")
        )
        sig_types = {item["signal_type"] for item in queue_data}
        self.assertIn("identity_conflict", sig_types)
        self.assertIn("missing_page", sig_types)
        self.assertIn("unclear_numerical_symbol", sig_types)

        unclear_items = [item for item in queue_data if item["signal_type"] == "unclear_numerical_symbol"]
        self.assertGreaterEqual(len(unclear_items), 1)
        self.assertTrue(len(unclear_items[0]["crop_refs"]) > 0)

        usage_data = json.loads(
            (self.case_dir / "out" / "08-verification-and-routing" / "usage_summary.json").read_text(encoding="utf-8")
        )
        usage_str = json.dumps(usage_data)
        self.assertGreater(usage_data["human_checks"], 0)
        self.assertGreater(usage_data["provider_calls"], 0)
        self.assertNotIn("stu_2", usage_str)
        self.assertNotIn("6.?", usage_str)

        with self.services.db.engine.connect() as conn:
            rev_cnt = conn.execute(
                text("SELECT COUNT(*) FROM review_items WHERE centre_id = :cid AND blocks_release = TRUE"),
                {"cid": self.centre_id},
            ).scalar_one()
            tel_cnt = conn.execute(
                text("SELECT COUNT(*) FROM run_usage_telemetry WHERE centre_id = :cid AND stage = '08-verification-and-routing'"),
                {"cid": self.centre_id},
            ).scalar_one()
        self.assertGreaterEqual(rev_cnt, 3)
        self.assertEqual(tel_cnt, 1)


if __name__ == "__main__":
    unittest.main()
