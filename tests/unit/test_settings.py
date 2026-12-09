"""Unit tests for Stage 01 configuration parsing and secret redaction."""

from __future__ import annotations

import unittest
from pathlib import Path

from scoreclick.core.errors import ConfigError
from scoreclick.core.settings import load_settings, redact_database_url


class TestLoadSettings(unittest.TestCase):
    def _valid_env(self) -> dict[str, str]:
        return {
            "SCORECLICK_DEPLOYMENT_MODE": "local",
            "SCORECLICK_DATABASE_URL": "postgresql+psycopg2://score_user:supersecretpass@127.0.0.1:5432/scoreclick",
            "SCORECLICK_BLOB_ROOT": "./private/pilot-01/blobs",
            "SCORECLICK_PROVIDER_ALIAS": "stub",
            "SCORECLICK_PROVIDER_API_KEY": "sk-top-secret-key-999",
            "SCORECLICK_DB_TIMEOUT_SECONDS": "3.5",
            "SCORECLICK_DB_STATEMENT_TIMEOUT_MS": "2500",
        }

    def test_load_valid_settings_and_redact_secrets(self) -> None:
        settings = load_settings(self._valid_env())
        self.assertEqual(settings.deployment_mode, "local")
        self.assertEqual(settings.provider_alias, "stub")
        self.assertEqual(settings.blob_root, Path("./private/pilot-01/blobs"))
        self.assertEqual(settings.limits.db_connect_timeout_s, 3.5)
        self.assertEqual(settings.limits.db_statement_timeout_ms, 2500)
        self.assertEqual(settings.expected_schema_version, "0011_review_and_feedback")

        safe = settings.to_safe_dict()
        rendered = repr(settings)
        self.assertNotIn("supersecretpass", str(safe))
        self.assertNotIn("sk-top-secret-key-999", str(safe))
        self.assertNotIn("supersecretpass", rendered)
        self.assertNotIn("sk-top-secret-key-999", rendered)
        self.assertIn("***", str(safe["database_url"]))

    def test_missing_required_settings_rejected_without_secrets(self) -> None:
        env = {
            "SCORECLICK_DATABASE_URL": "postgresql://u:do_not_print_me@localhost:5432/db",
            "SCORECLICK_PROVIDER_API_KEY": "secret-token-abc",
        }
        with self.assertRaises(ConfigError) as ctx:
            load_settings(env)
        msg = str(ctx.exception)
        self.assertIn("SCORECLICK_DEPLOYMENT_MODE", msg)
        self.assertIn("SCORECLICK_BLOB_ROOT", msg)
        self.assertIn("SCORECLICK_PROVIDER_ALIAS", msg)
        self.assertNotIn("do_not_print_me", msg)
        self.assertNotIn("secret-token-abc", msg)

    def test_non_postgres_scheme_rejected(self) -> None:
        env = self._valid_env()
        env["SCORECLICK_DATABASE_URL"] = "mongodb://admin:secret123@localhost:27017/scoreclick"
        with self.assertRaises(ConfigError) as ctx:
            load_settings(env)
        self.assertNotIn("secret123", str(ctx.exception))

    def test_invalid_timeout_rejected(self) -> None:
        env = self._valid_env()
        env["SCORECLICK_DB_TIMEOUT_SECONDS"] = "-1"
        with self.assertRaises(ConfigError):
            load_settings(env)

    def test_redact_database_url_preserves_non_password_urls(self) -> None:
        url = "postgresql://localhost:5432/scoreclick"
        self.assertEqual(redact_database_url(url), url)


if __name__ == "__main__":
    unittest.main()
