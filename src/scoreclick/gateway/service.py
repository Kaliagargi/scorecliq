"""Stage 01A paid provider gateway functions implemented in top-to-bottom order."""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any, Sequence

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from scoreclick.core.auth import Scope
from scoreclick.core.errors import InvalidInputError, PrerequisiteBlockedError
from scoreclick.db.engine import DatabaseService
from scoreclick.gateway.models import (
    BudgetBlocked,
    CacheKey,
    CallPlan,
    CostBound,
    ExecutionMode,
    GatewayPolicy,
    GatewayResult,
    LedgerEntry,
    ProviderRequest,
    ProviderResult,
    ProviderUsage,
    Reservation,
    UsageSummary,
)
from scoreclick.providers.base import (
    ProviderAdapter,
    ProviderRejectedError,
    UncertainDispatchError,
)
from scoreclick.storage.blobs import PrivateBlobStorage


def _run_window_id(run_id: str) -> str:
    return f"run:{run_id}"


def _is_extraction_stage(stage: str) -> bool:
    normalized = stage.strip().lower()
    return normalized == "extraction" or normalized.startswith("extraction:")


def _compute_bound(request: ProviderRequest, policy: GatewayPolicy) -> CostBound:
    if not request.has_bounded_units():
        raise InvalidInputError(
            f"Chargeable units for request '{request.request_claim}' must be explicitly bounded"
        )
    if request.allow_sdk_retries:
        raise InvalidInputError("Hidden SDK retries must be disabled")
    if request.unpriced_addons:
        raise InvalidInputError("Unpriced provider add-ons are prohibited")

    in_bound = int(request.input_tokens_bound or 0)
    out_bound = int(request.output_tokens_bound or 0)
    img_bound = int(request.image_count_bound or 0)
    max_cost = policy.rate_card.estimate_micro_usd(
        input_tokens=in_bound,
        output_tokens=out_bound,
        image_count=img_bound,
    )
    return CostBound(
        max_cost_micro_usd=max_cost,
        input_tokens_bound=in_bound,
        output_tokens_bound=out_bound,
        image_count_bound=img_bound,
        rate_card_revision=policy.rate_card.revision,
    )


def _read_cached_payload(
    storage: PrivateBlobStorage,
    scope: Scope,
    cache_key: CacheKey,
) -> dict[str, Any] | None:
    if not storage.exists(scope, cache_key.blob_key):
        return None
    raw = storage.read_bytes(scope, cache_key.blob_key)
    record = json.loads(raw.decode("utf-8"))
    if record.get("cache_key") != cache_key.key_hash:
        return None
    payload = record.get("response_payload")
    return payload if isinstance(payload, dict) else None


def _write_cached_payload(
    storage: PrivateBlobStorage,
    scope: Scope,
    cache_key: CacheKey,
    response_payload: dict[str, Any],
) -> None:
    envelope = {
        "cache_key": cache_key.key_hash,
        "centre_id": scope.centre_id,
        "stage": cache_key.stage,
        "script_id": cache_key.script_id,
        "response_payload": response_payload,
    }
    encoded = (json.dumps(envelope, sort_keys=True) + "\n").encode("utf-8")
    storage.write_bytes(scope, cache_key.blob_key, encoded)


def purge_script_replay_cache(
    storage: PrivateBlobStorage,
    scope: Scope,
    script_id: str,
) -> int:
    """Delete all private replay recordings tied to a deleted student script."""
    cleaned_id = script_id.strip()
    if not cleaned_id:
        raise InvalidInputError("script_id is required to purge replay cache")
    return storage.delete_prefix(scope, f"replay/scripts/{cleaned_id}")


