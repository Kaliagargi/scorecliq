"""Unit tests for Stage 02 exam intake functions and structure invariants."""

from __future__ import annotations

import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from scoreclick.core.auth import Actor, Membership, scope_actor
from scoreclick.core.domain import Role
from scoreclick.core.errors import InvalidInputError
from scoreclick.pipeline.exam_intake import (
    ExamDraft,
    QuestionItem,
    QuestionPart,
    RenderProfile,
    check_exam_structure,
    map_key_to_questions,
    read_case_manifest,
    read_exam_structure,
    register_document,
    render_pages,
)
from scoreclick.storage.blobs import PrivateBlobStorage


def _build_pdf(path: Path, pages_lines: list[list[str]]) -> None:
    c = canvas.Canvas(str(path), pagesize=A4)
    width, height = A4
    for lines in pages_lines:
        y = height - 50
        for line in lines:
            c.drawString(45, y, line)
            y -= 18
            if y < 50:
                break
        c.showPage()
    c.save()


def _sample_80_mark_paper_pages() -> list[list[str]]:
    # 80 marks = 160 half-marks:
    # Q1..Q16: 1 mark each = 16 marks (32 half-marks)
    # Q17A / Q17B (OR): 2 marks each = 2 marks (4 half-marks)
    # Q18..Q22: 2 marks each = 10 marks (20 half-marks)
    # Q23..Q29: 3 marks each = 21 marks (42 half-marks)
    # Q30..Q32: 4 marks each (case-based subparts) = 12 marks (24 half-marks)
    # Q33..Q35: 5 marks each = 15 marks (30 half-marks)
    # Q36A / Q36B (OR): 4 marks each = 4 marks (8 half-marks)
    # Total across any legal path = 16 + 2 + 10 + 21 + 12 + 15 + 4 = 80 marks (160 units).
    page1 = ["CBSE Class 10 Science Mock Exam", "Maximum Marks: 80"]
    for i in range(1, 17):
        page1.append(f"Q{i}. Objective or short item {i} [1]")
    page1.extend(
        [
            "Q17A. State Ohm law and its SI unit. [2]",
            "OR",
            "Q17B. Define electrical resistivity of a conductor. [2]",
        ]
    )
    page2 = []
    for i in range(18, 23):
        page2.append(f"Q{i}. Short theory question {i} [2]")
    for i in range(23, 30):
        page2.append(f"Q{i}. Numerical or equation item {i} [3]")
    page3 = [
        "Q30. Case study on chemical reactions [4]",
        "(a) Identify the oxidizing agent. [1]",
        "(b) Balance the given reaction equation. [2]",
        "(c) State one physical observation. [1]",
        "Q31. Case study on refraction [4]",
        "(a) State Snell law. [2]",
        "(b) Calculate refractive index. [2]",
        "Q32. Case study on heredity [4]",
        "(a) Define dominant trait. [1.5]",
        "(b) Explain F2 ratio. [2.5]",
        "Q33. Long theory question on respiration [5]",
        "Q34. Long numerical on mirrors [5]",
        "Q35. Long diagram question on nephron [5]",
        "Q36A. Explain electrolysis of water with equation. [4]",
        "OR",
        "Q36B. Explain chlor-alkali process with products. [4]",
    ]
    return [page1, page2, page3]


def _sample_key_pages() -> list[list[str]]:
    page1 = ["Marking Scheme - CBSE Class 10 Science"]
    for i in range(1, 17):
        page1.append(f"Q{i}: Expected answer key for item {i} [1]")
    page1.append("Q17A: V is directly proportional to I at constant T; ohm [2]")
    page1.append("Q17B: Resistance of unit length and unit cross section [2]")
    page1.append("Q99: Extra unmatched scheme line [1]")
    return [page1]


