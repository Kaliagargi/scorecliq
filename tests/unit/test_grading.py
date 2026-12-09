"""Unit tests for Stage 07 criterion grading assessors, validators, and aggregation."""

from __future__ import annotations

import unittest

from scoreclick.core.domain import AnswerDisposition
from scoreclick.pipeline.answer_mapping import AnswerMap, MappedAnswer, Region
from scoreclick.pipeline.exam_intake import QuestionItem
from scoreclick.pipeline.grading import (
    CriterionDraft,
    Observations,
    aggregate_marks,
    assess_diagram,
    assess_equation,
    assess_numerical,
    assess_objective,
    assess_theory,
    build_grading_input,
    parse_chemical_equation,
    select_unchanged_criteria,
    validate_criterion_drafts,
)
from scoreclick.pipeline.rubric import Criterion, QuestionRubric, RubricDraft


class TestGradingUnit(unittest.TestCase):
    def _obs(
        self,
        qid: str,
        text: str,
        *,
        status: str = "matched",
        atype: str = "theory",
        crossed_out: bool = False,
        alternatives: tuple[str, ...] = (),
        diagram_links: tuple[dict[str, str], ...] = (),
    ) -> Observations:
        return Observations(
            answer_id=f"ans_{qid}",
            question_id=qid,
            answer_status=status,
            answer_type=atype,
            text=text,
            alternatives=alternatives,
            equation_tokens=(),
            diagram_links=diagram_links,
            region_ids=(f"reg_{qid}",),
            crop_refs=(f"crops/{qid}.png",),
            crossed_out=crossed_out,
            needs_review=(status == "needs_review"),
            review_reason=None,
            second_read_attempted=False,
            second_read_text=None,
            evidence_hash="eh_1",
            criterion_hashes={},
        )

    def test_objective_and_theory_with_negation_and_selective_invalidation(self) -> None:
        q1 = QuestionItem("Q1", "Q1", "Choose option (A) or (B)", 2)
        r1 = QuestionRubric("Q1", 2, criteria=(Criterion("Q1.C1", "Q1", None, "Option (A)", 2, accepted_phrases=("(A)",)),))

        ok_mcq = assess_objective(q1, self._obs("Q1", "(A)", atype="mcq"), r1)
        self.assertEqual(ok_mcq[0].awarded_half_marks, 2)

        multi_mcq = assess_objective(q1, self._obs("Q1", "(A) and (B)", atype="mcq"), r1)
        self.assertEqual(multi_mcq[0].status, "needs_review")

        # Theory: negation detected -> NOT awarded by keyword match
        q2 = QuestionItem("Q2", "Q2", "State Ohm law", 4)
        r2 = QuestionRubric(
            "Q2",
            4,
            criteria=(
                Criterion(
                    "Q2.C1",
                    "Q2",
                    None,
                    "V directly proportional to I",
                    4,
                    accepted_phrases=("directly proportional",),
                    required_relationships=("directly proportional",),
                ),
            ),
        )
        neg_res = assess_theory(
            q2, self._obs("Q2", "Potential difference is not directly proportional to current."), r2
        )
        self.assertEqual(neg_res[0].status, "pending")
        self.assertIsNone(neg_res[0].awarded_half_marks)

        pos_res = assess_theory(
            q2, self._obs("Q2", "Potential difference is directly proportional to current."), r2
        )
        self.assertEqual(pos_res[0].status, "scored")
        self.assertEqual(pos_res[0].awarded_half_marks, 4)

        # Selective invalidation keeps unchanged criteria when criterion/evidence hashes match
        g_in = build_grading_input(
            q2,
            r2,
            {"answer_id": "a1", "raw_ocr_text": "hello", "regions": [{"region_id": "r1"}]},
        )
        self.assertTrue(g_in.student_text_is_untrusted_data)
        prior = [
            CriterionDraft(
                criterion_id="Q2.C1",
                question_id="Q2",
                status="scored",
                awarded_half_marks=4,
                max_half_marks=4,
                method="local_rule",
                criterion_hash=g_in.criterion_hashes["Q2.C1"],
                evidence_hash=g_in.evidence_hash,
            )
        ]
        reusable, stale = select_unchanged_criteria(prior, g_in)
        self.assertEqual(len(reusable), 1)
        self.assertEqual(stale, [])

    def test_numerical_units_and_follow_through(self) -> None:
        q = QuestionItem("Q3", "Q3", "Calculate resistance when V=10V and I=2A", 4)
        rubric = QuestionRubric(
            "Q3",
            4,
            unit_policy="required_half_mark",
            follow_through_policy="explicit_criteria",
            criteria=(
                Criterion("Q3.C1", "Q3", None, "Formula R = V / I", 2, accepted_phrases=("R = V / I",)),
                Criterion("Q3.C2", "Q3", None, "Result 5 ohm", 2, accepted_phrases=("5 ohm",), follow_through_from="Q3.C1"),
            ),
        )
        # Correct formula and 5 ohm -> 4/4 half-marks
        good = assess_numerical(q, self._obs("Q3", "R = V / I\nR = 10 / 2 = 5 ohm", atype="numerical"), rubric)
        self.assertEqual([d.awarded_half_marks for d in good], [2, 2])

        # Missing unit with required_half_mark -> 1 half-mark withheld from Q3.C2
        no_unit = assess_numerical(q, self._obs("Q3", "R = V / I\nR = 10 / 2 = 5", atype="numerical"), rubric)
        self.assertEqual([d.awarded_half_marks for d in no_unit], [2, 1])

        # Wrong formula/upstream slip, but consistent arithmetic follow-through -> Q3.C2 gets follow-through!
        ft = assess_numerical(q, self._obs("Q3", "R = 10 * 2 = 20 ohm", atype="numerical"), rubric)
        self.assertEqual(ft[0].status, "pending")
        self.assertEqual(ft[1].awarded_half_marks, 2)

    def test_equation_atom_charge_balance_and_state_symbols(self) -> None:
        parsed_ca = parse_chemical_equation("Ca(OH)2(aq) + 2HCl(aq) -> CaCl2(aq) + 2H2O(l)")
        self.assertIsNotNone(parsed_ca)
        self.assertTrue(parsed_ca["atom_balanced"])
        self.assertTrue(parsed_ca["charge_balanced"])
        self.assertTrue(parsed_ca["has_state_symbols"])

        parsed_ion = parse_chemical_equation("Fe^2+(aq) + 2e- -> Fe(s)")
        self.assertIsNotNone(parsed_ion)
        self.assertTrue(parsed_ion["atom_balanced"])
        self.assertTrue(parsed_ion["charge_balanced"])

        q = QuestionItem("Q4", "Q4", "Write balanced equation with state symbols", 4)
        rubric = QuestionRubric(
            "Q4",
            4,
            state_symbol_policy="required_half_mark",
            criteria=(
                Criterion("Q4.C1", "Q4", None, "Balanced equation: 2H2 + O2 -> 2H2O", 3),
                Criterion("Q4.C2", "Q4", None, "State symbols", 1),
            ),
        )
        res_ok = assess_equation(
            q, self._obs("Q4", "2H2(g) + O2(g) -> 2H2O(l)", atype="equation"), rubric
        )
        self.assertEqual([d.awarded_half_marks for d in res_ok], [3, 1])

        res_no_state = assess_equation(
            q, self._obs("Q4", "2H2 + O2 -> 2H2O", atype="equation"), rubric
        )
        self.assertEqual([d.awarded_half_marks for d in res_no_state], [3, 0])

        # Alternative glyph reading altering balance -> needs_review
        res_amb = assess_equation(
            q,
            self._obs("Q4", "2H2 + O2 -> 2H2O", atype="equation", alternatives=("H2 + O2 -> 2H2O",)),
            rubric,
        )
        self.assertEqual(res_amb[0].status, "needs_review")

    def test_diagram_text_alone_insufficient_and_validation_plus_aggregation(self) -> None:
        q5 = QuestionItem("Q5", "Q5", "Draw labelled nephron", 4)
        r5 = QuestionRubric(
            "Q5",
            4,
            criteria=(
                Criterion("Q5.C1", "Q5", None, "Bowman capsule label", 4, required_relationships=("bowman->cup",)),
            ),
        )
        # No diagram_links / vision -> text alone routes to review
        no_links = assess_diagram(q5, ("crops/q5.png",), r5, observations=self._obs("Q5", "Bowman capsule", atype="diagram"))
        self.assertEqual(no_links[0].status, "needs_review")

        with_links = assess_diagram(
            q5,
            ("crops/q5.png",),
            r5,
            observations=self._obs(
                "Q5",
                "Bowman capsule",
                atype="diagram",
                diagram_links=({"label": "Bowman", "target": "cup", "direction": "left"},),
            ),
        )
        self.assertEqual(with_links[0].status, "scored")
        self.assertEqual(with_links[0].awarded_half_marks, 4)

        # Validation catches region ownership, blank credit, incompatible alternative group, and bounds
        rubric_full = RubricDraft(
            exam_id="ex_v",
            paper_document_id="dp",
            key_document_id="dk",
            expected_total_half_marks=6,
            questions=(
                QuestionRubric(
                    "Q1",
                    4,
                    criteria=(
                        Criterion("Q1.C1", "Q1", None, "M1", 2, alternative_group_id="ALT1"),
                        Criterion("Q1.C2", "Q1", None, "M2", 2, alternative_group_id="ALT1"),
                        Criterion("Q1.C3", "Q1", None, "M3", 2),
                    ),
                ),
                QuestionRubric("Q2.A", 2, choice_group_id="CG2", option_label="A", criteria=(Criterion("Q2.A.C1", "Q2.A", None, "A", 2),)),
                QuestionRubric("Q2.B", 2, choice_group_id="CG2", option_label="B", criteria=(Criterion("Q2.B.C1", "Q2.B", None, "B", 2),)),
            ),
        )
        reg_q1 = Region("reg_q1", 1, 0, "text", (0, 0, 1, 1), (), "ans", 0.9, {})
        amap = AnswerMap(
            script_id="s1",
            exam_id="ex_v",
            answers_by_question={"Q1": MappedAnswer("Q1", (reg_q1,))},
            unassigned_regions=(),
            ambiguous_choice_groups=(),
            dispositions={"Q1": AnswerDisposition.MATCHED, "Q2.A": AnswerDisposition.CONFIRMED_BLANK, "Q2.B": AnswerDisposition.MATCHED},
        )
        bad_drafts = [
            CriterionDraft("Q1.C1", "Q1", "scored", 2, 2, "local_rule", ("reg_q1",), alternative_group_id="ALT1"),
            CriterionDraft("Q1.C2", "Q1", "scored", 2, 2, "local_rule", ("reg_wrong",), alternative_group_id="ALT1"),
            CriterionDraft("Q2.A.C1", "Q2.A", "scored", 2, 2, "local_rule", ()),
        ]
        val_issues = validate_criterion_drafts(bad_drafts, rubric_full, amap)
        codes = {i.code for i in val_issues}
        self.assertIn("invalid_source_region_ownership", codes)
        self.assertIn("credit_on_confirmed_blank", codes)
        self.assertIn("incompatible_alternative_awards", codes)

        # Clean aggregation respects alternative group cap and OR resolution
        good_drafts = [
            CriterionDraft("Q1.C1", "Q1", "scored", 2, 2, "local_rule", ("reg_q1",), alternative_group_id="ALT1"),
            CriterionDraft("Q1.C2", "Q1", "scored", 0, 2, "local_rule", ("reg_q1",), alternative_group_id="ALT1"),
            CriterionDraft("Q1.C3", "Q1", "scored", 2, 2, "local_rule", ("reg_q1",)),
            CriterionDraft("Q2.A.C1", "Q2.A", "scored", 0, 2, "blank"),
            CriterionDraft("Q2.B.C1", "Q2.B", "scored", 2, 2, "local_rule"),
        ]
        score = aggregate_marks(good_drafts, rubric_full)
        self.assertFalse(score.provisional)
        self.assertEqual(score.total_half_marks, 6)


if __name__ == "__main__":
    unittest.main()