# 1. plan_provider_calls
def plan_provider_calls(
    inputs: Sequence[ProviderRequest],
    policy: GatewayPolicy,
    *,
    scope: Scope | None = None,
    storage: PrivateBlobStorage | None = None,
) -> CallPlan:
    """Estimate stage call counts, cache hits, bounded usage, and max charges without dispatch."""
    stage_counts: dict[str, int] = {}
    unbounded_items: list[str] = []
    items: list[dict[str, Any]] = []

    cache_hits = 0
    live_dispatches_needed = 0
    bounded_input_tokens = 0
    bounded_output_tokens = 0
    bounded_images = 0
    estimated_cost_micro_usd = 0
    highest_single_call_micro_usd = 0

    for req in inputs:
        stage_counts[req.stage] = stage_counts.get(req.stage, 0) + 1

        if not req.has_bounded_units() or req.allow_sdk_retries or bool(req.unpriced_addons):
            unbounded_items.append(req.request_claim)
            items.append(
                {
                    "request_claim": req.request_claim,
                    "stage": req.stage,
                    "status": "unbounded",
                }
            )
            continue

        bound = _compute_bound(req, policy)
        is_hit = False
        cache_hash: str | None = None
        if scope is not None:
            ck = build_provider_cache_key(scope, req)
            cache_hash = ck.key_hash
            if storage is not None and _read_cached_payload(storage, scope, ck) is not None:
                is_hit = True

        if is_hit:
            cache_hits += 1
        else:
            live_dispatches_needed += 1
            bounded_input_tokens += bound.input_tokens_bound
            bounded_output_tokens += bound.output_tokens_bound
            bounded_images += bound.image_count_bound
            estimated_cost_micro_usd += bound.max_cost_micro_usd
            highest_single_call_micro_usd = max(
                highest_single_call_micro_usd,
                bound.max_cost_micro_usd,
            )

        items.append(
            {
                "request_claim": req.request_claim,
                "stage": req.stage,
                "cache_hit": is_hit,
                "cache_key": cache_hash,
                "max_cost_micro_usd": 0 if is_hit else bound.max_cost_micro_usd,
            }
        )

    retry_overhead = (
        policy.retry_allowance * highest_single_call_micro_usd
        if live_dispatches_needed > 0
        else 0
    )
    max_with_retries = estimated_cost_micro_usd + retry_overhead
    dispatchable = len(unbounded_items) == 0

    return CallPlan(
        stage_counts=stage_counts,
        total_requests=len(inputs),
        cache_hits=cache_hits,
        live_dispatches_needed=live_dispatches_needed,
        bounded_input_tokens=bounded_input_tokens,
        bounded_output_tokens=bounded_output_tokens,
        bounded_images=bounded_images,
        retry_allowance=policy.retry_allowance,
        rate_card_revision=policy.rate_card.revision,
        estimated_cost_micro_usd=estimated_cost_micro_usd,
        max_estimated_cost_with_retries_micro_usd=max_with_retries,
        dispatchable=dispatchable,
        unbounded_items=unbounded_items,
        items=items,
    )


# 2. build_provider_cache_key
def build_provider_cache_key(scope: Scope, request: ProviderRequest) -> CacheKey:
    """Build deterministic centre-scoped cache key; extraction keys exclude rubric_revision."""
    components: dict[str, Any] = {
        "centre_id": scope.centre_id,
        "stage": request.stage,
        "input_hashes": dict(sorted(request.input_hashes.items())),
        "preprocessing_revision": request.preprocessing_revision,
        "provider_alias": request.provider_alias,
        "model_name": request.model_name,
        "prompt_revision": request.prompt_revision,
        "schema_revision": request.schema_revision,
    }
    if not _is_extraction_stage(request.stage):
        components["rubric_revision"] = request.rubric_revision

    canonical = json.dumps(components, sort_keys=True, separators=(",", ":"))
    key_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    if request.script_id:
        blob_key = f"replay/scripts/{request.script_id.strip()}/{key_hash}.json"
    else:
        blob_key = f"replay/unscoped/{key_hash}.json"

    return CacheKey(
        key_hash=key_hash,
        centre_id=scope.centre_id,
        stage=request.stage,
        script_id=request.script_id,
        blob_key=blob_key,
        components=components,
    )


