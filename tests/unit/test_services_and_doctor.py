"""Unit tests for Stage 01 service initialization rollback, readiness, and doctor CLI."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scoreclick.cli.main import run_doctor
from scoreclick.core.errors import EXIT_BLOCKED_PREREQUISITE, EXIT_INVALID_INPUT, EXIT_OK
from scoreclick.core.services import check_readiness, open_services
from scoreclick.core.settings import load_settings
from scoreclick.db.engine import DatabaseStatus, WorkerStatus
from scoreclick.storage.blobs import PrivateBlobStorage


class _FakeDb:
    def __init__(self, db_status: DatabaseStatus, worker_status: WorkerStatus) -> None:
        self._db_status = db_status
        self._worker_status = worker_status
        self.closed = False

    def check_schema(self) -> DatabaseStatus:
        return self._db_status

    def check_worker_status(self, *, ttl_seconds: int) -> WorkerStatus:
        return self._worker_status

    def lookup_membership(self, actor_id: str, centre_id: str):
        return None

    def close(self) -> None:
        self.closed = True


class _FakeProvider:
    def __init__(self) -> None:
        self.alias = "stub"
        self.timeout_s = 30.0
        self.closed = False

    def close(self) -> None:
        self.closed = True


class TestServicesAndDoctor(unittest.TestCase):
    def _settings(self, blob_root: Path):
        return load_settings(
            {
                "SCORECLICK_DEPLOYMENT_MODE": "local",
                "SCORECLICK_DATABASE_URL": "postgresql+psycopg2://u:topsecret_pw@127.0.0.1:5432/scoreclick",
                "SCORECLICK_BLOB_ROOT": str(blob_root),
                "SCORECLICK_PROVIDER_ALIAS": "stub",
                "SCORECLICK_PROVIDER_API_KEY": "api_secret_xyz",
            }
        )

    def test_open_services_closes_partial_resources_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = self._settings(Path(tmp) / "blobs")
            fake_db = _FakeDb(
                DatabaseStatus("ok", "0011_review_and_feedback", "0011_review_and_feedback"),
                WorkerStatus("offline", 0, 0),
            )
            created_storage: list[PrivateBlobStorage] = []

            def make_storage(s):
                st = PrivateBlobStorage.open(s.blob_root)
                created_storage.append(st)
                return st

            def fail_provider(_s):
                raise RuntimeError("provider init exploded")

            with self.assertRaises(RuntimeError):
                open_services(
                    settings,
                    db_factory=lambda _s: fake_db,  # type: ignore[arg-type]
                    storage_factory=make_storage,
                    provider_factory=fail_provider,
                )

            self.assertTrue(fake_db.closed)
            self.assertEqual(len(created_storage), 1)
            self.assertTrue(created_storage[0]._closed)

    def test_check_readiness_reports_worker_separately(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = self._settings(Path(tmp) / "blobs")
            fake_db = _FakeDb(
                DatabaseStatus("ok", "0011_review_and_feedback", "0011_review_and_feedback"),
                WorkerStatus("offline", 0, 0, "no workers registered"),
            )
            services = open_services(
                settings,
                db_factory=lambda _s: fake_db,  # type: ignore[arg-type]
                provider_factory=lambda _s: _FakeProvider(),  # type: ignore[arg-type]
            )
            with services:
                readiness = check_readiness(services, run_id="test_run_1")

            self.assertTrue(readiness.ready)
            self.assertEqual(readiness.database, "ok")
            self.assertEqual(readiness.blob_write_read, "ok")
            self.assertEqual(readiness.schema_version, "0011_review_and_feedback")
            self.assertEqual(readiness.worker, "offline")
            self.assertEqual(readiness.config["database"], "ok")
            self.assertEqual(readiness.config["worker"], "offline")
            self.assertNotIn("topsecret_pw", json.dumps(readiness.to_dict()))
            self.assertNotIn("api_secret_xyz", json.dumps(readiness.to_dict()))

    def test_doctor_cli_writes_summary_and_returns_expected_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            case_dir = Path(tmp) / "pilot-01"
            case_dir.mkdir()
            (case_dir / "case.json").write_text(
                json.dumps({"centre_id": "ctr_1", "exam_id": "ex_1", "batch_id": "bat_1"}),
                encoding="utf-8",
            )

            # Missing required env -> exit 2 + summary written without secrets
            code_bad, _ = run_doctor(case_dir, env={"SCORECLICK_DEPLOYMENT_MODE": "local"})
            self.assertEqual(code_bad, EXIT_INVALID_INPUT)

            # Ready DB + storage -> exit 0 + summary.json written (even when password == 'postgres')
            fake_db = _FakeDb(
                DatabaseStatus("ok", "0011_review_and_feedback", "0011_review_and_feedback"),
                WorkerStatus("running", 1, 1),
            )
            env = {
                "SCORECLICK_DEPLOYMENT_MODE": "local",
                "SCORECLICK_DATABASE_URL": "postgresql+psycopg2://u:postgres@127.0.0.1:5432/scoreclick",
                "SCORECLICK_BLOB_ROOT": str(case_dir / "blobs"),
                "SCORECLICK_PROVIDER_ALIAS": "stub",
            }
            with patch("scoreclick.cli.main.open_services") as mock_open:
                mock_open.return_value = open_services(
                    load_settings(env),
                    db_factory=lambda _s: fake_db,  # type: ignore[arg-type]
                    provider_factory=lambda _s: _FakeProvider(),  # type: ignore[arg-type]
                )
                code_ok, payload = run_doctor(case_dir, env=env)

            self.assertEqual(code_ok, EXIT_OK)
            summary_file = case_dir / "out" / "01-bootstrap" / "summary.json"
            self.assertTrue(summary_file.is_file())
            written = json.loads(summary_file.read_text(encoding="utf-8"))
            self.assertEqual(written["stage"], "01-bootstrap")
            self.assertEqual(written["status"], "ready")
            self.assertEqual(written["config"]["database"], "ok")
            self.assertEqual(written["config"]["blob_write_read"], "ok")
            self.assertEqual(written["config"]["schema_version"], "0011_review_and_feedback")
            self.assertEqual(written["config"]["worker"], "running")
            self.assertTrue(written["config"]["database_url"].startswith("postgresql+psycopg2://u:***@"))
            self.assertNotIn(":postgres@", summary_file.read_text(encoding="utf-8"))
            self.assertEqual(payload["input_ids"]["centre_id"], "ctr_1")

            # Blocked DB prerequisite -> exit 3
            blocked_db = _FakeDb(
                DatabaseStatus("schema_missing", None, "0011_review_and_feedback", "schema_migrations missing"),
                WorkerStatus("unknown", 0, 0),
            )
            with patch("scoreclick.cli.main.open_services") as mock_open:
                mock_open.return_value = open_services(
                    load_settings(env),
                    db_factory=lambda _s: blocked_db,  # type: ignore[arg-type]
                    provider_factory=lambda _s: _FakeProvider(),  # type: ignore[arg-type]
                )
                code_blocked, blocked_payload = run_doctor(case_dir, env=env)

            self.assertEqual(code_blocked, EXIT_BLOCKED_PREREQUISITE)
            self.assertEqual(blocked_payload["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
