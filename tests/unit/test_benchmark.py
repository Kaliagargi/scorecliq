"""Unit tests for Stage 12 real-script benchmark, splits, variants, metrics, workflow, and manual comparison."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from scoreclick.cli.main import run_benchmark_evaluate
from scoreclick.core.errors import EXIT_BLOCKED_PREREQUISITE, EXIT_OK, InvalidInputError
from scoreclick.pipeline.benchmark import (
    compare_with_manual,
    compute_quality_metrics,
    load_reference_labels,
    measure_batch_workflow,
    run_benchmark_variant,
    split_by_exam,
)
from scoreclick.pipeline.rubric import Criterion, QuestionRubric, RubricDraft


def _bench_rubric(exam_id: str) -> dict:
    return RubricDraft(
        exam_id=exam_id,
        paper_document_id="doc_p",
        key_document_id="doc_k",
        expected_total_half_marks=14,
        questions=(
            QuestionRubric(
                "Q1",
                2,
                criteria=(Criterion("Q1.C1", "Q1", None, "Option (A)", 2, accepted_phrases=("(A)",)),),
            ),
            QuestionRubric(
                "Q26",
                6,
                criteria=(
                    Criterion(
                        "Q26.C1",
                        "Q26",
                        None,
                        "6.5 V",
                        6,
                        accepted_phrases=("6.5 V",),
                    ),
                ),
            ),
            QuestionRubric(
                "Q35",
                6,
                criteria=(Criterion("Q35.C1", "Q35", None, "Labelled nephron diagram", 6, required_relationships=("gl->bowman",)),),
            ),
        ),
    ).to_dict()


class TestBenchmarkUnit(unittest.TestCase):
    def _sample_inputs(self) -> tuple[list[dict], list[dict], dict[str, str]]:
        exams = [
            {"exam_id": "ex_dev", "exam_revision_id": "er_dev_1", "rubric": _bench_rubric("ex_dev")},
            {"exam_id": "ex_hold", "exam_revision_id": "er_hold_1", "rubric": _bench_rubric("ex_hold")},
        ]
        labels = [
            {
                "source_kind": "real_script",
                "script_id": "real_s1",
                "content_sha256": "sha_real_1",
                "exam_id": "ex_dev",
                "question_id": "Q1",
                "question_type": "mcq",
                "scan_quality": "clean",
                "teacher_half_marks": 2,
                "max_half_marks": 2,
                "criterion_marks": {"Q1.C1": 2},
                "matching_evidence": "(A)",
                "ocr_text": "(A)",
                "review_disposition": "matched",
                "useful_feedback": True,
            },
            {
                "source_kind": "real_script",
                "script_id": "real_s2",
                "content_sha256": "sha_real_2",
                "exam_id": "ex_hold",
                "question_id": "Q1",
                "question_type": "mcq",
                "scan_quality": "clean",
                "teacher_half_marks": 2,
                "max_half_marks": 2,
                "criterion_marks": {"Q1.C1": 2},
                "matching_evidence": "(A)",
                "ocr_text": "(A)",
                "review_disposition": "matched",
                "useful_feedback": True,
            },
            {
                "source_kind": "real_script",
                "script_id": "real_s2",
                "content_sha256": "sha_real_2",
                "exam_id": "ex_hold",
                "question_id": "Q26",
                "question_type": "numerical",
                "scan_quality": "low_contrast",
                "teacher_half_marks": 6,
                "second_marker_half_marks": 4,  # unresolved teacher disagreement preserved!
                "disagreement_note": "Unclear unit vs digit",
                "max_half_marks": 6,
                "criterion_marks": {"Q26.C1": 6},
                "matching_evidence": "6.5 V",
                "ocr_text": "6.? V",
                "crop_refs": ["crops/q26.png"],
                "review_disposition": "matched",
                "critical_item": True,
                "useful_feedback": True,
            },
            {
                "source_kind": "real_script",
                "script_id": "real_s2",
                "content_sha256": "sha_real_2",
                "exam_id": "ex_hold",
                "question_id": "Q35",
                "question_type": "diagram",
                "scan_quality": "clean",
                "teacher_half_marks": 6,
                "max_half_marks": 6,
                "criterion_marks": {"Q35.C1": 6},
                "matching_evidence": "Labelled bowman capsule",
                "ocr_text": "Nephron diagram",
                "crop_refs": ["crops/q35.png"],
                "diagram_links": [{"label": "gl", "target": "bowman", "direction": "in"}],
                "review_disposition": "matched",
                "useful_feedback": True,
            },
        ]
        splits = {"ex_dev": "development", "ex_hold": "holdout"}
        return exams, labels, splits

    def test_load_split_variant_comparison_and_metrics(self) -> None:
        exams, labels, splits = self._sample_inputs()

        # Synthetic source_kind rejected
        with self.assertRaises(InvalidInputError):
            load_reference_labels(exams, [{**labels[0], "source_kind": "synthetic"}])

        dataset = load_reference_labels(exams, labels)
        self.assertEqual(len(dataset.teacher_disagreements), 1)

        # Reject duplicate exam revision across splits & duplicate script hash crossing split
        with self.assertRaises(InvalidInputError):
            split_by_exam(
                load_reference_labels(
                    [{"exam_id": "ex_dev", "exam_revision_id": "same_rev"}, {"exam_id": "ex_hold", "exam_revision_id": "same_rev"}],
                    labels,
                ),
                splits,
            )
        with self.assertRaises(InvalidInputError):
            dup_labels = [*labels, {**labels[1], "exam_id": "ex_dev", "exam_revision_id": "er_dev_1"}]
            split_by_exam(load_reference_labels(exams, dup_labels), splits)

        ev_split = split_by_exam(dataset, splits)

        # Variant 1: text-only baseline keeps Q35 diagram pending & computes coverage
        pred_text = run_benchmark_variant(ev_split, {"variant": "paddle_text_only"}, split_name="holdout")
        self.assertEqual(pred_text.visual_coverage["covered"], 0)
        self.assertEqual(pred_text.visual_coverage["total_visual"], 1)

        # Variant 2: selective vision fixes Q26 & covers Q35 diagram
        def _vision_pred(lbl, _qrub):
            return lbl.teacher_half_marks, False, 1, 250

        pred_vis = run_benchmark_variant(
            ev_split,
            {"variant": "paddle_plus_selective_vision", "baseline_predictions": pred_text.baseline_reference},
            split_name="holdout",
            adapters={"vision_predictor": _vision_pred},
        )
        self.assertEqual(pred_vis.visual_coverage["covered"], 1)
        self.assertEqual(pred_vis.errors_corrected_by_vision, 2)
        self.assertEqual(pred_vis.errors_introduced_by_vision, 0)
        self.assertGreater(pred_vis.provider_calls, 0)

        metrics = compute_quality_metrics(dataset, pred_vis)
        self.assertEqual(metrics.exact_question_agreement["numerator"], 3)
        self.assertEqual(metrics.exact_question_agreement["denominator"], 3)
        self.assertEqual(metrics.unflagged_errors["numerator"], 0)
        self.assertFalse(metrics.by_question_type["mcq"]["verified"])  # < 5 examples remains unverified

    def test_workflow_manual_comparison_and_cli_missing_input_block(self) -> None:
        wf_missing = measure_batch_workflow(
            {"total_complete_scripts": 10, "released_before_next_test": 9},
            {"scanning_minutes": 10.0, "setup_minutes": 5.0},  # missing review, release, turnaround
        )
        self.assertIsNone(wf_missing.total_active_tutor_minutes)
        self.assertEqual(wf_missing.next_test_misses, 1)
        self.assertIn("review_minutes", wf_missing.missing_timings)

        wf_full = measure_batch_workflow(
            {"total_complete_scripts": 10, "released_before_next_test": 10},
            {
                "scanning_minutes": 10.0,
                "setup_minutes": 5.0,
                "review_minutes": 30.0,
                "release_minutes": 5.0,
                "elapsed_turnaround_minutes": 120.0,
                "manual_founder_interventions": 0,
            },
        )
        cmp_res = compare_with_manual(
            {"total_active_tutor_minutes": 100.0, "paper_max_half_marks": 160},
            {"workflow": wf_full, "paper_max_half_marks": 160, "wrong_associations": 0, "unreviewed_material_errors": 0},
        )
        self.assertEqual(cmp_res.time_reduction_pct, 50.0)
        self.assertTrue(cmp_res.meets_30pct_target)
        self.assertTrue(cmp_res.pilot_gates["all_complete_returned_before_next_test"])

        # CLI `benchmark evaluate`: blocked on missing real inputs; ok when present
        with tempfile.TemporaryDirectory() as tmp:
            case_dir = Path(tmp) / "pilot-bench"
            case_dir.mkdir()
            code_blk, blk_payload = run_benchmark_evaluate(case_dir)
            self.assertEqual(code_blk, EXIT_BLOCKED_PREREQUISITE)
            self.assertEqual(blk_payload["status"], "blocked")

            exams, labels, splits = self._sample_inputs()
            (case_dir / "benchmark").mkdir()
            (case_dir / "benchmark" / "gold-labels.json").write_text(
                json.dumps({"exams": exams, "labels": labels}), encoding="utf-8"
            )
            (case_dir / "benchmark" / "split-assignments.json").write_text(json.dumps(splits), encoding="utf-8")
            code_ok, ok_payload = run_benchmark_evaluate(case_dir)
            self.assertEqual(code_ok, EXIT_OK)
            self.assertEqual(ok_payload["status"], "evaluated")
            self.assertEqual(ok_payload["counts"]["holdout_labels"], 3)


if __name__ == "__main__":
    unittest.main()
