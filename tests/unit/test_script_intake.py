"""Unit tests for Stage 05 script manifest, quality assessment, and binding rules."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from scoreclick.core.auth import Actor, Membership, scope_actor
from scoreclick.core.domain import Role
from scoreclick.core.errors import InvalidInputError
from scoreclick.pipeline.script_intake import (
    BatchContext,
    ObservedCover,
    assess_page_quality,
    import_script,
    parse_script_manifest,
    validate_script_binding,
)
from scoreclick.storage.blobs import PrivateBlobStorage


def _make_script_pdf(
    path: Path,
    *,
    blank_page2: bool = False,
    rotate_page1: int = 0,
    duplicate_p1: bool = False,
) -> None:
    c = canvas.Canvas(str(path), pagesize=A4)
    _, height = A4
    c.drawString(60, height - 80, "Q1. V = I * R is Ohm law.")
    c.drawString(60, height - 105, "Q2. 2H2 + O2 -> 2H2O")
    if rotate_page1:
        c.setPageRotation(rotate_page1)
    c.showPage()

    if duplicate_p1:
        c.drawString(60, height - 80, "Q1. V = I * R is Ohm law.")
        c.drawString(60, height - 105, "Q2. 2H2 + O2 -> 2H2O")
    elif not blank_page2:
        c.drawString(60, height - 80, "Q3. Respiration releases ATP in mitochondria.")
    c.showPage()
    c.save()


class TestScriptIntakeUnit(unittest.TestCase):
    def setUp(self) -> None:
        self.scope = scope_actor(
            Actor("op_1", (Membership("ctr_1", Role.OPERATOR),)),
            "ctr_1",
            Role.OPERATOR,
        )

    def test_parse_script_manifest_enforces_unique_ids_roster_and_containment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            case_dir = Path(tmp) / "pilot-05"
            (case_dir / "scripts").mkdir(parents=True)
            csv_path = case_dir / "scripts.csv"
            csv_path.write_text(
                "script_id,student_ref,relative_pdf_path,expected_pages\n"
                "scr_1,stu_1,scripts/s1.pdf,\n"
                "scr_2,stu_2,scripts/s2.pdf,2\n",
                encoding="utf-8",
            )
            inputs = parse_script_manifest(self.scope, csv_path, {"stu_1", "stu_2"}, case_dir=case_dir)
            self.assertEqual(len(inputs), 2)
            self.assertIsNone(inputs[0].expected_pages)
            self.assertEqual(inputs[1].expected_pages, 2)

            # Student outside roster rejected
            with self.assertRaises(InvalidInputError):
                parse_script_manifest(self.scope, csv_path, {"stu_1"}, case_dir=case_dir)

            # Duplicate student rejected
            dup_csv = case_dir / "dup.csv"
            dup_csv.write_text(
                "script_id,student_ref,relative_pdf_path,expected_pages\n"
                "scr_1,stu_1,scripts/s1.pdf,2\n"
                "scr_2,stu_1,scripts/s2.pdf,2\n",
                encoding="utf-8",
            )
            with self.assertRaises(InvalidInputError):
                parse_script_manifest(self.scope, dup_csv, {"stu_1"}, case_dir=case_dir)

            # Path traversal rejected
            trav_csv = case_dir / "trav.csv"
            trav_csv.write_text(
                "script_id,student_ref,relative_pdf_path,expected_pages\n"
                "scr_1,stu_1,../outside.pdf,2\n",
                encoding="utf-8",
            )
            with self.assertRaises(InvalidInputError):
                parse_script_manifest(self.scope, trav_csv, {"stu_1"}, case_dir=case_dir)

    def test_assess_quality_and_validate_binding_rules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            case_dir = Path(tmp) / "pilot-05"
            (case_dir / "scripts").mkdir(parents=True)
            pdf_blank = case_dir / "scripts" / "s_blank.pdf"
            pdf_dup = case_dir / "scripts" / "s_dup.pdf"
            _make_script_pdf(pdf_blank, blank_page2=True, rotate_page1=90)
            _make_script_pdf(pdf_dup, duplicate_p1=True)

            csv_path = case_dir / "scripts.csv"
            csv_path.write_text(
                "script_id,student_ref,relative_pdf_path,expected_pages\n"
                "scr_1,stu_1,scripts/s_blank.pdf,\n"
                "scr_2,stu_2,scripts/s_dup.pdf,3\n",
                encoding="utf-8",
            )
            inputs = parse_script_manifest(self.scope, csv_path, {"stu_1", "stu_2"}, case_dir=case_dir)
            storage = PrivateBlobStorage.open(case_dir / "blobs")
            ctx = BatchContext(batch_id="bat_1")

            sp1 = import_script(self.scope, inputs[0], storage=storage, batch_context=ctx)
            sp2 = import_script(self.scope, inputs[1], storage=storage, batch_context=ctx)

            seen_hashes: set[str] = set()
            q1_p1 = assess_page_quality(sp1.pages[0], scope=self.scope, storage=storage, seen_page_hashes=seen_hashes)
            q1_p2 = assess_page_quality(sp1.pages[1], scope=self.scope, storage=storage, seen_page_hashes=seen_hashes)
            self.assertTrue(q1_p1.rotated)
            self.assertTrue(q1_p2.blank_looking)

            seen_dup: set[str] = set()
            q2_p1 = assess_page_quality(sp2.pages[0], scope=self.scope, storage=storage, seen_page_hashes=seen_dup)
            q2_p2 = assess_page_quality(sp2.pages[1], scope=self.scope, storage=storage, seen_page_hashes=seen_dup)
            self.assertFalse(q2_p1.duplicate_candidate)
            self.assertTrue(q2_p2.duplicate_candidate)

            # Unknown expected_pages stays None, valid when no conflict
            dec1 = validate_script_binding(inputs[0], sp1, ObservedCover(cover_readable=False))
            self.assertIsNone(dec1.expected_pages)
            self.assertEqual(dec1.status, "valid")
            self.assertFalse(dec1.blocks_release)

            # Expected 3 vs observed 2 blocks release
            dec2 = validate_script_binding(inputs[1], sp2)
            self.assertEqual(dec2.status, "blocked")
            self.assertTrue(dec2.blocks_release)


if __name__ == "__main__":
    unittest.main()
