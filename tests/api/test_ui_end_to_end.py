"""End-to-end HTTP workflow test: PDF uploads through student report PDF download against PostgreSQL 17."""

from __future__ import annotations

import os
import tempfile
import unittest
import uuid
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import text

from scoreclick.api import create_app
from scoreclick.core.auth import Membership
from scoreclick.core.domain import Role
from scoreclick.core.services import open_services
from scoreclick.core.settings import load_settings
from tests.integration.test_answer_mapping_integration import _build_student_80_mark_script
from tests.unit.test_exam_intake import _build_pdf, _sample_80_mark_paper_pages, _sample_key_pages


@unittest.skipUnless(
    os.environ.get("SCORECLICK_TEST_DATABASE_URL"),
    "Set SCORECLICK_TEST_DATABASE_URL to run full HTTP UI end-to-end tests",
)
class TestUiEndToEndHttp(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.centre_id = f"ctr_e2e_{uuid.uuid4().hex[:8]}"
        self.exam_id = f"ex_e2e_{uuid.uuid4().hex[:8]}"
        self.batch_id = f"bat_e2e_{uuid.uuid4().hex[:8]}"

        self.paper_pdf = self.root / "paper.pdf"
        self.key_pdf = self.root / "key.pdf"
        self.book_pdf = self.root / "book.pdf"
        self.script_pdf = self.root / "stu_1.pdf"

        _build_pdf(self.paper_pdf, _sample_80_mark_paper_pages())
        _build_pdf(self.key_pdf, _sample_key_pages())
        _build_pdf(self.book_pdf, [["Chapter 12 Electricity", "12.1 Ohm Law", "Page 203", "V = I * R"]])
        _build_student_80_mark_script(self.script_pdf)

        self.env = {
            "SCORECLICK_DEPLOYMENT_MODE": "local",
            "SCORECLICK_DATABASE_URL": os.environ["SCORECLICK_TEST_DATABASE_URL"],
            "SCORECLICK_BLOB_ROOT": str(self.root / "blobs"),
            "SCORECLICK_PROVIDER_ALIAS": "stub",
        }
        self.services = open_services(load_settings(self.env))
        self.services.db.apply_bootstrap_migration()

        memberships = {
            ("tutor_a", self.centre_id): Membership(self.centre_id, Role.TUTOR),
            ("stu_1", self.centre_id): Membership(self.centre_id, Role.STUDENT),
            ("stu_2", self.centre_id): Membership(self.centre_id, Role.STUDENT),
        }
        self.app = create_app(
            self.services,
            membership_lookup=lambda actor_id, cid: memberships.get((actor_id, cid)),
        )
        self.client = TestClient(self.app)
        self.tutor_headers = {"X-Actor-Id": "tutor_a", "X-Centre-Id": self.centre_id}

    def tearDown(self) -> None:
        with self.services.db.engine.begin() as conn:
            for tbl in (
                "audit_entries",
                "delivery_records",
                "release_receipts",
                "report_revisions",
                "feedback_approvals",
                "feedback_revisions",
                "criterion_decisions",
                "score_snapshots",
                "score_approvals",
                "review_decisions",
                "run_usage_telemetry",
                "second_read_records",
                "review_items",
                "score_drafts",
                "criterion_drafts",
                "answer_map_revisions",
                "ocr_checkpoints",
                "script_revisions",
                "batches",
                "roster_members",
                "book_sections",
                "book_index_revisions",
                "rubric_revisions",
                "exam_revisions",
                "rendered_pages",
                "documents",
            ):
                conn.execute(text(f"DELETE FROM {tbl} WHERE centre_id = :cid"), {"cid": self.centre_id})
        self.services.close()
        self._tmp.cleanup()

    def test_full_http_pipeline_upload_to_pdf_report(self) -> None:
        # 1. Stage 02 + 03 + 04: Upload paper, key, textbook PDFs
        with self.paper_pdf.open("rb") as pf, self.key_pdf.open("rb") as kf, self.book_pdf.open("rb") as bf:
            ing = self.client.post(
                "/v1/exams/ingest",
                headers=self.tutor_headers,
                data={"exam_id": self.exam_id, "edition": "NCERT-2025", "expected_total_half_marks": "160"},
                files={
                    "paper_pdf": ("paper.pdf", pf, "application/pdf"),
                    "key_pdf": ("key.pdf", kf, "application/pdf"),
                    "textbook_pdf": ("book.pdf", bf, "application/pdf"),
                },
            )
        self.assertEqual(ing.status_code, 201, ing.text)
        ing_data = ing.json()
        rubric_draft = ing_data["rubric_draft"]
        resolved = list(rubric_draft.get("resolved_issues", []))
        for issue in rubric_draft.get("open_issues", []):
            resolved.append({**issue, "resolution": "accepted"})
        rubric_draft["resolved_issues"] = resolved
        rubric_draft["open_issues"] = []

        # 2. Approve rubric
        rapp = self.client.post(
            f"/v1/exams/{self.exam_id}/rubrics/approve",
            headers=self.tutor_headers,
            json={"draft": rubric_draft, "expected_version": 0},
        )
        self.assertEqual(rapp.status_code, 201, rapp.text)

        # 3. Create batch
        bcreate = self.client.post(
            "/v1/batches",
            headers=self.tutor_headers,
            json={
                "request_key": f"req_bat_{uuid.uuid4().hex[:8]}",
                "manifest": {
                    "batch_id": self.batch_id,
                    "exam_id": self.exam_id,
                    "exam_revision_id": ing_data["exam_revision_id"],
                },
            },
        )
        self.assertEqual(bcreate.status_code, 201, bcreate.text)

        # 4. Upload student script PDF (runs Stage 05 + 06 + 07 + 08 automatically)
        with self.script_pdf.open("rb") as sf:
            sup = self.client.post(
                f"/v1/batches/{self.batch_id}/scripts/upload",
                headers=self.tutor_headers,
                data={"student_ref": "stu_1", "script_id": "scr_1", "expected_pages": "2"},
                files={"file": ("stu_1.pdf", sf, "application/pdf")},
            )
        self.assertEqual(sup.status_code, 201, sup.text)
        srev_id = sup.json()["script_revision_id"]

        # 5. Fetch script detail & verify rendered page PNG blob is served
        detail = self.client.get(f"/v1/batches/{self.batch_id}/scripts/scr_1", headers=self.tutor_headers)
        self.assertEqual(detail.status_code, 200, detail.text)
        pages = detail.json()["pages"]
        self.assertEqual(len(pages), 2)
        blob_res = self.client.get(pages[0]["image_url"], headers=self.tutor_headers)
        self.assertEqual(blob_res.status_code, 200)
        self.assertTrue(blob_res.content.startswith(b"\x89PNG"))

        # 6. Resolve all open review items via PATCH /v1/review-items/{id}
        while True:
            qres = self.client.get(
                f"/v1/batches/{self.batch_id}/review-items?status=open&limit=100",
                headers=self.tutor_headers,
            )
            self.assertEqual(qres.status_code, 200)
            items = qres.json()["items"]
            if not items:
                break
            for it in items:
                if it["criterion_id"]:
                    body = {
                        "decision_type": "mark_update",
                        "question_id": it["question_id"],
                        "criterion_id": it["criterion_id"],
                        "awarded_half_marks": int(it["max_half_marks"] or 0),
                        "expected_version": int(it["version"]),
                        "reason": "Tutor confirmed via HTTP UI",
                    }
                else:
                    body = {
                        "decision_type": "dismiss",
                        "expected_version": int(it["version"]),
                        "reason": "Tutor confirmed alignment via HTTP UI",
                    }
                pres = self.client.patch(
                    f"/v1/review-items/{it['review_item_id']}",
                    headers=self.tutor_headers,
                    json=body,
                )
                self.assertEqual(pres.status_code, 200, pres.text)

        # Also verify opening an unflagged manual edit works idempotently
        ores = self.client.post(
            f"/v1/scripts/{srev_id}/review-items/open",
            headers=self.tutor_headers,
            json={"question_id": "Q1", "criterion_id": "Q1.C1"},
        )
        self.assertEqual(ores.status_code, 200, ores.text)
        m_item = ores.json()
        pres2 = self.client.patch(
            f"/v1/review-items/{m_item['review_item_id']}",
            headers=self.tutor_headers,
            json={
                "decision_type": "mark_update",
                "question_id": "Q1",
                "criterion_id": "Q1.C1",
                "awarded_half_marks": 2,
                "expected_version": int(m_item["version"]),
                "reason": "Verified Q1 manual edit",
            },
        )
        self.assertEqual(pres2.status_code, 200, pres2.text)

        # 7. Approve score
        sapp = self.client.post(
            f"/v1/batches/{self.batch_id}/approve",
            headers=self.tutor_headers,
            json={"script_revision_ids": [srev_id]},
        )
        self.assertEqual(sapp.status_code, 200, sapp.text)

        # 8. Generate & approve feedback
        fb_gen = self.client.post(f"/v1/scripts/{srev_id}/feedback/generate", headers=self.tutor_headers)
        self.assertEqual(fb_gen.status_code, 200, fb_gen.text)
        fb_data = fb_gen.json()
        fb_app = self.client.post(
            f"/v1/scripts/{srev_id}/feedback/approve",
            headers=self.tutor_headers,
            json={"score_revision": fb_data["score_revision"], "feedback_revision_id": fb_data["feedback_revision_id"]},
        )
        self.assertEqual(fb_app.status_code, 200, fb_app.text)

        # 9. Assemble report, preview, publish, deliver, and download PDF as intended student!
        assem = self.client.post(f"/v1/batches/{self.batch_id}/reports/assemble", headers=self.tutor_headers)
        self.assertEqual(assem.status_code, 200, assem.text)
        rep_id = assem.json()["reports"][0]["report_revision_id"]

        rel_prev = self.client.post(
            f"/v1/batches/{self.batch_id}/releases/preview",
            headers=self.tutor_headers,
            json={"report_revision_ids": [rep_id]},
        )
        self.assertEqual(rel_prev.status_code, 200, rel_prev.text)
        self.assertTrue(rel_prev.json()["valid"])

        rel_pub = self.client.post(
            f"/v1/batches/{self.batch_id}/releases",
            headers=self.tutor_headers,
            json={"report_revision_ids": [rep_id], "request_key": f"rel_{uuid.uuid4().hex[:8]}", "destination": "sandbox"},
        )
        self.assertEqual(rel_pub.status_code, 201, rel_pub.text)
        rel_id = rel_pub.json()["release_id"]
        del_id = rel_pub.json()["deliveries"][0]["delivery_id"]

        del_res = self.client.post(f"/v1/deliveries/{del_id}/deliver?destination=sandbox", headers=self.tutor_headers)
        self.assertEqual(del_res.status_code, 200, del_res.text)
        self.assertEqual(del_res.json()["status"], "confirmed")

        # Student stu_1 downloads PDF (200), student stu_2 gets 403!
        pdf_ok = self.client.get(
            f"/v1/releases/{rel_id}/reports/{rep_id}/pdf",
            headers={"X-Actor-Id": "stu_1", "X-Centre-Id": self.centre_id, "X-Role": "student"},
        )
        self.assertEqual(pdf_ok.status_code, 200)
        self.assertTrue(pdf_ok.content.startswith(b"%PDF-"))

        pdf_denied = self.client.get(
            f"/v1/releases/{rel_id}/reports/{rep_id}/pdf",
            headers={"X-Actor-Id": "stu_2", "X-Centre-Id": self.centre_id, "X-Role": "student"},
        )
        self.assertEqual(pdf_denied.status_code, 403)


if __name__ == "__main__":
    unittest.main()
