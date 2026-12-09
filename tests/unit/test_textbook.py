"""Unit tests for Stage 04 textbook extraction, section indexing, lookup, and verification."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from scoreclick.core.auth import Actor, Membership, scope_actor
from scoreclick.core.domain import Role
from scoreclick.pipeline.exam_intake import register_document
from scoreclick.pipeline.textbook import (
    ProposedRef,
    UnresolvedRef,
    VerifiedRef,
    build_section_index,
    extract_book_pages,
    retrieve_revision_sources,
    verify_book_reference,
)
from scoreclick.storage.blobs import PrivateBlobStorage


def _build_textbook_pdf(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=A4)
    _, height = A4

    # PDF page 1 (Preface, no printed chapter page)
    c.drawString(50, height - 60, "NCERT Class 10 Science - Preface and Contents")
    c.drawString(50, height - 80, "Foreword for teachers and students across India.")
    c.showPage()

    # PDF page 2 -> Printed page 112
    c.drawString(50, height - 60, "Chapter 12: Electricity")
    c.drawString(50, height - 80, "12.4 Ohm's Law")
    c.drawString(50, height - 100, "In 1827, Georg Simon Ohm found the relationship between current I and potential difference V.")
    c.drawString(50, height - 120, "Potential difference V across a metallic wire is directly proportional to current I at constant temperature.")
    c.drawString(50, height - 140, "Figure 12.2 shows the electric circuit for studying Ohm law.")
    c.drawString(280, 40, "112")
    c.showPage()

    # PDF page 3 -> Printed page 113 (sparse/image-only page triggering OCR fallback)
    c.rect(100, height - 300, 200, 120)
    c.showPage()

    c.save()


class TestTextbookUnit(unittest.TestCase):
    def setUp(self) -> None:
        self.scope = scope_actor(
            Actor("op_1", (Membership("ctr_1", Role.OPERATOR),)),
            "ctr_1",
            Role.OPERATOR,
        )

    def test_extract_uses_ocr_only_where_needed_and_separates_page_numbers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf_path = root / "ncert.pdf"
            _build_textbook_pdf(pdf_path)

            storage = PrivateBlobStorage.open(root / "blobs")
            doc = register_document(self.scope, pdf_path, "textbook", storage=storage)

            ocr_calls = 0

            def fake_ocr(_png: bytes) -> str:
                nonlocal ocr_calls
                ocr_calls += 1
                return "12.5 Factors on which Resistance Depends\nResistance depends on length and cross-sectional area.\n113"

            pages = extract_book_pages(doc, scope=self.scope, storage=storage, ocr_reader=fake_ocr)
            self.assertEqual(len(pages), 3)
            # Only page 3 had sparse text, so OCR called exactly once
            self.assertEqual(ocr_calls, 1)
            self.assertFalse(pages[0].used_ocr)
            self.assertFalse(pages[1].used_ocr)
            self.assertTrue(pages[2].used_ocr)

            # Page 2 has Figure 12.2 -> retained image link + printed page 112 distinct from PDF page 2
            self.assertEqual(pages[1].pdf_page, 2)
            self.assertEqual(pages[1].printed_page, 112)
            self.assertTrue(pages[1].ambiguous_material)
            self.assertIsNotNone(pages[1].page_image_blob_key)
            self.assertTrue(storage.exists(self.scope, pages[1].page_image_blob_key))

            # Page 3 -> PDF page 3, printed page 113
            self.assertEqual(pages[2].pdf_page, 3)
            self.assertEqual(pages[2].printed_page, 113)

            index = build_section_index(pages, "NCERT-2025-Ed1", document_id=doc.document_id)
            self.assertEqual(index.edition, "NCERT-2025-Ed1")
            sec_12_4 = next(s for s in index.sections if s.section_id == "SEC_12_4")
            self.assertEqual(sec_12_4.pdf_page_start, 2)
            self.assertEqual(sec_12_4.printed_page_start, 112)

            # Lookup Ohm law -> strong match
            sources = retrieve_revision_sources(index, "Electricity", "Ohm law")
            self.assertGreater(len(sources), 0)
            self.assertEqual(sources[0].section_id, "SEC_12_4")
            self.assertEqual(sources[0].pdf_page_start, 2)
            self.assertEqual(sources[0].printed_page_start, 112)

            # Weak / unrelated query -> returns empty tuple
            weak = retrieve_revision_sources(index, "Biology", "mitochondria krebs cycle")
            self.assertEqual(weak, ())

            # Verify valid reference
            ok_ref = verify_book_reference(
                index,
                ProposedRef(
                    edition="NCERT-2025-Ed1",
                    section_id="SEC_12_4",
                    pdf_page=2,
                    printed_page=112,
                    excerpt="directly proportional to current I at constant temperature",
                ),
            )
            self.assertIsInstance(ok_ref, VerifiedRef)

            # Wrong edition rejected
            bad_ed = verify_book_reference(
                index,
                ProposedRef(
                    edition="NCERT-2019-Old",
                    section_id="SEC_12_4",
                    pdf_page=2,
                    printed_page=112,
                    excerpt="directly proportional to current I",
                ),
            )
            self.assertIsInstance(bad_ed, UnresolvedRef)

            # Swapped PDF vs printed page rejected
            bad_page = verify_book_reference(
                index,
                ProposedRef(
                    edition="NCERT-2025-Ed1",
                    section_id="SEC_12_4",
                    pdf_page=112,
                    printed_page=2,
                    excerpt="directly proportional to current I",
                ),
            )
            self.assertIsInstance(bad_page, UnresolvedRef)

            # Hallucinated quote rejected
            bad_quote = verify_book_reference(
                index,
                ProposedRef(
                    edition="NCERT-2025-Ed1",
                    section_id="SEC_12_4",
                    pdf_page=2,
                    printed_page=112,
                    excerpt="Voltage is inversely proportional to temperature",
                ),
            )
            self.assertIsInstance(bad_quote, UnresolvedRef)


if __name__ == "__main__":
    unittest.main()
