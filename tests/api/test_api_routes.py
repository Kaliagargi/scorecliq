"""End-to-end tests for all 12 Stage 11 FastAPI routes against PostgreSQL 17."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import text

from scoreclick.api import create_app
from scoreclick.cli.main import (
    run_answers_map,
    run_exam_ingest,
    run_feedback_generate,
    run_grade_run,
    run_grade_verify,
    run_rubric_approve,
    run_rubric_draft,
    run_scripts_ingest,
)
from scoreclick.core.auth import Membership
from scoreclick.core.domain import Role
from scoreclick.core.errors import EXIT_OK
from scoreclick.core.services import open_services
from scoreclick.core.settings import load_settings
from scoreclick.pipeline.release import build_student_report
from tests.integration.test_answer_mapping_integration import _build_student_80_mark_script
from tests.unit.test_exam_intake import _build_pdf, _sample_80_mark_paper_pages, _sample_key_pages


@unittest.skipUnless(
    os.environ.get("SCORECLICK_TEST_DATABASE_URL"),
    "Set SCORECLICK_TEST_DATABASE_URL to run Stage 11 FastAPI route integration tests",
)
class TestApiRoutes(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.case_dir = Path(self._tmp.name) / "pilot-api"
        (self.case_dir / "inputs").mkdir(parents=True)
        (self.case_dir / "scripts").mkdir(parents=True)
        self.centre_id = f"ctr_{uuid.uuid4().hex[:8]}"
        self.other_centre_id = f"ctr_other_{uuid.uuid4().hex[:6]}"
        self.exam_id = f"ex_{uuid.uuid4().hex[:8]}"
        self.batch_id = f"bat_{uuid.uuid4().hex[:8]}"

        _build_pdf(self.case_dir / "inputs" / "paper.pdf", _sample_80_mark_paper_pages())
        _build_pdf(self.case_dir / "inputs" / "key.pdf", _sample_key_pages())
        _build_student_80_mark_script(self.case_dir / "scripts" / "stu_1.pdf")

        (self.case_dir / "case.json").write_text(
            json.dumps(
                {
                    "centre_id": self.centre_id,
                    "exam_id": self.exam_id,
                    "batch_id": self.batch_id,
                    "paper_pdf": "inputs/paper.pdf",
                    "key_pdf": "inputs/key.pdf",
                    "textbook_pdf": "inputs/paper.pdf",
                    "edition": "NCERT-2025",
                    "timezone": "Asia/Kolkata",
                    "next_test_at": "2026-12-20T10:00:00+05:30",
                    "scripts_manifest": "scripts.csv",
                }
            ),
            encoding="utf-8",
        )
        (self.case_dir / "roster.json").write_text(json.dumps(["stu_1"]), encoding="utf-8")
        (self.case_dir / "scripts.csv").write_text(
            "script_id,student_ref,relative_pdf_path,expected_pages\n"
            "scr_1,stu_1,scripts/stu_1.pdf,2\n",
            encoding="utf-8",
        )
        self.env = {
            "SCORECLICK_DEPLOYMENT_MODE": "local",
            "SCORECLICK_DATABASE_URL": os.environ["SCORECLICK_TEST_DATABASE_URL"],
            "SCORECLICK_BLOB_ROOT": str(self.case_dir / "blobs"),
            "SCORECLICK_PROVIDER_ALIAS": "stub",
        }
        self.services = open_services(load_settings(self.env))
        self.services.db.apply_bootstrap_migration()

        memberships = {
            ("tutor_a", self.centre_id): Membership(self.centre_id, Role.TUTOR),
            ("rev_1", self.centre_id): Membership(self.centre_id, Role.REVIEWER),
            ("op_1", self.centre_id): Membership(self.centre_id, Role.OPERATOR),
            ("stu_1", self.centre_id): Membership(self.centre_id, Role.STUDENT),
            ("stu_2", self.centre_id): Membership(self.centre_id, Role.STUDENT),
            ("other_tutor", self.other_centre_id): Membership(self.other_centre_id, Role.TUTOR),
        }
        self.app = create_app(
            self.services,
            membership_lookup=lambda actor_id, cid: memberships.get((actor_id, cid)),
        )
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        with self.services.db.engine.begin() as conn:
            conn.execute(text("DELETE FROM audit_entries WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM batch_deletions WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM job_attempts WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM stage_jobs WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM release_amendments WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM delivery_records WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM release_receipts WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM report_revisions WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM feedback_approvals WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM feedback_revisions WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM criterion_decisions WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM score_snapshots WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM score_approvals WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM review_decisions WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM run_usage_telemetry WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM second_read_records WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM review_items WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM score_drafts WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM criterion_drafts WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM question_evaluations WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM answer_map_revisions WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM ocr_checkpoints WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM script_revisions WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM batches WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM rubric_revisions WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM exam_revisions WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM rendered_pages WHERE centre_id = :cid"), {"cid": self.centre_id})
            conn.execute(text("DELETE FROM documents WHERE centre_id = :cid"), {"cid": self.centre_id})
        self.services.close()
        self._tmp.cleanup()

    def test_all_twelve_routes_enforce_scope_concurrency_and_release_contracts(self) -> None:
        h_op = {"X-Actor-Id": "op_1", "X-Centre-Id": self.centre_id}
        h_rev = {"X-Actor-Id": "rev_1", "X-Centre-Id": self.centre_id}
        h_tutor = {"X-Actor-Id": "tutor_a", "X-Centre-Id": self.centre_id}
        h_other = {"X-Actor-Id": "other_tutor", "X-Centre-Id": self.centre_id}

        # 1. GET /health/ready
        r_health = self.client.get("/health/ready")
        self.assertEqual(r_health.status_code, 200)
        self.assertTrue(r_health.json()["ready"])

        # 2. POST /v1/exams -> 202 + job_id
        r_exam = self.client.post(
            "/v1/exams",
            headers=h_op,
            json={"exam_id": self.exam_id, "paper_path": str(self.case_dir / "inputs" / "paper.pdf"), "edition": "NCERT-2025"},
        )
        self.assertEqual(r_exam.status_code, 202)
        self.assertIn("job_id", r_exam.json())

        # Cross-centre denial (403)
        self.assertEqual(
            self.client.post("/v1/batches", headers=h_other, json={"request_key": "rk_x", "manifest": {"exam_id": self.exam_id}}).status_code,
            403,
        )

        # 4. POST /v1/batches -> 201 & conflicting key -> 409
        api_bat = f"bat_api_{uuid.uuid4().hex[:6]}"
        r_bat = self.client.post(
            "/v1/batches",
            headers=h_op,
            json={"request_key": "api_bat_1", "manifest": {"batch_id": api_bat, "exam_id": self.exam_id}},
        )
        self.assertEqual(r_bat.status_code, 201)
        self.assertEqual(r_bat.json()["batch_id"], api_bat)
        r_bat_conf = self.client.post(
            "/v1/batches",
            headers=h_op,
            json={"request_key": "api_bat_1", "manifest": {"batch_id": api_bat, "exam_id": "different_ex"}},
        )
        self.assertEqual(r_bat_conf.status_code, 409)

        # Run CLI pipeline Stages 02-08 on self.case_dir to populate rubric/batch/review_items for API routes 3 & 5-12
        self.assertEqual(run_exam_ingest(self.case_dir, env=self.env)[0], EXIT_OK)
        self.assertEqual(run_rubric_draft(self.case_dir, env=self.env)[0], EXIT_OK)
        rev_path = self.case_dir / "rubric-review.json"
        rev_data = json.loads(rev_path.read_text(encoding="utf-8"))
        for item in rev_data["resolved_issues"]:
            item["resolution"] = "accepted"
        rev_path.write_text(json.dumps(rev_data), encoding="utf-8")
        self.assertEqual(run_rubric_approve(self.case_dir, review_path=rev_path, env=self.env)[0], EXIT_OK)

        # 3. POST /v1/exams/{id}/rubrics/approve (reviewer 403, stale version 409, valid 201)
        with self.services.db.engine.connect() as conn:
            rub_resolved_json = conn.execute(
                text("SELECT rubric_json FROM rubric_revisions WHERE centre_id = :cid AND exam_id = :eid ORDER BY version DESC LIMIT 1"),
                {"cid": self.centre_id, "eid": self.exam_id},
            ).scalar_one()
        self.assertEqual(
            self.client.post(f"/v1/exams/{self.exam_id}/rubrics/approve", headers=h_rev, json={"draft": rub_resolved_json, "expected_version": 1}).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(f"/v1/exams/{self.exam_id}/rubrics/approve", headers=h_tutor, json={"draft": rub_resolved_json, "expected_version": 0}).status_code,
            409,
        )
        r_rub_ok = self.client.post(
            f"/v1/exams/{self.exam_id}/rubrics/approve",
            headers=h_tutor,
            json={"draft": rub_resolved_json, "expected_version": 1},
        )
        self.assertEqual(r_rub_ok.status_code, 201)
        rub_rev_path = self.case_dir / "out" / "03-rubric-approval" / "rubric_revision.json"
        rub_rev_path.write_text(json.dumps(r_rub_ok.json(), indent=2), encoding="utf-8")

        self.assertEqual(run_scripts_ingest(self.case_dir, env=self.env)[0], EXIT_OK)
        self.assertEqual(run_answers_map(self.case_dir, env=self.env)[0], EXIT_OK)
        self.assertEqual(run_grade_run(self.case_dir, env=self.env, mode="dry_run")[0], EXIT_OK)
        self.assertEqual(run_grade_verify(self.case_dir, env=self.env, mode="dry_run")[0], EXIT_OK)

        rub_rev_id = json.loads((self.case_dir / "out" / "03-rubric-approval" / "rubric_revision.json").read_text(encoding="utf-8"))["rubric_revision_id"]

        # 5. POST /v1/batches/{id}/runs -> 202 + job_id (missing prereq -> 409)
        r_run = self.client.post(
            f"/v1/batches/{self.batch_id}/runs",
            headers=h_op,
            json={"stage": "grading", "input_revision": {"rubric_revision_id": rub_rev_id}},
        )
        self.assertEqual(r_run.status_code, 202)
        self.assertIn("job_id", r_run.json())
        self.assertEqual(
            self.client.post(
                f"/v1/batches/{self.batch_id}/runs",
                headers=h_op,
                json={"stage": "grading", "input_revision": {"rubric_revision_id": "missing_rr"}},
            ).status_code,
            409,
        )

        # 6. GET /v1/batches/{id} -> 200
        r_bstat = self.client.get(f"/v1/batches/{self.batch_id}", headers=h_rev)
        self.assertEqual(r_bstat.status_code, 200)
        self.assertEqual(r_bstat.json()["script_counts"]["total"], 1)

        # 7. GET /v1/batches/{id}/review-items -> 200 paginated
        r_q = self.client.get(f"/v1/batches/{self.batch_id}/review-items?limit=50&offset=0", headers=h_rev)
        self.assertEqual(r_q.status_code, 200)
        items = r_q.json()["items"]
        self.assertGreater(len(items), 0)

        # 8. PATCH /v1/review-items/{id} -> 200 then stale version -> 409
        for idx, it in enumerate(items):
            body = {
                "decision_type": "mark_update" if it["criterion_id"] else "dismiss",
                "reason": "API review resolution",
                "expected_version": it["version"],
                "question_id": it["question_id"],
                "criterion_id": it["criterion_id"] or None,
                "awarded_half_marks": (1 if (it["max_half_marks"] or 0) >= 1 else 0) if it["criterion_id"] else None,
            }
            r_p = self.client.patch(f"/v1/review-items/{it['review_item_id']}", headers=h_tutor, json=body)
            self.assertEqual(r_p.status_code, 200)
            if idx == 0:
                r_stale = self.client.patch(f"/v1/review-items/{it['review_item_id']}", headers=h_tutor, json=body)
                self.assertEqual(r_stale.status_code, 409)

        with self.services.db.engine.connect() as conn:
            scr1_rev = conn.execute(
                text("SELECT script_revision_id FROM script_revisions WHERE centre_id = :cid AND script_id = 'scr_1' AND is_current = TRUE"),
                {"cid": self.centre_id},
            ).scalar_one()

        # 9. POST /v1/batches/{id}/approve -> 200
        self.assertEqual(
            self.client.post(f"/v1/batches/{self.batch_id}/approve", headers=h_rev, json={"script_revision_ids": [scr1_rev]}).status_code,
            403,
        )
        r_app = self.client.post(f"/v1/batches/{self.batch_id}/approve", headers=h_tutor, json={"script_revision_ids": [scr1_rev]})
        self.assertEqual(r_app.status_code, 200)
        score_rev = r_app.json()["approved_scores"][0]["score_revision"]

        # Generate feedback & approve via route 10
        self.assertEqual(run_feedback_generate(self.case_dir, env=self.env)[0], EXIT_OK)
        fb_draft = json.loads((self.case_dir / "out" / "09-tutor-review-and-feedback" / "feedback_drafts.json").read_text(encoding="utf-8"))[0]
        frev_id = fb_draft["feedback_revision_id"]

        # 10. POST /v1/scripts/{id}/feedback/approve -> 200 & stale score_revision -> 409
        self.assertEqual(
            self.client.post(
                f"/v1/scripts/{scr1_rev}/feedback/approve",
                headers=h_tutor,
                json={"score_revision": "stale_srev", "feedback_revision_id": frev_id},
            ).status_code,
            409,
        )
        r_fb_app = self.client.post(
            f"/v1/scripts/{scr1_rev}/feedback/approve",
            headers=h_tutor,
            json={"score_revision": score_rev, "feedback_revision_id": frev_id},
        )
        self.assertEqual(r_fb_app.status_code, 200)

        # Build report_revision for release route 11
        with self.services.db.engine.connect() as conn:
            ss_row = conn.execute(
                text("SELECT total_half_marks, max_half_marks, question_scores_json FROM score_snapshots WHERE score_revision = :sr"),
                {"sr": score_rev},
            ).mappings().first()
            fr_row = conn.execute(
                text("SELECT feedback_json FROM feedback_revisions WHERE feedback_revision_id = :fr"),
                {"fr": frev_id},
            ).mappings().first()
        from scoreclick.core.auth import Actor, scope_actor

        tutor_scope = scope_actor(Actor("tutor_a", (Membership(self.centre_id, Role.TUTOR),)), self.centre_id, Role.TUTOR, action="release")
        rep = build_student_report(
            {
                "script_revision_id": scr1_rev,
                "script_id": "scr_1",
                "score_revision": score_rev,
                "total_half_marks": ss_row["total_half_marks"],
                "max_half_marks": ss_row["max_half_marks"],
                "question_scores": ss_row["question_scores_json"],
            },
            {"feedback_revision_id": frev_id, "valid": True, "draft": fr_row["feedback_json"]},
            {"script_revision_id": scr1_rev, "batch_id": self.batch_id, "student_ref": "stu_1", "binding_status": "valid", "blocks_release": False},
            scope=tutor_scope,
            db=self.services.db,
        )

        # 11. POST /v1/batches/{id}/releases -> 409 on bad report, 201 on valid release
        self.assertEqual(
            self.client.post(
                f"/v1/batches/{self.batch_id}/releases",
                headers=h_tutor,
                json={"report_revision_ids": ["rep_unknown"], "request_key": "api_rel_bad"},
            ).status_code,
            409,
        )
        r_rel = self.client.post(
            f"/v1/batches/{self.batch_id}/releases",
            headers=h_tutor,
            json={"report_revision_ids": [rep.report_revision_id], "request_key": "api_rel_1", "destination": "sandbox"},
        )
        self.assertEqual(r_rel.status_code, 201)
        rel_id = r_rel.json()["release_id"]

        # 12. GET /v1/releases/{id}/reports/{report_id} -> 200 for stu_1 & tutor_a, 403 for stu_2
        self.assertEqual(
            self.client.get(
                f"/v1/releases/{rel_id}/reports/{rep.report_revision_id}",
                headers={"X-Actor-Id": "stu_1", "X-Centre-Id": self.centre_id, "X-Role": "student"},
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.get(
                f"/v1/releases/{rel_id}/reports/{rep.report_revision_id}",
                headers={"X-Actor-Id": "stu_2", "X-Centre-Id": self.centre_id, "X-Role": "student"},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(
                f"/v1/releases/{rel_id}/reports/{rep.report_revision_id}",
                headers={**h_tutor, "X-Role": "tutor"},
            ).status_code,
            200,
        )


if __name__ == "__main__":
    unittest.main()