def _ensure_budget_windows(
    conn: Any,
    policy: GatewayPolicy,
    run_id: str,
) -> tuple[str, str | None]:
    run_win = _run_window_id(run_id)
    conn.execute(
        text(
            "INSERT INTO budget_windows "
            "(window_id, centre_id, scope_type, max_paid_calls, max_cost_micro_usd) "
            "VALUES (:window_id, :centre_id, 'run', :max_calls, :max_cost) "
            "ON CONFLICT (window_id) DO NOTHING"
        ),
        {
            "window_id": run_win,
            "centre_id": policy.centre_id,
            "max_calls": policy.max_paid_calls,
            "max_cost": policy.max_cost_micro_usd,
        },
    )

    broad_win: str | None = None
    if policy.window_id:
        broad_win = f"window:{policy.centre_id}:{policy.window_id}"
        max_w_calls = (
            policy.window_max_paid_calls
            if policy.window_max_paid_calls is not None
            else policy.max_paid_calls
        )
        max_w_cost = (
            policy.window_max_cost_micro_usd
            if policy.window_max_cost_micro_usd is not None
            else policy.max_cost_micro_usd
        )
        conn.execute(
            text(
                "INSERT INTO budget_windows "
                "(window_id, centre_id, scope_type, max_paid_calls, max_cost_micro_usd) "
                "VALUES (:window_id, :centre_id, 'window', :max_calls, :max_cost) "
                "ON CONFLICT (window_id) DO NOTHING"
            ),
            {
                "window_id": broad_win,
                "centre_id": policy.centre_id,
                "max_calls": max_w_calls,
                "max_cost": max_w_cost,
            },
        )
    return run_win, broad_win


# 3. reserve_provider_attempt
def reserve_provider_attempt(
    scope: Scope,
    run_id: str,
    request: ProviderRequest,
    bound: CostBound,
    *,
    db: DatabaseService,
    policy: GatewayPolicy,
) -> Reservation | BudgetBlocked:
    """Atomically reserve one attempt and upper bound before network dispatch."""
    if scope.centre_id != policy.centre_id:
        raise InvalidInputError("Scope centre_id does not match policy centre_id")
    if request.allow_sdk_retries:
        raise InvalidInputError("Hidden SDK retries must be disabled")
    if request.unpriced_addons:
        raise InvalidInputError("Unpriced add-ons are prohibited")

    cache_key = build_provider_cache_key(scope, request).key_hash
    attempt_id = f"att_{uuid.uuid4().hex}"
    is_retry = request.attempt_number > 1

    try:
        with db.engine.begin() as conn:
            run_win, broad_win = _ensure_budget_windows(conn, policy, run_id)
            lock_ids = sorted(w for w in (run_win, broad_win) if w is not None)

            locked_rows: dict[str, Any] = {}
            for wid in lock_ids:
                row = conn.execute(
                    text(
                        "SELECT window_id, scope_type, max_paid_calls, max_cost_micro_usd, "
                        "used_paid_calls, reserved_cost_micro_usd, settled_cost_micro_usd, "
                        "uncertain_cost_micro_usd "
                        "FROM budget_windows WHERE window_id = :wid FOR UPDATE"
                    ),
                    {"wid": wid},
                ).mappings().one()
                locked_rows[wid] = row

            for wid in lock_ids:
                row = locked_rows[wid]
                rem_calls = int(row["max_paid_calls"]) - int(row["used_paid_calls"])
                committed_cost = (
                    int(row["reserved_cost_micro_usd"])
                    + int(row["settled_cost_micro_usd"])
                    + int(row["uncertain_cost_micro_usd"])
                )
                rem_cost = int(row["max_cost_micro_usd"]) - committed_cost

                if rem_calls < 1 or rem_cost < bound.max_cost_micro_usd:
                    reason = "call_allowance_exhausted" if rem_calls < 1 else "cost_budget_exhausted"
                    conn.execute(
                        text(
                            "UPDATE budget_windows SET blocked_calls = blocked_calls + 1, "
                            "updated_at = NOW() WHERE window_id = :wid"
                        ),
                        {"wid": run_win},
                    )
                    conn.execute(
                        text(
                            "INSERT INTO provider_usage_ledger "
                            "(ledger_id, attempt_id, run_id, centre_id, stage, event_type, "
                            "reserved_cost_micro_usd, reported_cost_micro_usd, uncertain_cost_micro_usd, "
                            "is_retry, provider_alias, model_name, outcome_detail) "
                            "VALUES (:lid, NULL, :run_id, :cid, :stage, 'blocked', 0, 0, 0, "
                            ":is_retry, :provider, :model, :detail)"
                        ),
                        {
                            "lid": f"led_{uuid.uuid4().hex}",
                            "run_id": run_id,
                            "cid": scope.centre_id,
                            "stage": request.stage,
                            "is_retry": is_retry,
                            "provider": request.provider_alias,
                            "model": request.model_name,
                            "detail": reason,
                        },
                    )
                    return BudgetBlocked(
                        reason=reason,
                        budget_scope=str(row["scope_type"]),
                        remaining_calls=max(0, rem_calls),
                        remaining_micro_usd=max(0, rem_cost),
                        route_to_review=True,
                    )

            conn.execute(
                text(
                    "INSERT INTO provider_attempts "
                    "(attempt_id, run_id, centre_id, stage, request_claim, cache_key, "
                    "provider_alias, model_name, rate_card_revision, attempt_number, is_retry, "
                    "reserved_cost_micro_usd, input_tokens_bound, output_tokens_bound, "
                    "image_count_bound, status, run_window_id, broad_window_id) "
                    "VALUES (:attempt_id, :run_id, :centre_id, :stage, :request_claim, :cache_key, "
                    ":provider_alias, :model_name, :rate_card_revision, :attempt_number, :is_retry, "
                    ":reserved_cost, :in_bound, :out_bound, :img_bound, 'reserved', :run_win, :broad_win)"
                ),
                {
                    "attempt_id": attempt_id,
                    "run_id": run_id,
                    "centre_id": scope.centre_id,
                    "stage": request.stage,
                    "request_claim": request.request_claim,
                    "cache_key": cache_key,
                    "provider_alias": request.provider_alias,
                    "model_name": request.model_name,
                    "rate_card_revision": bound.rate_card_revision,
                    "attempt_number": request.attempt_number,
                    "is_retry": is_retry,
                    "reserved_cost": bound.max_cost_micro_usd,
                    "in_bound": bound.input_tokens_bound,
                    "out_bound": bound.output_tokens_bound,
                    "img_bound": bound.image_count_bound,
                    "run_win": run_win,
                    "broad_win": broad_win,
                },
            )

            for wid in lock_ids:
                conn.execute(
                    text(
                        "UPDATE budget_windows "
                        "SET used_paid_calls = used_paid_calls + 1, "
                        "reserved_cost_micro_usd = reserved_cost_micro_usd + :reserved_cost, "
                        "updated_at = NOW() "
                        "WHERE window_id = :wid"
                    ),
                    {"reserved_cost": bound.max_cost_micro_usd, "wid": wid},
                )
    except IntegrityError:
        return BudgetBlocked(
            reason="duplicate_request_claim",
            budget_scope="claim",
            remaining_calls=0,
            remaining_micro_usd=0,
            route_to_review=False,
        )

    return Reservation(
        attempt_id=attempt_id,
        run_id=run_id,
        centre_id=scope.centre_id,
        stage=request.stage,
        request_claim=request.request_claim,
        cache_key=cache_key,
        attempt_number=request.attempt_number,
        is_retry=is_retry,
        bound=bound,
        provider_alias=request.provider_alias,
        model_name=request.model_name,
        run_window_id=run_win,
        broad_window_id=broad_win,
        request=request,
    )


