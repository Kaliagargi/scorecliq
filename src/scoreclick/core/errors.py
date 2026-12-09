"""Domain exceptions and CLI exit-code mappings for ScoreClick."""

from __future__ import annotations

EXIT_OK = 0
EXIT_INVALID_INPUT = 2
EXIT_BLOCKED_PREREQUISITE = 3
EXIT_OPERATIONAL_FAILURE = 4


class ScoreClickError(Exception):
    """Base exception carrying a standardized CLI exit code and safe message."""

    exit_code: int = EXIT_OPERATIONAL_FAILURE
    code: str = "operational_failure"

    def __init__(self, message: str, *, code: str | None = None, exit_code: int | None = None) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code
        if exit_code is not None:
            self.exit_code = exit_code


class ConfigError(ScoreClickError):
    """Raised when required configuration is missing or invalid (never includes secrets)."""

    exit_code = EXIT_INVALID_INPUT
    code = "config_error"


class InvalidInputError(ScoreClickError):
    """Raised when CLI arguments or case inputs fail validation."""

    exit_code = EXIT_INVALID_INPUT
    code = "invalid_input"


class Denied(ScoreClickError):
    """Raised when actor membership, centre scope, or role authorization fails."""

    exit_code = EXIT_BLOCKED_PREREQUISITE
    code = "access_denied"


class PrerequisiteBlockedError(ScoreClickError):
    """Raised when a required DB, schema, storage, or upstream prerequisite is missing."""

    exit_code = EXIT_BLOCKED_PREREQUISITE
    code = "blocked_prerequisite"


class OperationalError(ScoreClickError):
    """Raised on unexpected runtime, I/O, or adapter failures."""

    exit_code = EXIT_OPERATIONAL_FAILURE
    code = "operational_failure"


class ConflictError(ScoreClickError):
    """Raised on optimistic concurrency or state conflict (HTTP 409)."""

    exit_code = EXIT_BLOCKED_PREREQUISITE
    code = "conflict"
