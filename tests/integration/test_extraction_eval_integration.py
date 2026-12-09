"""Integration tests for Stage 06A CLI plan/evaluate (replay vs live) against PostgreSQL."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path

from sqlalchemy import text

from scoreclick.cli.main import run_extraction_evaluate, run_extraction_plan
from scoreclick.core.errors import EXIT_BLOCKED_PREREQUISITE, EXIT_OK
from scoreclick.core.services import open_services
from scoreclick.core.settings import load_settings
from scoreclick.gateway import ProviderResult, ProviderUsage
from scoreclick.pipeline.extraction_eval import AcceptancePolicy
from scoreclick.providers.base import ConfiguredProviderAdapter


@unittest.skipUnless(
    os.environ.get("SCORECLICK_TEST_DATABASE_URL"),
    "Set SCORECLICK_TEST_DATABASE_URL to run Stage 06A PostgreSQL extraction integration tests",
)
class TestExtractionEvalIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.case_dir = Path(self._tmp.name) / "pilot-06A"
        self.case_dir.mkdir(parents=True)
        self.centre_id = f"ctr_{uuid.uuid4().hex[:8]}"
        self.exam_dev = f"ex_dev_{uuid.uuid4().hex[:6]}"
        self.exam_hold = f"ex_hold_{uuid.uuid4().hex[:6]}"

        (self.case_dir / "case.json").write_text(
            json.dumps(
                {
                    "centre_id": self.centre_id,
                    "exam_id": self.exam_dev,
                    "batch_id": "bat_06a",
                    "paper_pdf": "paper.pdf",
                    "key_pdf": "key.pdf",
                    "textbook_pdf": "ncert.pdf",
                    "edition": "NCERT-2025",
                    "timezone": "Asia/Kolkata",
                    "next_test_at": "2026-12-20T10:00:00+05:30",
                    "scripts_manifest": "scripts.csv",
                }
            ),
            encoding="utf-8",
        )
        (self.case_dir / "extraction-split.json").write_text(
            json.dumps({self.exam_dev: "development", self.exam_hold: "holdout"}),
            encoding="utf-8",
        )

        ref_rows = [
            {
                "exam_id": self.exam_dev,
                "script_id": "scr_d1",
                "question_id": "Q1",
                "region_ids": ["r1"],
                "question_type": "equation",
                "visible_text": "2H2 + O2 -> 2H2O",
                "equation_tokens": [{"token": "2H2", "role": "reactant"}],
                "reading_order": ["r1"],
                "legibility": "clear",
                "crop_refs": ["crops/scr_d1/r1.png"],
            },
            {
                "exam_id": self.exam_hold,
                "script_id": "scr_h1",
                "question_id": "Q1",
                "region_ids": ["rh1"],
                "question_type": "equation",
                "visible_text": "Zn + 2HCl -> ZnCl2 + H2",
                "equation_tokens": [
                    {"token": "Zn", "role": "reactant"},
                    {"token": "2HCl", "role": "reactant"},
                    {"token": "ZnCl2", "role": "product"},
                    {"token": "H2", "role": "product"},
                ],
                "reading_order": ["rh1"],
                "legibility": "clear",
                "crop_refs": ["crops/scr_h1/rh1.png"],
            },
        ]
        (self.case_dir / "extraction-reference.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in ref_rows),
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
            conn.execute(text("DELETE FROM extraction_evaluations WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM provider_usage_ledger WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM provider_attempts WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM budget_windows WHERE centre_id = :cid"), {"cid": self.centre_id})
        self.services.close()
        self._tmp.cleanup()

    def test_extraction_plan_live_capture_and_replay_gate(self) -> None:
        # 1. Dry-run plan on development split -> 0 attempts
        p_code, p_payload = run_extraction_plan(
            self.case_dir, split_name="development", dry_run=True, env=self.env
        )
        self.assertEqual(p_code, EXIT_OK)
        self.assertEqual(p_payload["counts"]["attempts"], 0)
        self.assertEqual(p_payload["counts"]["total_requests"], 1)

        # 2. Replay before capture -> blocked (cache miss)
        rep_miss_code, _ = run_extraction_evaluate(
            self.case_dir, split_name="holdout", mode="replay", env=self.env
        )
        self.assertEqual(rep_miss_code, EXIT_BLOCKED_PREREQUISITE)

        # 3. Live without positive limits -> blocked
        live_nolim_code, _ = run_extraction_evaluate(
            self.case_dir, split_name="holdout", mode="live", env=self.env
        )
        self.assertEqual(live_nolim_code, EXIT_BLOCKED_PREREQUISITE)

        # 4. Authorized live run with stub vision transport returning exact gold equation tokens
        seen_payloads: list[dict] = []

        def vision_stub(reservation, request):
            seen_payloads.append(request.payload)
            # Assert extraction payload has NO rubric/key/gold labels
            self.assertIsNone(request.rubric_revision)
            return ProviderResult(
                attempt_id=reservation.attempt_id,
                status="succeeded",
                response_payload={
                    "verbatim_text": "Zn + 2HCl -> ZnCl2 + H2",
                    "equation_tokens": [
                        {"token": "Zn", "role": "reactant"},
                        {"token": "2HCl", "role": "reactant"},
                        {"token": "ZnCl2", "role": "product"},
                        {"token": "H2", "role": "product"},
                    ],
                    "legibility": "clear",
                    "flagged_for_review": False,
                },
                usage=ProviderUsage(input_tokens=400, output_tokens=150, image_count=1),
            )

        stub_adapter = ConfiguredProviderAdapter(
            alias="stub", timeout_s=5.0, sdk_retries_disabled=True, transport=vision_stub
        )
        gate_policy = AcceptancePolicy(
            primary_strategy="paddleocr_plus_vision",
            max_tutor_review_minutes=15.0,
            min_samples_per_type={"equation": 1},
        )
        live_code, live_payload = run_extraction_evaluate(
            self.case_dir,
            split_name="holdout",
            mode="live",
            max_paid_calls=5,
            max_cost_micro_usd=50_000,
            acceptance_policy=gate_policy,
            adapter_override=stub_adapter,
            env=self.env,
        )
        self.assertEqual(live_code, EXIT_OK)
        self.assertEqual(live_payload["status"], "pass")
        self.assertEqual(live_payload["counts"]["paid_attempts"], 1)
        self.assertEqual(len(seen_payloads), 1)

        # 5. Subsequent replay on holdout uses captured response with 0 paid attempts!
        rep_code, rep_payload = run_extraction_evaluate(
            self.case_dir,
            split_name="holdout",
            mode="replay",
            acceptance_policy=gate_policy,
            env=self.env,
        )
        self.assertEqual(rep_code, EXIT_OK)
        self.assertEqual(rep_payload["status"], "pass")
        self.assertEqual(rep_payload["counts"]["paid_attempts"], 0)

        with self.services.db.engine.connect() as conn:
            eval_count = conn.execute(
                text("SELECT COUNT(*) FROM extraction_evaluations WHERE centre_id = :cid AND gate_passed = TRUE"),
                {"cid": self.centre_id},
            ).scalar_one()
        self.assertEqual(eval_count, 2)


if __name__ == "__main__":
    unittest.main()
