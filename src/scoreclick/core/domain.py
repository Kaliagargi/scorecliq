"""Canonical domain states, roles, and scoring constants."""

from __future__ import annotations

from enum import StrEnum

HALF_MARKS_PER_MARK = 2
DEFAULT_EXAM_MAX_HALF_MARKS = 160


class ExamRevisionState(StrEnum):
    """Lifecycle states for an exam revision."""

    DRAFT = "draft"
    APPROVED = "approved"
    SUPERSEDED = "superseded"


class BatchState(StrEnum):
    """Aggregate lifecycle states for a batch."""

    RECEIVED = "received"
    PROCESSING = "processing"
    NEEDS_REVIEW = "needs_review"
    APPROVED = "approved"
    PARTIALLY_RELEASED = "partially_released"
    RELEASED = "released"


class ScriptRevisionState(StrEnum):
    """Lifecycle states for an individual student script revision."""

    RECEIVED = "received"
    PROCESSING = "processing"
    NEEDS_REVIEW = "needs_review"
    APPROVED = "approved"
    RELEASED = "released"
    SUPERSEDED = "superseded"


class AnswerDisposition(StrEnum):
    """Per-answer verification disposition."""

    MATCHED = "matched"
    CONFIRMED_BLANK = "confirmed_blank"
    NEEDS_REVIEW = "needs_review"
    APPROVED = "approved"


class Role(StrEnum):
    """Centre membership roles."""

    OWNER = "owner"
    TUTOR = "tutor"
    REVIEWER = "reviewer"
    OPERATOR = "operator"
    STUDENT = "student"


APPROVAL_AND_RELEASE_ROLES: frozenset[Role] = frozenset({Role.OWNER, Role.TUTOR})
