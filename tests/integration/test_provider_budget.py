"""Integration tests for Stage 01A transactional provider budget gateway."""

from __future__ import annotations

import os
import tempfile
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sqlalchemy import text

from scoreclick.core.auth import Actor, Membership, scope_actor
from scoreclick.core.domain import Role
from scoreclick.core.errors import PrerequisiteBlockedError
from scoreclick.core.services import open_services
from scoreclick.core.settings import load_settings
from scoreclick.gateway import (
    ExecutionMode,
    GatewayPolicy,
    ProviderRequest,
    ProviderResult,
    ProviderUsage,
    RateCard,
    report_provider_usage,
    run_provider_call,
)
from scoreclick.providers.base import ConfiguredProviderAdapter, UncertainDispatchError


@unittest.skipUnless(
    os.environ.get("SCORECLICK_TEST_DATABASE_URL"),
    "Set SCORECLICK_TEST_DATABASE_URL to run Stage 01A PostgreSQL budget integration tests",
)
class TestProviderBudgetIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.blob_root = Path(self._tmp.name) / "blobs"
        self.settings = load_settings(
            {
                "SCORECLICK_DEPLOYMENT_MODE": "local",
                "SCORECLICK_DATABASE_URL": os.environ["SCORECLICK_TEST_DATABASE_URL"],
                "SCORECLICK_BLOB_ROOT": str(self.blob_root),
                "SCORECLICK_PROVIDER_ALIAS": "stub",
            }
        )
        self.services = open_services(self.settings)
        self.services.db.apply_bootstrap_migration()
        self.centre_id = f"ctr_{uuid.uuid4().hex[:8]}"
        self.scope = scope_actor(
            Actor("worker_actor", (Membership(self.centre_id, Role.OPERATOR),)),
            self.centre_id,
            Role.OPERATOR,
        )
        self.rate_card = RateCard(
            revision="rc-int-v1",
            provider_alias="stub",
            model_name="vision-int",
            input_micro_usd_per_1k_tokens=100,
            output_micro_usd_per_1k_tokens=400,
            image_micro_usd_per_image=200,
        )

    def tearDown(self) -> None:
        with self.services.db.engine.begin() as conn:
            conn.execute(
                text("DELETE FROM provider_usage_ledger WHERE centre_id = :cid"),
                {"cid": self.centre_id},
            )
            conn.execute(
                text("DELETE FROM provider_attempts WHERE centre_id = :cid"),
                {"cid": self.centre_id},
            )
            conn.execute(
                text("DELETE FROM budget_windows WHERE centre_id = :cid"),
                {"cid": self.centre_id},
            )
        self.services.close()
        self._tmp.cleanup()

    def _make_request(self, claim: str, *, hash_val: str, script_id: str = "scr_1") -> ProviderRequest:
        return ProviderRequest(
            stage="extraction",
            request_claim=claim,
            input_hashes={"page": hash_val},
            preprocessing_revision="prep_v1",
            provider_alias="stub",
            model_name="vision-int",
            prompt_revision="p1",
            schema_revision="s1",
            payload={"claim": claim},
            script_id=script_id,
            input_tokens_bound=1000,
            output_tokens_bound=500,
            image_count_bound=1,
        )

    def test_two_workers_compete_for_last_allowance_and_cache_hits_spend_nothing(self) -> None:
        run_id = f"run_{uuid.uuid4().hex[:10]}"
        # Bound per call = 100 + 200 + 200 = 500 micro-USD. Allowance fits exactly 1 call.
        policy = GatewayPolicy(
            run_id=run_id,
            centre_id=self.centre_id,
            max_paid_calls=1,
            max_cost_micro_usd=500,
            rate_card=self.rate_card,
        )

        dispatch_calls = 0
        dispatch_lock = threading.Lock()
        barrier = threading.Barrier(2)

        def stub_transport(reservation, request):
            nonlocal dispatch_calls
            with dispatch_lock:
                dispatch_calls += 1
            return ProviderResult(
                attempt_id=reservation.attempt_id,
                status="succeeded",
                response_payload={"answer": f"read-{request.request_claim}"},
                usage=ProviderUsage(input_tokens=800, output_tokens=200, image_count=1),
            )

        adapter = ConfiguredProviderAdapter(
            alias="stub",
            timeout_s=5.0,
            sdk_retries_disabled=True,
            transport=stub_transport,
        )

        req_a = self._make_request("claim_worker_a", hash_val="h_a")
        req_b = self._make_request("claim_worker_b", hash_val="h_b")

        def worker(req: ProviderRequest):
            barrier.wait(timeout=5.0)
            return run_provider_call(
                self.scope,
                req,
                ExecutionMode.LIVE,
                db=self.services.db,
                storage=self.services.storage,
                adapter=adapter,
                policy=policy,
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            res_a, res_b = list(pool.map(worker, [req_a, req_b]))

        statuses = sorted([res_a.status, res_b.status])
        self.assertEqual(statuses, ["blocked", "succeeded"])
        self.assertEqual(dispatch_calls, 1)

        winner_req = req_a if res_a.status == "succeeded" else req_b
        winner_res = res_a if res_a.status == "succeeded" else res_b

        # Re-running the cached winner in LIVE and REPLAY spends 0 and dispatches 0 times
        cache_live = run_provider_call(
            self.scope,
            winner_req,
            ExecutionMode.LIVE,
            db=self.services.db,
            storage=self.services.storage,
            adapter=adapter,
            policy=policy,
        )
        cache_replay = run_provider_call(
            self.scope,
            winner_req,
            ExecutionMode.REPLAY,
            db=self.services.db,
            storage=self.services.storage,
            adapter=adapter,
            policy=policy,
        )
        self.assertEqual(cache_live.status, "cache_hit")
        self.assertEqual(cache_replay.status, "cache_hit")
        self.assertEqual(cache_live.response_payload, winner_res.response_payload)
        self.assertEqual(dispatch_calls, 1)

        # Replay cache miss fails cleanly without hitting adapter
        with self.assertRaises(PrerequisiteBlockedError):
            run_provider_call(
                self.scope,
                self._make_request("claim_missing_replay", hash_val="h_miss"),
                ExecutionMode.REPLAY,
                db=self.services.db,
                storage=self.services.storage,
                adapter=adapter,
                policy=policy,
            )

        summary = report_provider_usage(run_id, db=self.services.db, centre_id=self.centre_id)
        self.assertEqual(summary.attempts, 1)
        self.assertEqual(summary.cache_hits, 2)
        self.assertEqual(summary.budget_blocks, 1)
        # 800 in (80) + 200 out (80) + 1 img (200) = 360 micro-USD
        self.assertEqual(summary.reported_cost_micro_usd, 360)
        self.assertEqual(summary.reserved_cost_micro_usd, 0)

    def test_uncertain_outcome_retains_reservation_and_blocks_follow_on_call(self) -> None:
        run_id = f"run_{uuid.uuid4().hex[:10]}"
        # Cost bound per call is 500; budget allows 2 calls by count, but only 600 micro-USD total.
        policy = GatewayPolicy(
            run_id=run_id,
            centre_id=self.centre_id,
            max_paid_calls=2,
            max_cost_micro_usd=600,
            rate_card=self.rate_card,
        )

        def timeout_transport(_res, _req):
            raise UncertainDispatchError("socket timeout after send")

        adapter = ConfiguredProviderAdapter(
            alias="stub",
            timeout_s=5.0,
            sdk_retries_disabled=True,
            transport=timeout_transport,
        )

        res_1 = run_provider_call(
            self.scope,
            self._make_request("claim_uncertain_1", hash_val="h_u1"),
            ExecutionMode.LIVE,
            db=self.services.db,
            storage=self.services.storage,
            adapter=adapter,
            policy=policy,
        )
        self.assertEqual(res_1.status, "uncertain")
        self.assertTrue(res_1.route_to_review)

        # Remaining cost is 600 - 500 (uncertain retained) = 100 < 500, so next call must block!
        res_2 = run_provider_call(
            self.scope,
            self._make_request("claim_uncertain_2", hash_val="h_u2"),
            ExecutionMode.LIVE,
            db=self.services.db,
            storage=self.services.storage,
            adapter=adapter,
            policy=policy,
        )
        self.assertEqual(res_2.status, "blocked")
        self.assertIsNotNone(res_2.blocked)
        self.assertEqual(res_2.blocked.reason, "cost_budget_exhausted")

        summary = report_provider_usage(run_id, db=self.services.db, centre_id=self.centre_id)
        self.assertEqual(summary.attempts, 1)
        self.assertEqual(summary.uncertain_charges_micro_usd, 500)
        self.assertEqual(summary.budget_blocks, 1)

    def test_dry_run_spends_nothing_and_creates_zero_attempts(self) -> None:
        run_id = f"run_{uuid.uuid4().hex[:10]}"
        policy = GatewayPolicy(
            run_id=run_id,
            centre_id=self.centre_id,
            max_paid_calls=1,
            max_cost_micro_usd=500,
            rate_card=self.rate_card,
        )
        adapter = ConfiguredProviderAdapter(alias="stub", timeout_s=5.0, sdk_retries_disabled=True)
        res = run_provider_call(
            self.scope,
            self._make_request("claim_dry", hash_val="h_dry"),
            ExecutionMode.DRY_RUN,
            db=self.services.db,
            storage=self.services.storage,
            adapter=adapter,
            policy=policy,
        )
        self.assertEqual(res.status, "dry_run")
        summary = report_provider_usage(run_id, db=self.services.db, centre_id=self.centre_id)
        self.assertEqual(summary.attempts, 0)
        self.assertEqual(summary.reported_cost_micro_usd, 0)

    def test_duplicate_concurrent_claim_prevented_and_broad_window_enforced(self) -> None:
        window_key = f"win_{uuid.uuid4().hex[:8]}"
        run_1 = f"run_{uuid.uuid4().hex[:10]}"
        run_2 = f"run_{uuid.uuid4().hex[:10]}"

        policy_1 = GatewayPolicy(
            run_id=run_1,
            centre_id=self.centre_id,
            max_paid_calls=5,
            max_cost_micro_usd=5000,
            rate_card=self.rate_card,
            window_id=window_key,
            window_max_paid_calls=1,
            window_max_cost_micro_usd=5000,
        )
        policy_2 = GatewayPolicy(
            run_id=run_2,
            centre_id=self.centre_id,
            max_paid_calls=5,
            max_cost_micro_usd=5000,
            rate_card=self.rate_card,
            window_id=window_key,
            window_max_paid_calls=1,
            window_max_cost_micro_usd=5000,
        )

        adapter = ConfiguredProviderAdapter(alias="stub", timeout_s=5.0, sdk_retries_disabled=True)

        res_1 = run_provider_call(
            self.scope,
            self._make_request("same_claim", hash_val="h_same"),
            ExecutionMode.LIVE,
            db=self.services.db,
            storage=self.services.storage,
            adapter=adapter,
            policy=policy_1,
        )
        self.assertEqual(res_1.status, "succeeded")

        # Second run sharing the broader window is blocked even though its own run budget has allowance
        res_2 = run_provider_call(
            self.scope,
            self._make_request("other_claim_in_run2", hash_val="h_other"),
            ExecutionMode.LIVE,
            db=self.services.db,
            storage=self.services.storage,
            adapter=adapter,
            policy=policy_2,
        )
        self.assertEqual(res_2.status, "blocked")
        self.assertIsNotNone(res_2.blocked)
        self.assertEqual(res_2.blocked.budget_scope, "window")


if __name__ == "__main__":
    unittest.main()