# 4. dispatch_provider_request
def dispatch_provider_request(
    reservation: Reservation,
    adapter: ProviderAdapter,
    *,
    db: DatabaseService,
) -> ProviderResult:
    """Send at most once for a valid reservation; unknown crashes/timeouts become uncertain."""
    if not adapter.sdk_retries_disabled:
        raise InvalidInputError("Adapter must disable hidden SDK retries")
    if adapter.alias != reservation.provider_alias:
        raise InvalidInputError(
            "Adapter alias mismatch; silent provider fallback is prohibited"
        )

    with db.engine.begin() as conn:
        updated = conn.execute(
            text(
                "UPDATE provider_attempts "
                "SET status = 'dispatching', dispatched_at = NOW() "
                "WHERE attempt_id = :attempt_id AND status = 'reserved' "
                "RETURNING attempt_id"
            ),
            {"attempt_id": reservation.attempt_id},
        ).first()
        if not updated:
            raise PrerequisiteBlockedError(
                f"Reservation '{reservation.attempt_id}' is missing or already dispatched"
            )

    try:
        result = adapter.dispatch(reservation, reservation.request)
    except (TimeoutError, ConnectionError, UncertainDispatchError) as exc:
        return ProviderResult(
            attempt_id=reservation.attempt_id,
            status="uncertain",
            error_code=type(exc).__name__,
            detail=str(exc) or "uncertain_send_status",
        )
    except ProviderRejectedError as exc:
        return ProviderResult(
            attempt_id=reservation.attempt_id,
            status="failed",
            error_code=type(exc).__name__,
            detail=str(exc),
        )
    except Exception as exc:
        return ProviderResult(
            attempt_id=reservation.attempt_id,
            status="uncertain",
            error_code=type(exc).__name__,
            detail="unhandled_transport_exception",
        )

    if result.status not in {"succeeded", "failed", "uncertain"}:
        return ProviderResult(
            attempt_id=reservation.attempt_id,
            status="uncertain",
            error_code="invalid_provider_status",
        )
    return result


