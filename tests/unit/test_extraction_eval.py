"""Unit tests for Stage 06A extraction reference, split isolation, comparison, and gate."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from scoreclick.core.errors import InvalidInputError
from scoreclick.gateway import GatewayPolicy, RateCard
from scoreclick.pipeline.extraction_eval import (
    AcceptancePolicy,
    ExtractionReport,
    StrategyMetrics,
    adjudicate_extraction_impact,
    check_extraction_gate,
    compare_extraction,
    create_extraction_split,
    evaluate_extraction_variants,
    load_extraction_reference,
    read_visible_answer,
)


class TestExtractionEvalUnit(unittest.TestCase):
    def _write_jsonl(self, path: Path, rows: list[dict]) -> None:
        path.write_text(
            "".join(json.dumps(r) + "\n" for r in rows),
            encoding="utf-8",
        )

    def test_split_rejects_cross_split_scripts_and_isolates_holdout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ref_path = Path(tmp) / "extraction-reference.jsonl"
            self._write_jsonl(
                ref_path,
                [
                    {
                        "exam_id": "ex_dev",
                        "script_id": "scr_1",
                        "question_id": "Q1",
                        "region_ids": ["r1"],
                        "question_type": "mcq",
                        "visible_text": "(A)",
                        "reading_order": ["r1"],
                        "legibility": "clear",
                    },
                    {
                        "exam_id": "ex_hold",
                        "script_id": "scr_2",
                        "question_id": "Q1",
                        "region_ids": ["r2"],
                        "question_type": "theory",
                        "visible_text": "Ohm law",
                        "reading_order": ["r2"],
                        "legibility": "clear",
                    },
                ],
            )
            gold = load_extraction_reference(None, ref_path)
            split = create_extraction_split(gold, {"ex_dev": "development", "ex_hold": "holdout"})
            self.assertEqual([r.script_id for r in split.get_tuning_records()], ["scr_1"])
            self.assertEqual([r.script_id for r in split.get_records("holdout")], ["scr_2"])

            # Duplicate script_id across splits rejected
            self._write_jsonl(
                ref_path,
                [
                    {
                        "exam_id": "ex_dev",
                        "script_id": "scr_DUP",
                        "question_id": "Q1",
                        "region_ids": ["r1"],
                        "question_type": "mcq",
                        "visible_text": "(A)",
                        "reading_order": ["r1"],
                        "legibility": "clear",
                    },
                    {
                        "exam_id": "ex_hold",
                        "script_id": "scr_DUP",
                        "question_id": "Q1",
                        "region_ids": ["r2"],
                        "question_type": "theory",
                        "visible_text": "Ohm law",
                        "reading_order": ["r2"],
                        "legibility": "clear",
                    },
                ],
            )
            bad_gold = load_extraction_reference(None, ref_path)
            with self.assertRaises(InvalidInputError):
                create_extraction_split(bad_gold, {"ex_dev": "development", "ex_hold": "holdout"})

    def test_compare_adjudicate_and_extraction_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ref_path = Path(tmp) / "extraction-reference.jsonl"
            self._write_jsonl(
                ref_path,
                [
                    {
                        "exam_id": "ex_h",
                        "script_id": "scr_h1",
                        "question_id": "Q1",
                        "region_ids": ["r1"],
                        "question_type": "mcq",
                        "visible_text": "(A)",
                        "reading_order": ["r1"],
                        "legibility": "clear",
                    },
                    {
                        "exam_id": "ex_h",
                        "script_id": "scr_h1",
                        "question_id": "Q2",
                        "region_ids": ["r2"],
                        "question_type": "equation",
                        "visible_text": "2H2 + O2 -> 2H2O",
                        "equation_tokens": [
                            {"token": "2H2", "role": "reactant"},
                            {"token": "O2", "role": "reactant"},
                            {"token": "2H2O", "role": "product"},
                        ],
                        "reading_order": ["r2"],
                        "legibility": "clear",
                    },
                    {
                        "exam_id": "ex_h",
                        "script_id": "scr_h1",
                        "question_id": "Q3",
                        "region_ids": ["r3"],
                        "question_type": "diagram",
                        "visible_text": "Nephron",
                        "diagram_links": [{"label": "Bowman capsule", "target": "cup", "direction": "left"}],
                        "reading_order": ["r3"],
                        "legibility": "clear",
                    },
                ],
            )
            gold = load_extraction_reference(None, ref_path)
            split = create_extraction_split(gold, {"ex_h": "holdout"})

            # Simulate page-only OCR corrupting equation tokens without flagging
            def weak_ocr(q, crops):
                if q["question_type"] == "equation":
                    return {
                        "verbatim_text": "H2 + O2 -> H2O",
                        "equation_tokens": [{"token": "H2", "role": "reactant"}],
                        "legibility": "clear",
                        "flagged_for_review": False,
                    }
                return {
                    "verbatim_text": crops[0]["ocr_text"],
                    "equation_tokens": q.get("equation_tokens", []),
                    "diagram_links": q.get("diagram_links", []),
                    "legibility": "clear",
                    "flagged_for_review": False,
                }

            policy = GatewayPolicy(
                run_id="run_06a_unit",
                centre_id="ctr_1",
                max_paid_calls=0,
                max_cost_micro_usd=0,
                rate_card=RateCard("rc1", "stub", "vision", 100, 400, 250),
            )
            report = evaluate_extraction_variants(
                split,
                ["paddleocr_page", "paddleocr_plus_vision"],
                policy,
                split_name="holdout",
                local_ocr_by_strategy={"paddleocr_page": weak_ocr},
                review_minutes_by_strategy={"paddleocr_page": 5.0, "paddleocr_plus_vision": 4.0},
            )

            # Page-only fails gate due to unflagged equation error
            gate_page = check_extraction_gate(
                report,
                AcceptancePolicy(primary_strategy="paddleocr_page", max_tutor_review_minutes=10.0),
            )
            self.assertFalse(gate_page.passed)
            self.assertIn("unflagged mark-changing error", gate_page.blockers[0])

            # Plus-vision passes gate and flags under-covered types (theory, numerical) as unverified
            gate_vis = check_extraction_gate(
                report,
                AcceptancePolicy(
                    primary_strategy="paddleocr_plus_vision",
                    max_tutor_review_minutes=10.0,
                    min_samples_per_type={"mcq": 1, "equation": 1, "diagram": 1, "theory": 2, "numerical": 2},
                ),
            )
            self.assertTrue(gate_vis.passed)
            self.assertEqual(set(gate_vis.unverified_question_types), {"numerical", "theory"})

            # Disputed discrepancy kept pending blocks gate
            discs = compare_extraction(gold.records, [
                read_visible_answer(
                    {
                        "exam_id": "ex_h",
                        "script_id": "scr_h1",
                        "question_id": "Q1",
                        "question_type": "mcq",
                    },
                    [{"region_id": "r1", "page_number": 1, "ocr_text": "(B)"}],
                    "paddleocr_page",
                )
            ])
            impact = adjudicate_extraction_impact(
                discs,
                None,
                "tutor_1",
                decisions={discs[0].discrepancy_id: {"status": "pending", "notes": "Disputed mark"}},
            )
            self.assertEqual(impact.pending_disputes_count, 1)

            disputed_report = ExtractionReport(
                split_name="holdout",
                mode="replay",
                script_count=1,
                strategies={
                    "paddleocr_plus_vision": StrategyMetrics(
                        strategy="paddleocr_plus_vision",
                        total_items=1,
                        denominators_by_type={"mcq": 1},
                        wrong_student_associations=0,
                        wrong_page_associations=0,
                        wrong_question_associations=0,
                        unflagged_critical_errors=0,
                        flagged_errors=0,
                        pending_disputes=1,
                        review_minutes=2.0,
                        rescan_recovery_count=0,
                        paid_attempts=0,
                        cost_micro_usd=0,
                        discrepancies=(),
                        impact_labels=impact.labels,
                    )
                },
                pilot_caveat="",
            )
            gate_disputed = check_extraction_gate(disputed_report, AcceptancePolicy())
            self.assertFalse(gate_disputed.passed)


if __name__ == "__main__":
    unittest.main()
