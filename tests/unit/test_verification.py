"""Unit tests for Stage 08 verification and routing functions."""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from scoreclick.core.auth import Scope
from scoreclick.core.domain import AnswerDisposition, Role
from scoreclick.gateway import GatewayPolicy, GatewayResult, RateCard
from scoreclick.pipeline.answer_mapping import AnswerMap, MappedAnswer, Region
from scoreclick.pipeline.grading import CriterionDraft, DraftValidationIssue, Observations, ScoreDraft
from scoreclick.pipeline.ocr_routing import AnswerEvidence, EvidenceRegion
from scoreclick.pipeline.rubric import Criterion, QuestionRubric, RubricDraft
from scoreclick.pipeline.verification import (
    RoutingPolicy,
    find_disagreement,
    reassess_selected,
    route_review,
    select_second_reads,
    summarize_run_usage,
)


class TestVerificationUnit(unittest.TestCase):
    def _obs(
        self,
        qid: str,
        text: str,
        *,
        atype: str = "numerical",
        crop_refs: tuple[str, ...] = ("crops/q.png",),
        region_ids: tuple[str, ...] = ("reg_1",),
        crossed_out: bool = False,
        alternatives: tuple[str, ...] = (),
    ) -> Observations:
        return Observations(
            answer_id=f"ans_{qid}",
            question_id=qid,
            answer_status="matched",
            answer_type=atype,
            text=text,
            alternatives=alternatives,
            equation_tokens=(),
            diagram_links=(),
            region_ids=region_ids,
            crop_refs=crop_refs,
            crossed_out=crossed_out,
            needs_review=False,
            review_reason=None,
            second_read_attempted=False,
            second_read_text=None,
            evidence_hash="eh_1",
            criterion_hashes={"C1": "ch_1"},
        )

    def test_find_disagreement_flags_blockers_dubious_refs_and_unclear_numerical_symbol(self) -> None:
        rubric = RubricDraft(
            exam_id="ex_1",
            paper_document_id="doc_p",
            key_document_id="doc_k",
            expected_total_half_marks=10,
            questions=(
                QuestionRubric(
                    "Q26",
                    6,
                    criteria=(Criterion("Q26.C1", "Q26", None, "V = 6.5 V", 6, accepted_phrases=("6.5 V",)),),
                ),
                QuestionRubric(
                    "Q35",
                    4,
                    criteria=(Criterion("Q35.C1", "Q35", None, "Circuit diagram", 4),),
                ),
            ),
        )
        drafts = [
            CriterionDraft(
                criterion_id="Q26.C1",
                question_id="Q26",
                status="scored",
                awarded_half_marks=6,
                max_half_marks=6,
                method="local_rule",
                evidence_region_ids=("reg_wrong",),  # dubious ref not in observations!
            ),
            CriterionDraft(
                criterion_id="Q35.C1",
                question_id="Q35",
                status="scored",
                awarded_half_marks=4,
                max_half_marks=4,
                method="local_rule",  # dubious: diagram scored without vision_provider
                evidence_region_ids=("reg_diag",),
            ),
        ]
        obs_map = {
            "Q26": self._obs("Q26", "V = 6.? V", atype="numerical", crop_refs=("crops/Q26.png",), region_ids=("reg_q26",)),
            "Q35": self._obs("Q35", "Circuit", atype="diagram", crop_refs=("crops/Q35.png",), region_ids=("reg_diag",)),
        }
        ev_map = {
            "Q26": AnswerEvidence(
                schema_version="1.0",
                script_ref="scr_1",
                answer_id="ans_Q26",
                question_id="Q26",
                answer_type="numerical",
                status="matched",
                raw_ocr_text="V = 6.? V",
                regions=(EvidenceRegion("reg_q26", 1, ((0, 0), (1, 0), (1, 1), (0, 1)), (0, 0, 1, 1), "V = 6.? V", 0.58, "text"),),
                crop_refs=("crops/Q26.png",),
            )
        }
        validation = [
            DraftValidationIssue("invalid_source_region_ownership", "Bad region", "Q26", "Q26.C1"),
        ]
        signals = find_disagreement(
            drafts,
            obs_map,
            validation,
            evidence_by_question=ev_map,
            script_meta={
                "binding_status": "held_identity_conflict",
                "blocks_release": True,
                "expected_pages": 4,
                "page_count": 2,
                "binding_decision": {"reasons": ["identity_conflict", "missing_page"]},
            },
            rubric=rubric,
        )
        sig_types = {s.signal_type for s in signals}
        self.assertIn("identity_conflict", sig_types)
        self.assertIn("missing_page", sig_types)
        self.assertIn("validation_invalid_source_region_ownership", sig_types)
        self.assertIn("dubious_source_reference", sig_types)
        self.assertIn("dubious_diagram_verification", sig_types)
        self.assertIn("unclear_numerical_symbol", sig_types)

        num_sig = next(s for s in signals if s.signal_type == "unclear_numerical_symbol")
        self.assertEqual(num_sig.crop_refs, ("crops/Q26.png",))
        self.assertIn("reg_wrong", num_sig.evidence_region_ids or ("reg_wrong",))

    def test_select_second_reads_prioritizes_impact_and_reserves_tutor_time(self) -> None:
        signals = [
            s
            for s in find_disagreement(
                [
                    CriterionDraft("Q1.C1", "Q1", "pending", None, 2, "tutor_review", ("r1",), review_reason="Ambiguous"),
                    CriterionDraft("Q26.C1", "Q26", "pending", None, 6, "tutor_review", ("r2",), review_reason="Unclear digit"),
                    CriterionDraft("Q30.C1", "Q30", "pending", None, 4, "tutor_review", ("r3",), review_reason="Partial"),
                ],
                {
                    "Q1": self._obs("Q1", "(A)?", atype="mcq", crop_refs=("crops/q1.png",), region_ids=("r1",)),
                    "Q26": self._obs("Q26", "6.?", atype="numerical", crop_refs=("crops/q26.png",), region_ids=("r2",)),
                    "Q30": self._obs("Q30", "Fe -> ?", atype="equation", crop_refs=("crops/q30.png",), region_ids=("r3",)),
                },
                [],
                script_meta={"binding_status": "held_identity_conflict", "blocks_release": True},
            )
        ]
        # 10s deadline with 6s reserved for tutor review -> 4s read budget -> max 2 calls (2s/call)
        plan = select_second_reads(
            signals,
            {"max_paid_calls": 5, "max_cost_micro_usd": 10000, "per_call_cost_micro_usd": 500, "avg_call_seconds": 2.0},
            deadline=10.0,
            tutor_reserve_seconds=6.0,
        )
        self.assertGreaterEqual(plan.reserved_tutor_seconds, 6.0)
        self.assertEqual(plan.estimated_calls, 2)
        selected_qids = [it.question_id for it in plan.selected]
        self.assertEqual(selected_qids, ["Q26", "Q30"])  # highest impact selected first; Q1 deferred
        deferred_reasons = {d["question_id"]: d["reason"] for d in plan.deferred}
        self.assertEqual(deferred_reasons[""], "non_readable_or_blocker")
        self.assertEqual(deferred_reasons["Q1"], "time_reserved_for_tutor")

    def test_reassess_selected_and_route_review_never_infer_correctness_from_agreement(self) -> None:
        rubric = RubricDraft(
            exam_id="ex_1",
            paper_document_id="doc_p",
            key_document_id="doc_k",
            expected_total_half_marks=6,
            questions=(
                QuestionRubric(
                    "Q26",
                    6,
                    criteria=(Criterion("Q26.C1", "Q26", None, "6.5 V", 6, accepted_phrases=("6.5 V",)),),
                ),
            ),
        )
        drafts = [
            CriterionDraft("Q26.C1", "Q26", "pending", None, 6, "tutor_review", ("r26",), review_reason="Unclear symbol")
        ]
        obs_map = {"Q26": self._obs("Q26", "6.?", atype="numerical", crop_refs=("crops/Q26.png",), region_ids=("r26",))}
        signals = find_disagreement(drafts, obs_map, [], rubric=rubric)
        plan = select_second_reads(signals, budget=2, deadline=None)

        # Even if provider agrees with first reading text, confidence is below numerical threshold (0.85)
        # AND unclear evidence never auto-clears purely from agreement.
        fake_gw = GatewayResult(
            status="succeeded",
            cache_key="ck_1",
            response_payload={
                "text": "6.?",
                "proposed_half_marks": 6,
                "confidence": 0.78,
                "rationale": "Looks similar",
            },
        )
        policy = GatewayPolicy(
            run_id="run_8",
            centre_id="ctr_1",
            max_paid_calls=2,
            max_cost_micro_usd=5000,
            rate_card=RateCard("rc1", "stub", "gemini-2.5-flash", 100, 200, 100),
        )
        scope = Scope("op_1", "ctr_1", Role.OPERATOR, Role.OPERATOR)
        pinned = {
            "Q26": {
                "question_prompt": "Find V",
                "criterion": {"criterion_id": "Q26.C1"},
                "regions": [{"region_id": "r26", "line_text": "6.?"}, {"region_id": "r_other", "line_text": "ignore"}],
                "first_reading": {"text": "6.?", "awarded_half_marks": None},
                "rubric_revision_id": "rr_1",
            }
        }

        class _Dummy:
            alias = "stub"

            def exists(self, *_args) -> bool:
                return False

        with patch("scoreclick.pipeline.verification.run_provider_call", return_value=fake_gw) as mock_gw:
            proposals = reassess_selected(
                plan,
                pinned,
                provider=_Dummy(),  # type: ignore[arg-type]
                scope=scope,
                policy=policy,
                db=_Dummy(),  # type: ignore[arg-type]
                storage=_Dummy(),  # type: ignore[arg-type]
            )
            # Only the needed source region ("r26") was sent, never "r_other"
            sent_req = mock_gw.call_args.args[1]
            self.assertEqual([r["region_id"] for r in sent_req.payload["regions"]], ["r26"])

        self.assertEqual(len(proposals), 1)
        self.assertIsNotNone(proposals[0].second_reading)
        self.assertTrue(proposals[0].route_to_tutor)

        # Even if we force a high-confidence agreed proposal on unclear_numerical_symbol,
        # route_review still refuses to infer correctness purely from agreement.
        agreed_prop = proposals[0].__class__(
            proposal_id=proposals[0].proposal_id,
            signal_id=proposals[0].signal_id,
            question_id=proposals[0].question_id,
            criterion_id=proposals[0].criterion_id,
            region_ids=proposals[0].region_ids,
            crop_refs=proposals[0].crop_refs,
            first_reading=proposals[0].first_reading,
            second_reading={"text": "6.?", "proposed_half_marks": 6, "confidence": 0.92},
            proposed_half_marks=6,
            confidence=0.92,
            agreed=True,
            resolved=True,
            route_to_tutor=False,
        )
        items = route_review(
            ScoreDraft(0, 6, True, ("Q26",), {}, ()),
            signals,
            RoutingPolicy(),
            proposals=[agreed_prop],
            observations=obs_map,
            rubric=rubric,
            centre_id="ctr_1",
            batch_id="bat_1",
            script_revision_id="srev_1",
            rubric_revision_id="rr_1",
        )
        self.assertEqual(items.total_count, 1)
        self.assertEqual(items.items[0].crop_refs, ("crops/Q26.png",))
        self.assertIsNotNone(items.items[0].first_reading)
        self.assertIsNotNone(items.items[0].second_reading)

    def test_summarize_run_usage_omits_script_content(self) -> None:
        rubric = RubricDraft(
            exam_id="ex_1",
            paper_document_id="doc_p",
            key_document_id="doc_k",
            expected_total_half_marks=6,
            questions=(QuestionRubric("Q26", 6, criteria=(Criterion("Q26.C1", "Q26", None, "6.5", 6),)),),
        )
        obs = {"Q26": self._obs("Q26", "SECRET_STUDENT_ANSWER_TEXT_999", atype="numerical")}
        signals = find_disagreement(
            [CriterionDraft("Q26.C1", "Q26", "pending", None, 6, "tutor_review")],
            obs,
            [],
            rubric=rubric,
        )
        items = route_review([], signals, RoutingPolicy(), observations=obs, rubric=rubric)
        usage = summarize_run_usage(
            {
                "run_id": "run_tel_1",
                "centre_id": "ctr_1",
                "elapsed_seconds": 1.25,
                "input_tokens": 500,
                "output_tokens": 120,
                "image_count": 2,
                "provider_calls": 1,
                "retries": 0,
                "review_items": items.items,
            }
        )
        serialized = json.dumps(usage.to_dict())
        self.assertEqual(usage.latency_ms, 1250)
        self.assertEqual(usage.input_tokens, 500)
        self.assertEqual(usage.output_tokens, 120)
        self.assertEqual(usage.provider_calls, 1)
        self.assertEqual(usage.human_checks, 1)
        self.assertNotIn("SECRET_STUDENT_ANSWER_TEXT_999", serialized)


if __name__ == "__main__":
    unittest.main()