# 5. settle_provider_attempt
def settle_provider_attempt(
    reservation: Reservation,
    usage: ProviderUsage | None,
    outcome: str,
    *,
    db: DatabaseService,
    rate_card: Any | None = None,
) -> LedgerEntry:
    """Settle observed usage, release unused reservation, or retain upper bound on uncertain."""
    normalized = outcome.strip().lower()
    if normalized not in {"succeeded", "failed", "uncertain"}:
        raise InvalidInputError(f"Invalid attempt outcome: {outcome!r}")

    bound_cost = reservation.bound.max_cost_micro_usd
    reported_cost = 0
    uncertain_cost = 0
    event_type = "failed"
    obs_in = usage.input_tokens if usage is not None else None
    obs_out = usage.output_tokens if usage is not None else None

    if normalized == "succeeded":
        event_type = "settled"
        if usage is not None and usage.actual_cost_micro_usd is not None:
            reported_cost = int(usage.actual_cost_micro_usd)
        elif usage is not None and rate_card is not None:
            reported_cost = rate_card.estimate_micro_usd(
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                image_count=usage.image_count,
            )
        else:
            reported_cost = bound_cost
    elif normalized == "uncertain":
        event_type = "uncertain"
        uncertain_cost = bound_cost

    ledger_id = f"led_{uuid.uuid4().hex}"
    lock_ids = sorted(
        w for w in (reservation.run_window_id, reservation.broad_window_id) if w is not None
    )

    with db.engine.begin() as conn:
        for wid in lock_ids:
            conn.execute(
                text("SELECT window_id FROM budget_windows WHERE window_id = :wid FOR UPDATE"),
                {"wid": wid},
            )

        row = conn.execute(
            text("SELECT status FROM provider_attempts WHERE attempt_id = :aid FOR UPDATE"),
            {"aid": reservation.attempt_id},
        ).first()
        if not row:
            raise PrerequisiteBlockedError(f"Unknown attempt '{reservation.attempt_id}'")
        if row[0] in {"succeeded", "failed", "uncertain"}:
            raise PrerequisiteBlockedError(
                f"Attempt '{reservation.attempt_id}' is already settled as '{row[0]}'"
            )

        conn.execute(
            text(
                "UPDATE provider_attempts "
                "SET status = :status, actual_cost_micro_usd = :actual_cost, "
                "observed_input_tokens = :obs_in, observed_output_tokens = :obs_out, "
                "settled_at = NOW() "
                "WHERE attempt_id = :aid"
            ),
            {
                "status": normalized,
                "actual_cost": reported_cost if normalized == "succeeded" else None,
                "obs_in": obs_in,
                "obs_out": obs_out,
                "aid": reservation.attempt_id,
            },
        )

        for wid in lock_ids:
            conn.execute(
                text(
                    "UPDATE budget_windows "
                    "SET reserved_cost_micro_usd = GREATEST(0, reserved_cost_micro_usd - :bound), "
                    "settled_cost_micro_usd = settled_cost_micro_usd + :reported, "
                    "uncertain_cost_micro_usd = uncertain_cost_micro_usd + :uncertain, "
                    "updated_at = NOW() "
                    "WHERE window_id = :wid"
                ),
                {
                    "bound": bound_cost,
                    "reported": reported_cost,
                    "uncertain": uncertain_cost,
                    "wid": wid,
                },
            )

        conn.execute(
            text(
                "INSERT INTO provider_usage_ledger "
                "(ledger_id, attempt_id, run_id, centre_id, stage, event_type, "
                "reserved_cost_micro_usd, reported_cost_micro_usd, uncertain_cost_micro_usd, "
                "is_retry, provider_alias, model_name, outcome_detail) "
                "VALUES (:lid, :aid, :run_id, :cid, :stage, :event_type, "
                ":reserved, :reported, :uncertain, :is_retry, :provider, :model, :detail)"
            ),
            {
                "lid": ledger_id,
                "aid": reservation.attempt_id,
                "run_id": reservation.run_id,
                "cid": reservation.centre_id,
                "stage": reservation.stage,
                "event_type": event_type,
                "reserved": bound_cost,
                "reported": reported_cost,
                "uncertain": uncertain_cost,
                "is_retry": reservation.is_retry,
                "provider": reservation.provider_alias,
                "model": reservation.model_name,
                "detail": normalized,
            },
        )

    return LedgerEntry(
        ledger_id=ledger_id,
        attempt_id=reservation.attempt_id,
        run_id=reservation.run_id,
        centre_id=reservation.centre_id,
        stage=reservation.stage,
        event_type=event_type,
        reserved_cost_micro_usd=bound_cost,
        reported_cost_micro_usd=reported_cost,
        uncertain_cost_micro_usd=uncertain_cost,
        is_retry=reservation.is_retry,
        provider_alias=reservation.provider_alias,
        model_name=reservation.model_name,
        outcome_detail=normalized,
    )


