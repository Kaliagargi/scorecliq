"""Integration tests for Stage 01 bootstrap DB and storage readiness."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from scoreclick.core.services import check_readiness, open_services
from scoreclick.core.settings import load_settings


class TestBootstrapIntegration(unittest.TestCase):
    def test_unreachable_postgres_reports_unavailable_without_crashing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = load_settings(
                {
                    "SCORECLICK_DEPLOYMENT_MODE": "local",
                    # Unreachable port with fast 1s connect timeout
                    "SCORECLICK_DATABASE_URL": "postgresql+psycopg2://postgres:secret@127.0.0.1:59999/scoreclick",
                    "SCORECLICK_BLOB_ROOT": str(Path(tmp) / "blobs"),
                    "SCORECLICK_PROVIDER_ALIAS": "stub",
                    "SCORECLICK_DB_TIMEOUT_SECONDS": "1",
                }
            )
            with open_services(settings) as services:
                readiness = check_readiness(services, run_id="int_unreach")

            self.assertFalse(readiness.ready)
            self.assertEqual(readiness.database, "unavailable")
            self.assertEqual(readiness.blob_write_read, "ok")
            self.assertIsNone(readiness.schema_version)

    @unittest.skipUnless(
        os.environ.get("SCORECLICK_TEST_DATABASE_URL"),
        "Set SCORECLICK_TEST_DATABASE_URL to run live PostgreSQL bootstrap integration test",
    )
    def test_live_postgres_bootstrap_migration_and_readiness(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = load_settings(
                {
                    "SCORECLICK_DEPLOYMENT_MODE": "local",
                    "SCORECLICK_DATABASE_URL": os.environ["SCORECLICK_TEST_DATABASE_URL"],
                    "SCORECLICK_BLOB_ROOT": str(Path(tmp) / "blobs"),
                    "SCORECLICK_PROVIDER_ALIAS": "stub",
                }
            )
            with open_services(settings) as services:
                version = services.db.apply_bootstrap_migration()
                self.assertEqual(version, "0011_review_and_feedback")
                readiness = check_readiness(services, run_id="int_live")

            self.assertTrue(readiness.ready)
            self.assertEqual(readiness.database, "ok")
            self.assertEqual(readiness.schema_version, "0011_review_and_feedback")
            self.assertEqual(readiness.blob_write_read, "ok")


if __name__ == "__main__":
    unittest.main()