class TestExamIntakeUnit(unittest.TestCase):
    def setUp(self) -> None:
        self.scope = scope_actor(
            Actor("tutor_1", (Membership("ctr_1", Role.TUTOR),)),
            "ctr_1",
            Role.TUTOR,
        )

    def test_read_case_manifest_validates_offset_timezone_and_containment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            case_dir = Path(tmp) / "pilot-01"
            case_dir.mkdir()
            manifest_path = case_dir / "case.json"
            valid_payload = {
                "centre_id": "ctr_1",
                "exam_id": "ex_1",
                "batch_id": "bat_1",
                "paper_pdf": "inputs/paper.pdf",
                "key_pdf": "inputs/key.pdf",
                "textbook_pdf": "inputs/ncert.pdf",
                "edition": "NCERT-2025",
                "timezone": "Asia/Kolkata",
                "next_test_at": "2026-12-15T10:00:00+05:30",
                "scripts_manifest": "scripts.csv",
            }
            manifest_path.write_text(json.dumps(valid_payload), encoding="utf-8")
            manifest = read_case_manifest(manifest_path)
            self.assertEqual(manifest.centre_id, "ctr_1")
            self.assertEqual(manifest.paper_pdf, (case_dir / "inputs" / "paper.pdf").resolve())

            # Naive timestamp rejected
            bad_ts = dict(valid_payload, next_test_at="2026-12-15T10:00:00")
            manifest_path.write_text(json.dumps(bad_ts), encoding="utf-8")
            with self.assertRaises(InvalidInputError):
                read_case_manifest(manifest_path)

            # Path traversal rejected
            bad_path = dict(valid_payload, paper_pdf="../outside.pdf")
            manifest_path.write_text(json.dumps(bad_path), encoding="utf-8")
            with self.assertRaises(InvalidInputError):
                read_case_manifest(manifest_path)

    def test_register_render_parse_map_and_check_80_mark_exam(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paper_path = root / "paper.pdf"
            key_path = root / "key.pdf"
            _build_pdf(paper_path, _sample_80_mark_paper_pages())
            _build_pdf(key_path, _sample_key_pages())

            storage = PrivateBlobStorage.open(root / "blobs")
            doc1 = register_document(self.scope, paper_path, "paper", storage=storage)
            doc2 = register_document(self.scope, paper_path, "paper", storage=storage)
            self.assertFalse(doc1.reused)
            self.assertTrue(doc2.reused)
            self.assertEqual(doc1.sha256, doc2.sha256)
            self.assertEqual(doc1.page_count, 3)

            # Corrupt PDF signature rejected
            bad_pdf = root / "bad.pdf"
            bad_pdf.write_bytes(b"NOT_A_PDF")
            with self.assertRaises(InvalidInputError):
                register_document(self.scope, bad_pdf, "paper", storage=storage)

            key_doc = register_document(self.scope, key_path, "key", storage=storage)
            paper_pages = render_pages(doc1, RenderProfile(), scope=self.scope, storage=storage)
            key_pages = render_pages(key_doc, RenderProfile(), scope=self.scope, storage=storage)

            self.assertEqual(len(paper_pages.pages), 3)
            self.assertNotEqual(
                paper_pages.pages[0].page_blob_key,
                paper_pages.pages[0].thumbnail_blob_key,
            )
            self.assertTrue(storage.exists(self.scope, paper_pages.pages[0].page_blob_key))
            self.assertTrue(storage.exists(self.scope, paper_pages.pages[0].thumbnail_blob_key))

            exam_draft = read_exam_structure(paper_pages, exam_id="ex_80")
            report = check_exam_structure(exam_draft, expected_total_half_marks=160)
            self.assertFalse(report.has_errors, msg=str([i.to_dict() for i in report.issues]))
            self.assertEqual(report.min_path_half_marks, 160)
            self.assertEqual(report.max_path_half_marks, 160)
            self.assertEqual(report.legal_path_count, 4)  # 2 OR groups => 2 * 2 = 4 paths

            mapping = map_key_to_questions(exam_draft, key_pages)
            self.assertEqual(len(mapping.matched_entries), 18)
            self.assertEqual(len(mapping.unmatched_entries), 1)
            self.assertEqual(mapping.unmatched_entries[0].raw_label, "Q99")

    def test_check_exam_structure_rejects_duplicates_broken_or_and_unequal_or(self) -> None:
        draft = ExamDraft(
            exam_id="ex_bad",
            paper_document_id="doc_1",
            advertised_total_half_marks=160,
            questions=(
                QuestionItem("Q1", "Q1", "First", 4),
                QuestionItem("Q1", "Q1", "Duplicate", 4),
                QuestionItem("Q2.A", "Q2A", "Opt A", 4, choice_group_id="CG_Q2", option_label="A"),
                QuestionItem("Q2.B", "Q2B", "Opt B", 6, choice_group_id="CG_Q2", option_label="B"),
                QuestionItem("Q3.A", "Q3A", "Lonely choice", 4, choice_group_id="CG_Q3", option_label="A"),
                QuestionItem(
                    "Q4",
                    "Q4",
                    "Parent",
                    4,
                    parts=(
                        QuestionPart("Q4.a", "a", "p1", 2),
                        QuestionPart("Q4.b", "b", "p2", 4),
                    ),
                ),
            ),
        )
        report = check_exam_structure(draft, expected_total_half_marks=160)
        codes = {i.code for i in report.issues}
        self.assertIn("duplicate_question_id", codes)
        self.assertIn("unequal_or_maxima", codes)
        self.assertIn("broken_choice_group", codes)
        self.assertIn("subpart_total_mismatch", codes)
        self.assertIn("total_half_marks_mismatch", codes)
        self.assertTrue(report.has_errors)


if __name__ == "__main__":
    unittest.main()
