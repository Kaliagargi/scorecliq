"""Unit tests for Stage 01A call planning, cache keys, script purge, and dry-run CLI."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from scoreclick.cli.main import run_budget_plan
from scoreclick.core.auth import Actor, Membership, scope_actor
from scoreclick.core.domain import Role
from scoreclick.core.errors import EXIT_BLOCKED_PREREQUISITE, EXIT_OK
from scoreclick.gateway import (
    GatewayPolicy,
    ProviderRequest,
    RateCard,
    build_provider_cache_key,
    plan_provider_calls,
    purge_script_replay_cache,
)
from scoreclick.storage.blobs import PrivateBlobStorage


class TestProviderGatewayUnit(unittest.TestCase):
    def setUp(self) -> None:
        self.scope = scope_actor(
            Actor("u1", (Membership("ctr_1", Role.OPERATOR),)),
            "ctr_1",
            Role.OPERATOR,
        )
        self.rate_card = RateCard(
            revision="rc-2026-v1",
            provider_alias="stub",
            model_name="vision-v1",
            input_micro_usd_per_1k_tokens=100,
            output_micro_usd_per_1k_tokens=400,
            image_micro_usd_per_image=200,
        )
        self.policy = GatewayPolicy(
            run_id="run_unit_1",
            centre_id="ctr_1",
            max_paid_calls=5,
            max_cost_micro_usd=50_000,
            rate_card=self.rate_card,
            retry_allowance=1,
        )

    def _req(
        self,
        *,
        stage: str = "extraction",
        claim: str = "ext:s1:p1",
        rubric_revision: str | None = "rub_v1",
        script_id: str | None = "scr_1",
        in_bound: int | None = 1000,
        out_bound: int | None = 500,
        img_bound: int | None = 1,
    ) -> ProviderRequest:
        return ProviderRequest(
            stage=stage,
            request_claim=claim,
            input_hashes={"page_sha256": "abc123"},
            preprocessing_revision="prep_v1",
            provider_alias="stub",
            model_name="vision-v1",
            prompt_revision="prompt_v1",
            schema_revision="schema_v1",
            payload={"page": 1},
            rubric_revision=rubric_revision,
            script_id=script_id,
            input_tokens_bound=in_bound,
            output_tokens_bound=out_bound,
            image_count_bound=img_bound,
        )

    def test_extraction_cache_key_excludes_rubric_while_grading_includes_it(self) -> None:
        k_ext_1 = build_provider_cache_key(self.scope, self._req(stage="extraction", rubric_revision="rub_v1"))
        k_ext_2 = build_provider_cache_key(self.scope, self._req(stage="extraction", rubric_revision="rub_v2"))
        self.assertEqual(k_ext_1.key_hash, k_ext_2.key_hash)

        k_grd_1 = build_provider_cache_key(self.scope, self._req(stage="grading", rubric_revision="rub_v1"))
        k_grd_2 = build_provider_cache_key(self.scope, self._req(stage="grading", rubric_revision="rub_v2"))
        self.assertNotEqual(k_grd_1.key_hash, k_grd_2.key_hash)

    def test_plan_provider_calls_rejects_unbounded_and_counts_cache_hits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            storage = PrivateBlobStorage.open(Path(tmp) / "blobs")
            req_cached = self._req(claim="ext:s1:cached", script_id="scr_1")
            req_fresh = self._req(claim="ext:s2:fresh", script_id="scr_2")

            ck = build_provider_cache_key(self.scope, req_cached)
            storage.write_bytes(
                self.scope,
                ck.blob_key,
                json.dumps({"cache_key": ck.key_hash, "response_payload": {"ok": True}}).encode("utf-8"),
            )

            plan = plan_provider_calls([req_cached, req_fresh], self.policy, scope=self.scope, storage=storage)
            self.assertTrue(plan.dispatchable)
            self.assertEqual(plan.total_requests, 2)
            self.assertEqual(plan.cache_hits, 1)
            self.assertEqual(plan.live_dispatches_needed, 1)
            # 1000 in (100) + 500 out (200) + 1 image (200) = 500 micro-USD
            self.assertEqual(plan.estimated_cost_micro_usd, 500)
            self.assertEqual(plan.max_estimated_cost_with_retries_micro_usd, 1000)

            unbounded = self._req(claim="ext:s3:unbounded", out_bound=None)
            bad_plan = plan_provider_calls([req_fresh, unbounded], self.policy)
            self.assertFalse(bad_plan.dispatchable)
            self.assertEqual(bad_plan.unbounded_items, ["ext:s3:unbounded"])

    def test_purge_script_replay_cache_only_removes_target_script(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            storage = PrivateBlobStorage.open(Path(tmp) / "blobs")
            k1 = build_provider_cache_key(self.scope, self._req(claim="c1", script_id="scr_A"))
            k2 = build_provider_cache_key(self.scope, self._req(claim="c2", script_id="scr_B"))
            storage.write_bytes(self.scope, k1.blob_key, b"{}")
            storage.write_bytes(self.scope, k2.blob_key, b"{}")

            deleted = purge_script_replay_cache(storage, self.scope, "scr_A")
            self.assertEqual(deleted, 1)
            self.assertFalse(storage.exists(self.scope, k1.blob_key))
            self.assertTrue(storage.exists(self.scope, k2.blob_key))

    def test_budget_plan_cli_dry_run_and_unbounded_block(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            case_dir = Path(tmp) / "pilot-01"
            case_dir.mkdir()
            (case_dir / "case.json").write_text(
                json.dumps({"centre_id": "ctr_1", "exam_id": "ex_1", "batch_id": "bat_1"}),
                encoding="utf-8",
            )
            (case_dir / "scripts.csv").write_text(
                "script_id,student_ref,relative_pdf_path,expected_pages\n"
                "scr_01,stu_01,scripts/scr_01.pdf,4\n",
                encoding="utf-8",
            )
            env = {
                "SCORECLICK_DEPLOYMENT_MODE": "local",
                "SCORECLICK_DATABASE_URL": "postgresql+psycopg2://u:pw@127.0.0.1:5432/scoreclick",
                "SCORECLICK_BLOB_ROOT": str(case_dir / "blobs"),
                "SCORECLICK_PROVIDER_ALIAS": "stub",
            }
            code, payload = run_budget_plan(case_dir, stage_name="extraction", dry_run=True, env=env)
            self.assertEqual(code, EXIT_OK)
            self.assertEqual(payload["stage"], "01A-paid-provider-gateway")
            self.assertEqual(payload["counts"]["attempts"], 0)
            self.assertEqual(payload["counts"]["total_requests"], 1)
            self.assertTrue((case_dir / "out" / "01A-paid-provider-gateway" / "summary.json").is_file())

            # Unbounded request JSON blocks live dispatch
            req_file = case_dir / "bad-reqs.json"
            req_file.write_text(
                json.dumps([{"request_claim": "x1", "input_hashes": {"a": "1"}}]),
                encoding="utf-8",
            )
            code_blk, blk_payload = run_budget_plan(
                case_dir, stage_name="extraction", dry_run=True, requests_file=req_file, env=env
            )
            self.assertEqual(code_blk, EXIT_BLOCKED_PREREQUISITE)
            self.assertEqual(blk_payload["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
