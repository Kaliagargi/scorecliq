"""Unit tests for Stage 03 rubric drafting, tutor edits, and validation rules."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from scoreclick.pipeline.exam_intake import (
    ExamDraft,
    KeyEntry,
    KeyMapping,
    QuestionItem,
    QuestionPart,
    SourceRegion,
)
from scoreclick.pipeline.rubric import (
    Criterion,
    QuestionRubric,
    RubricDraft,
    apply_rubric_edits,
    draft_criteria,
    validate_rubric,
)


def _sample_exam_and_key() -> tuple[ExamDraft, KeyMapping]:
    reg = SourceRegion(1, (0.1, 0.1, 0.9, 0.2), {"origin": "top_left"})
    questions = [
        QuestionItem("Q1", "Q1", "Define Ohm law and state its unit.", 4, source_regions=(reg,)),
        QuestionItem("Q2.A", "Q2A", "Write balanced chemical equation for electrolysis.", 4, choice_group_id="CG_Q2", option_label="A", source_regions=(reg,)),
        QuestionItem("Q2.B", "Q2B", "Explain chlor-alkali reaction.", 4, choice_group_id="CG_Q2", option_label="B", source_regions=(reg,)),
        QuestionItem(
            "Q3",
            "Q3",
            "Case study question",
            4,
            parts=(
                QuestionPart("Q3.a", "a", "State observation.", 2, (reg,)),
                QuestionPart("Q3.b", "b", "Explain reason.", 2, (reg,)),
            ),
            source_regions=(reg,),
        ),
    ]
    # Add Q4..Q75 to sum to 160 half-marks cleanly: Q1(4) + CG_Q2(4) + Q3(4) = 12, need 148 more = 74 * 2
    for idx in range(4, 78):
        questions.append(QuestionItem(f"Q{idx}", f"Q{idx}", f"Short question {idx}", 2, source_regions=(reg,)))

    draft = ExamDraft(
        exam_id="ex_rub_1",
        paper_document_id="doc_p1",
        advertised_total_half_marks=160,
        questions=tuple(questions),
    )

    matched = [
        KeyEntry("Q1", "Q1", None, "V proportional to I; unit is ohm", 4, reg, True),
        KeyEntry("Q2A", "Q2.A", None, "2H2O -> 2H2 + O2", 4, reg, True),
        KeyEntry("Q3.a", "Q3", "Q3.a", "Colour changes to blue", 2, reg, True),
        KeyEntry("Q3.b", "Q3", "Q3.b", "Copper sulphate forms", 2, reg, True),
    ]
    for idx in range(4, 78):
        matched.append(KeyEntry(f"Q{idx}", f"Q{idx}", None, f"Answer {idx}", 2, reg, True))

    # Deliberately omit Q2.B from key to verify missing_key open issue
    mapping = KeyMapping(
        exam_id="ex_rub_1",
        key_document_id="doc_k1",
        matched_entries=tuple(matched),
        unmatched_entries=(),
        questions_missing_key=("Q2.B",),
    )
    return draft, mapping


class TestRubricUnit(unittest.TestCase):
    def test_draft_requires_resolving_open_issues_before_validation_passes(self) -> None:
        exam_draft, key_mapping = _sample_exam_and_key()
        rubric_draft = draft_criteria(exam_draft, key_mapping, expected_total_half_marks=160)

        self.assertGreater(len(rubric_draft.open_issues), 0)
        issue_categories = {i.category for i in rubric_draft.open_issues}
        self.assertIn("missing_key", issue_categories)
        self.assertIn("unit_policy", issue_categories)
        self.assertIn("state_symbol_policy", issue_categories)

        # Unresolved issues block validation
        unres_report = validate_rubric(rubric_draft)
        self.assertTrue(unres_report.has_errors)
        self.assertIn("unresolved_open_issue", {i.code for i in unres_report.issues})

        # Resolve all open issues via review file
        template = rubric_draft.to_review_template()
        for item in template["resolved_issues"]:
            item["resolution"] = "accepted"
            item["notes"] = "Confirmed by tutor"

        with tempfile.TemporaryDirectory() as tmp:
            rev_path = Path(tmp) / "rubric-review.json"
            rev_path.write_text(json.dumps(template), encoding="utf-8")
            edited = apply_rubric_edits(rubric_draft, rev_path, "tutor_anjali")

        self.assertTrue(all(i.resolved and i.resolved_by == "tutor_anjali" for i in edited.open_issues))
        self.assertEqual(len(edited.resolution_history), len(edited.open_issues))

        valid_report = validate_rubric(edited)
        self.assertFalse(valid_report.has_errors, msg=str([i.to_dict() for i in valid_report.issues]))
        self.assertEqual(valid_report.min_path_half_marks, 160)
        self.assertEqual(valid_report.max_path_half_marks, 160)

    def test_validate_rubric_checks_capacity_alternatives_follow_through_and_or(self) -> None:
        bad_draft = RubricDraft(
            exam_id="ex_bad_rub",
            paper_document_id="doc_p",
            key_document_id="doc_k",
            expected_total_half_marks=10,
            questions=(
                QuestionRubric(
                    question_id="Q1",
                    max_half_marks=4,
                    follow_through_policy="none",
                    criteria=(
                        Criterion("Q1.C1", "Q1", None, "Formula", 2),
                        # Error: follow_through_from set while policy == 'none' + capacity mismatch (2+4=6 != 4)
                        Criterion("Q1.C2", "Q1", None, "Substitution", 4, follow_through_from="Q1.C1"),
                    ),
                ),
                QuestionRubric(
                    question_id="Q2.A",
                    max_half_marks=6,
                    choice_group_id="CG_2",
                    option_label="A",
                    criteria=(
                        Criterion("Q2.A.C1", "Q2.A", None, "Method 1", 6, alternative_group_id="ALT1"),
                        Criterion("Q2.A.C2", "Q2.A", None, "Method 2", 4, alternative_group_id="ALT1"),
                    ),
                ),
                QuestionRubric(
                    question_id="Q2.B",
                    max_half_marks=4,
                    choice_group_id="CG_2",
                    option_label="B",
                    criteria=(Criterion("Q2.B.C1", "Q2.B", None, "Opt B", 4),),
                ),
            ),
        )
        report = validate_rubric(bad_draft)
        codes = {i.code for i in report.issues}
        self.assertIn("question_capacity_mismatch", codes)
        self.assertIn("follow_through_policy_mismatch", codes)
        self.assertIn("unequal_alternative_credit_group", codes)
        self.assertIn("unequal_internal_choice_totals", codes)

        # Valid alternative-credit group (two 4-unit alternatives) + valid follow_through_policy
        good_draft = RubricDraft(
            exam_id="ex_good_rub",
            paper_document_id="doc_p",
            key_document_id="doc_k",
            expected_total_half_marks=4,
            questions=(
                QuestionRubric(
                    question_id="Q1",
                    max_half_marks=4,
                    follow_through_policy="explicit_criteria",
                    criteria=(
                        Criterion("Q1.C1", "Q1", None, "Method A step 1", 2, alternative_group_id="ALT1"),
                        Criterion("Q1.C2", "Q1", None, "Method B step 1", 2, alternative_group_id="ALT1"),
                        Criterion("Q1.C3", "Q1", None, "Final calculation", 2, follow_through_from="Q1.C1"),
                    ),
                ),
            ),
        )
        good_report = validate_rubric(good_draft)
        self.assertFalse(good_report.has_errors, msg=str([i.to_dict() for i in good_report.issues]))
        self.assertEqual(good_report.max_path_half_marks, 4)


if __name__ == "__main__":
    unittest.main()