def _record_cache_hit(
    *,
    db: DatabaseService,
    scope: Scope,
    policy: GatewayPolicy,
    request: ProviderRequest,
) -> LedgerEntry:
    ledger_id = f"led_{uuid.uuid4().hex}"
    with db.engine.begin() as conn:
        _ensure_budget_windows(conn, policy, policy.run_id)
        conn.execute(
            text(
                "INSERT INTO provider_usage_ledger "
                "(ledger_id, attempt_id, run_id, centre_id, stage, event_type, "
                "reserved_cost_micro_usd, reported_cost_micro_usd, uncertain_cost_micro_usd, "
                "is_retry, provider_alias, model_name, outcome_detail) "
                "VALUES (:lid, NULL, :run_id, :cid, :stage, 'cache_hit', 0, 0, 0, "
                ":is_retry, :provider, :model, 'cache_hit')"
            ),
            {
                "lid": ledger_id,
                "run_id": policy.run_id,
                "cid": scope.centre_id,
                "stage": request.stage,
                "is_retry": request.attempt_number > 1,
                "provider": request.provider_alias,
                "model": request.model_name,
            },
        )
    return LedgerEntry(
        ledger_id=ledger_id,
        attempt_id=None,
        run_id=policy.run_id,
        centre_id=scope.centre_id,
        stage=request.stage,
        event_type="cache_hit",
        reserved_cost_micro_usd=0,
        reported_cost_micro_usd=0,
        uncertain_cost_micro_usd=0,
        is_retry=request.attempt_number > 1,
        provider_alias=request.provider_alias,
        model_name=request.model_name,
        outcome_detail="cache_hit",
    )


# 6. run_provider_call
def run_provider_call(
    scope: Scope,
    request: ProviderRequest,
    mode: ExecutionMode | str,
    *,
    db: DatabaseService,
    storage: PrivateBlobStorage,
    adapter: ProviderAdapter,
    policy: GatewayPolicy,
) -> GatewayResult:
    """Serve scoped cache hit or enforce gateway budget/dispatch/settlement for live mode."""
    parsed_mode = mode if isinstance(mode, ExecutionMode) else ExecutionMode(mode.strip().lower())
    cache_key = build_provider_cache_key(scope, request)

    if parsed_mode == ExecutionMode.DRY_RUN:
        cached = _read_cached_payload(storage, scope, cache_key)
        return GatewayResult(
            status="dry_run",
            cache_key=cache_key.key_hash,
            response_payload=cached,
            route_to_review=False,
        )

    cached = _read_cached_payload(storage, scope, cache_key)
    if cached is not None:
        entry = _record_cache_hit(db=db, scope=scope, policy=policy, request=request)
        return GatewayResult(
            status="cache_hit",
            cache_key=cache_key.key_hash,
            response_payload=cached,
            route_to_review=False,
            ledger_entry=entry,
        )

    if parsed_mode == ExecutionMode.REPLAY:
        raise PrerequisiteBlockedError(
            f"Replay cache miss for key '{cache_key.key_hash}' in centre '{scope.centre_id}'"
        )

    # Explicit live mode
    bound = _compute_bound(request, policy)
    reservation_or_blocked = reserve_provider_attempt(
        scope,
        policy.run_id,
        request,
        bound,
        db=db,
        policy=policy,
    )
    if isinstance(reservation_or_blocked, BudgetBlocked):
        return GatewayResult(
            status="blocked",
            cache_key=cache_key.key_hash,
            route_to_review=reservation_or_blocked.route_to_review,
            blocked=reservation_or_blocked,
        )

    reservation = reservation_or_blocked
    result = dispatch_provider_request(reservation, adapter, db=db)
    entry = settle_provider_attempt(
        reservation,
        result.usage,
        result.status,
        db=db,
        rate_card=policy.rate_card,
    )

    if result.status == "succeeded" and result.response_payload is not None:
        _write_cached_payload(storage, scope, cache_key, result.response_payload)
        return GatewayResult(
            status="succeeded",
            cache_key=cache_key.key_hash,
            response_payload=result.response_payload,
            route_to_review=False,
            attempt_id=reservation.attempt_id,
            ledger_entry=entry,
        )

    return GatewayResult(
        status=result.status,
        cache_key=cache_key.key_hash,
        response_payload=None,
        route_to_review=True,
        attempt_id=reservation.attempt_id,
        ledger_entry=entry,
    )


