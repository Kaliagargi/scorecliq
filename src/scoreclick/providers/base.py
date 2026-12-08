"""Provider adapter protocol and Stage 01/01A transport contracts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Protocol

from scoreclick.core.errors import ConfigError
from scoreclick.core.settings import Settings

if TYPE_CHECKING:
    from scoreclick.gateway.models import ProviderRequest, ProviderResult, Reservation


class UncertainDispatchError(RuntimeError):
    """Raised when a transport fails after send or with unknown send status."""


class ProviderRejectedError(RuntimeError):
    """Raised on explicit pre-execution or non-uncertain provider rejection."""


class ProviderAdapter(Protocol):
    """Provider-neutral contract implemented by OCR/grading adapters."""

    alias: str
    timeout_s: float
    sdk_retries_disabled: bool

    def dispatch(self, reservation: Reservation, request: ProviderRequest) -> ProviderResult:
        """Execute a single reserved attempt with zero hidden SDK retries."""

    def close(self) -> None:
        """Release adapter resources."""


@dataclass
class ConfiguredProviderAdapter:
    """Provider handle initialized with explicit timeout and zero hidden SDK retries."""

    alias: str
    timeout_s: float
    live_capable: bool = False
    sdk_retries_disabled: bool = True
    transport: Callable[[Reservation, ProviderRequest], ProviderResult] | None = None
    closed: bool = False

    def dispatch(self, reservation: Reservation, request: ProviderRequest) -> ProviderResult:
        """Dispatch through configured stub/live transport without hidden retries."""
        from scoreclick.gateway.models import ProviderResult, ProviderUsage

        if self.closed:
            raise ProviderRejectedError("provider_adapter_closed")
        if not self.sdk_retries_disabled:
            raise ConfigError("Provider adapter must disable hidden SDK retries")
        if self.transport is not None:
            return self.transport(reservation, request)
        if self.alias == "stub":
            return ProviderResult(
                attempt_id=reservation.attempt_id,
                status="succeeded",
                response_payload={"stub": True, "stage": request.stage, "claim": request.request_claim},
                usage=ProviderUsage(
                    input_tokens=reservation.bound.input_tokens_bound,
                    output_tokens=min(64, reservation.bound.output_tokens_bound),
                    image_count=reservation.bound.image_count_bound,
                ),
            )
        raise ProviderRejectedError(f"No live transport configured for provider '{self.alias}'")

    def close(self) -> None:
        self.closed = True


SUPPORTED_PROVIDER_ALIASES = frozenset({"stub", "gemini", "openai", "anthropic"})


def build_provider_adapter(settings: Settings) -> ConfiguredProviderAdapter:
    """Initialize a provider adapter handle with explicit timeout without making live calls."""
    alias = settings.provider_alias.strip().lower()
    if alias not in SUPPORTED_PROVIDER_ALIASES:
        supported = ", ".join(sorted(SUPPORTED_PROVIDER_ALIASES))
        raise ConfigError(
            f"Unsupported provider alias '{settings.provider_alias}'; supported: {supported}"
        )
    return ConfiguredProviderAdapter(
        alias=alias,
        timeout_s=settings.limits.provider_timeout_s,
        live_capable=(alias != "stub" and bool(settings.provider_api_key)),
        sdk_retries_disabled=True,
    )
