"""Data contracts for Stage 01A paid provider gateway."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class ExecutionMode(StrEnum):
    """Explicit provider gateway execution modes."""

    DRY_RUN = "dry_run"
    REPLAY = "replay"
    LIVE = "live"


@dataclass(frozen=True, slots=True)
class RateCard:
    """Versioned pricing schedule in integer micro-USD (1 USD = 1,000,000 micro-USD)."""

    revision: str
    provider_alias: str
    model_name: str
    input_micro_usd_per_1k_tokens: int
    output_micro_usd_per_1k_tokens: int
    image_micro_usd_per_image: int = 0

    def estimate_micro_usd(
        self,
        *,
        input_tokens: int,
        output_tokens: int,
        image_count: int,
    ) -> int:
        """Compute deterministic upper-bound cost in integer micro-USD."""
        in_cost = math.ceil((input_tokens * self.input_micro_usd_per_1k_tokens) / 1000)
        out_cost = math.ceil((output_tokens * self.output_micro_usd_per_1k_tokens) / 1000)
        img_cost = image_count * self.image_micro_usd_per_image
        return int(in_cost + out_cost + img_cost)


@dataclass(frozen=True, slots=True)
class GatewayPolicy:
    """Shared budget policy for a run and optional broader spending window."""

    run_id: str
    centre_id: str
    max_paid_calls: int
    max_cost_micro_usd: int
    rate_card: RateCard
    retry_allowance: int = 0
    window_id: str | None = None
    window_max_paid_calls: int | None = None
    window_max_cost_micro_usd: int | None = None


@dataclass(frozen=True, slots=True)
class ProviderRequest:
    """Bounded, identity-free provider call specification."""

    stage: str
    request_claim: str
    input_hashes: dict[str, str]
    preprocessing_revision: str
    provider_alias: str
    model_name: str
    prompt_revision: str
    schema_revision: str
    payload: dict[str, Any]
    rubric_revision: str | None = None
    script_id: str | None = None
    input_tokens_bound: int | None = None
    output_tokens_bound: int | None = None
    image_count_bound: int | None = None
    attempt_number: int = 1
    allow_sdk_retries: bool = False
    unpriced_addons: tuple[str, ...] = ()

    def has_bounded_units(self) -> bool:
        """Return True only when all chargeable units have explicit non-negative bounds."""
        return (
            self.input_tokens_bound is not None
            and self.input_tokens_bound >= 0
            and self.output_tokens_bound is not None
            and self.output_tokens_bound >= 0
            and self.image_count_bound is not None
            and self.image_count_bound >= 0
        )


@dataclass(frozen=True, slots=True)
class CacheKey:
    """Deterministic, tenant-scoped replay cache key."""

    key_hash: str
    centre_id: str
    stage: str
    script_id: str | None
    blob_key: str
    components: dict[str, Any]


@dataclass(frozen=True, slots=True)
class CostBound:
    """Upper-bound charge reserved prior to provider dispatch."""

    max_cost_micro_usd: int
    input_tokens_bound: int
    output_tokens_bound: int
    image_count_bound: int
    rate_card_revision: str


@dataclass(frozen=True, slots=True)
class CallPlan:
    """Dry-run / pre-dispatch call plan and bounded cost estimate."""

    stage_counts: dict[str, int]
    total_requests: int
    cache_hits: int
    live_dispatches_needed: int
    bounded_input_tokens: int
    bounded_output_tokens: int
    bounded_images: int
    retry_allowance: int
    rate_card_revision: str
    estimated_cost_micro_usd: int
    max_estimated_cost_with_retries_micro_usd: int
    dispatchable: bool
    unbounded_items: list[str] = field(default_factory=list)
    items: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialize plan for CLI summary artifacts."""
        return {
            "stage_counts": self.stage_counts,
            "total_requests": self.total_requests,
            "cache_hits": self.cache_hits,
            "live_dispatches_needed": self.live_dispatches_needed,
            "bounded_input_tokens": self.bounded_input_tokens,
            "bounded_output_tokens": self.bounded_output_tokens,
            "bounded_images": self.bounded_images,
            "retry_allowance": self.retry_allowance,
            "rate_card_revision": self.rate_card_revision,
            "estimated_cost_micro_usd": self.estimated_cost_micro_usd,
            "max_estimated_cost_with_retries_micro_usd": self.max_estimated_cost_with_retries_micro_usd,
            "dispatchable": self.dispatchable,
            "unbounded_items": self.unbounded_items,
            "items": self.items,
        }


@dataclass(frozen=True, slots=True)
class Reservation:
    """Committed budget reservation authorizing a single provider attempt."""

    attempt_id: str
    run_id: str
    centre_id: str
    stage: str
    request_claim: str
    cache_key: str
    attempt_number: int
    is_retry: bool
    bound: CostBound
    provider_alias: str
    model_name: str
    run_window_id: str
    broad_window_id: str | None
    request: ProviderRequest


@dataclass(frozen=True, slots=True)
class BudgetBlocked:
    """Returned when budget, claim uniqueness, or bounding blocks live dispatch."""

    reason: str
    budget_scope: str
    remaining_calls: int
    remaining_micro_usd: int
    route_to_review: bool = True


@dataclass(frozen=True, slots=True)
class ProviderUsage:
    """Observed token/image usage and actual charge returned by an adapter."""

    input_tokens: int
    output_tokens: int
    image_count: int = 0
    actual_cost_micro_usd: int | None = None


@dataclass(frozen=True, slots=True)
class ProviderResult:
    """Normalized outcome of dispatching a reserved provider attempt."""

    attempt_id: str
    status: str  # succeeded | failed | uncertain
    response_payload: dict[str, Any] | None = None
    usage: ProviderUsage | None = None
    error_code: str | None = None
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class LedgerEntry:
    """Immutable accounting record created when settling or logging a gateway call."""

    ledger_id: str
    attempt_id: str | None
    run_id: str
    centre_id: str
    stage: str
    event_type: str  # cache_hit | settled | uncertain | failed | blocked
    reserved_cost_micro_usd: int
    reported_cost_micro_usd: int
    uncertain_cost_micro_usd: int
    is_retry: bool
    provider_alias: str
    model_name: str
    outcome_detail: str | None = None


@dataclass(frozen=True, slots=True)
class GatewayResult:
    """Result returned to callers from `run_provider_call`."""

    status: str  # cache_hit | succeeded | dry_run | blocked | uncertain | failed
    cache_key: str
    response_payload: dict[str, Any] | None = None
    route_to_review: bool = False
    attempt_id: str | None = None
    ledger_entry: LedgerEntry | None = None
    blocked: BudgetBlocked | None = None


@dataclass(frozen=True, slots=True)
class UsageSummary:
    """Aggregated provider usage and cost metrics for a run."""

    run_id: str
    attempts: int
    retries: int
    cache_hits: int
    reserved_cost_micro_usd: int
    reported_cost_micro_usd: int
    uncertain_charges_micro_usd: int
    budget_blocks: int
    per_stage: dict[str, dict[str, int]]

    def to_dict(self) -> dict[str, Any]:
        """Serialize usage summary for reporting."""
        return {
            "run_id": self.run_id,
            "attempts": self.attempts,
            "retries": self.retries,
            "cache_hits": self.cache_hits,
            "reserved_cost_micro_usd": self.reserved_cost_micro_usd,
            "reported_cost_micro_usd": self.reported_cost_micro_usd,
            "uncertain_charges_micro_usd": self.uncertain_charges_micro_usd,
            "budget_blocks": self.budget_blocks,
            "per_stage": self.per_stage,
        }