# 7. report_provider_usage
def report_provider_usage(
    run_id: str,
    *,
    db: DatabaseService,
    centre_id: str | None = None,
) -> UsageSummary:
    """Summarize attempts, retries, cache hits, reserved/reported/uncertain costs, and blocks."""
    where_clause = "WHERE run_id = :run_id"
    params: dict[str, Any] = {"run_id": run_id}
    if centre_id is not None:
        where_clause += " AND centre_id = :centre_id"
        params["centre_id"] = centre_id

    with db.engine.connect() as conn:
        attempt_rows = conn.execute(
            text(
                f"SELECT stage, is_retry, status, reserved_cost_micro_usd "
                f"FROM provider_attempts {where_clause}"
            ),
            params,
        ).mappings().all()

        ledger_rows = conn.execute(
            text(
                f"SELECT stage, event_type, reserved_cost_micro_usd, "
                f"reported_cost_micro_usd, uncertain_cost_micro_usd "
                f"FROM provider_usage_ledger {where_clause}"
            ),
            params,
        ).mappings().all()

    attempts = len(attempt_rows)
    retries = sum(1 for r in attempt_rows if bool(r["is_retry"]))
    active_reserved = sum(
        int(r["reserved_cost_micro_usd"])
        for r in attempt_rows
        if r["status"] in {"reserved", "dispatching"}
    )

    cache_hits = 0
    reported_cost = 0
    uncertain_charges = 0
    budget_blocks = 0
    per_stage: dict[str, dict[str, int]] = {}

    def _stage_bucket(stage_name: str) -> dict[str, int]:
        if stage_name not in per_stage:
            per_stage[stage_name] = {
                "attempts": 0,
                "retries": 0,
                "cache_hits": 0,
                "reserved_cost_micro_usd": 0,
                "reported_cost_micro_usd": 0,
                "uncertain_charges_micro_usd": 0,
                "budget_blocks": 0,
            }
        return per_stage[stage_name]

    for r in attempt_rows:
        bucket = _stage_bucket(str(r["stage"]))
        bucket["attempts"] += 1
        if bool(r["is_retry"]):
            bucket["retries"] += 1
        if r["status"] in {"reserved", "dispatching"}:
            bucket["reserved_cost_micro_usd"] += int(r["reserved_cost_micro_usd"])

    for r in ledger_rows:
        bucket = _stage_bucket(str(r["stage"]))
        ev = str(r["event_type"])
        if ev == "cache_hit":
            cache_hits += 1
            bucket["cache_hits"] += 1
        elif ev == "settled":
            cost = int(r["reported_cost_micro_usd"])
            reported_cost += cost
            bucket["reported_cost_micro_usd"] += cost
        elif ev == "uncertain":
            ucost = int(r["uncertain_cost_micro_usd"])
            uncertain_charges += ucost
            bucket["uncertain_charges_micro_usd"] += ucost
        elif ev == "blocked":
            budget_blocks += 1
            bucket["budget_blocks"] += 1

    return UsageSummary(
        run_id=run_id,
        attempts=attempts,
        retries=retries,
        cache_hits=cache_hits,
        reserved_cost_micro_usd=active_reserved,
        reported_cost_micro_usd=reported_cost,
        uncertain_charges_micro_usd=uncertain_charges,
        budget_blocks=budget_blocks,
        per_stage=per_stage,
    )
