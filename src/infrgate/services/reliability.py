"""
Reliability layer: Timeout, Retry, Circuit Breaker, and Failover.

Spec reference: 08-reliability.md
"""

from __future__ import annotations

import asyncio
import random
import time
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from typing import Any, AsyncGenerator

import structlog
from fastapi import HTTPException
from redis.asyncio import Redis
from redis.exceptions import RedisError

from infrgate.exceptions import (
    ProviderAuthError,
    ProviderError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from infrgate.providers.base import ProviderAdapter, ProviderRequest, ProviderResponse
from infrgate.schemas.streaming import StreamChunk

logger = structlog.get_logger()


@dataclass
class TimeoutConfig:
    connect_timeout_s: float = 5.0
    read_timeout_s: float = 30.0
    total_timeout_s: float = 60.0
    stream_read_timeout_s: float = 10.0


async def execute_with_timeout(
    adapter: ProviderAdapter,
    request: ProviderRequest,
    timeout: TimeoutConfig,
) -> ProviderResponse:
    try:
        return await asyncio.wait_for(
            adapter.complete(request),
            timeout=timeout.total_timeout_s,
        )
    except asyncio.TimeoutError:
        from infrgate.metrics import PROVIDER_TIMEOUTS_TOTAL
        PROVIDER_TIMEOUTS_TOTAL.labels(provider=adapter.provider_name).inc()
        raise ProviderTimeoutError(adapter.provider_name, timeout.total_timeout_s)


@dataclass
class RetryPolicy:
    max_attempts: int = 3
    base_delay_s: float = 0.5
    max_delay_s: float = 8.0
    jitter: bool = True
    retryable_errors: set = field(
        default_factory=lambda: {
            ProviderTimeoutError,
            ProviderRateLimitError,
        }
    )


def calculate_delay(attempt: int, policy: RetryPolicy) -> float:
    delay = min(
        policy.base_delay_s * (2**attempt),
        policy.max_delay_s,
    )
    if policy.jitter:
        delay = random.uniform(0, delay)
    return delay


async def execute_with_retry(
    adapter: ProviderAdapter,
    request: ProviderRequest,
    timeout: TimeoutConfig,
    retry_policy: RetryPolicy,
) -> ProviderResponse:
    last_error: ProviderError | None = None

    for attempt in range(retry_policy.max_attempts):
        try:
            return await execute_with_timeout(adapter, request, timeout)
        except ProviderError as e:
            last_error = e
            if not getattr(e, "retryable", False) or attempt == retry_policy.max_attempts - 1:
                raise

            delay = calculate_delay(attempt, retry_policy)
            logger.warning(
                "provider_retry",
                provider=adapter.provider_name,
                attempt=attempt + 1,
                max_attempts=retry_policy.max_attempts,
                delay_s=delay,
                error=str(e),
                request_id=request.request_id,
            )
            from infrgate.metrics import PROVIDER_RETRIES_TOTAL
            PROVIDER_RETRIES_TOTAL.labels(provider=adapter.provider_name).inc()
            await asyncio.sleep(delay)

    if last_error:
        raise last_error
    raise RuntimeError("Unexpected end of retry loop")


class CircuitState(str, Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass
class CircuitBreakerConfig:
    failure_threshold: int = 5
    failure_window_s: int = 60
    recovery_timeout_s: int = 30
    success_threshold: int = 2
    half_open_max_requests: int = 3


def _circuit_key(provider: str) -> str:
    return f"infrgate:circuit:{provider}"


async def get_circuit_state(redis: Redis, provider: str, config: CircuitBreakerConfig) -> CircuitState:
    """
    Read the breaker state, moving OPEN -> HALF_OPEN once the cooldown passes.

    The Redis client is created with decode_responses=True, so every field
    and value here is a str. Fails open (CLOSED) if Redis is unavailable.
    """
    key = _circuit_key(provider)
    try:
        data = await redis.hgetall(key)  # type: ignore
        if not data:
            return CircuitState.CLOSED

        state = data.get("state", "closed")
        if state == "open":
            if time.time() - float(data.get("opened_at", 0)) < config.recovery_timeout_s:
                return CircuitState.OPEN
            await redis.hset(key, mapping={"state": "half_open", "success_count": "0"})  # type: ignore
            await redis.delete(f"{key}:probes")
            _record_transition(provider, "open_to_half_open", 2)
            return CircuitState.HALF_OPEN

        return CircuitState(state)
    except RedisError as e:
        logger.warning("circuit_breaker_degraded", provider=provider, error=str(e))
        return CircuitState.CLOSED


def _record_transition(provider: str, transition: str, gauge_value: int) -> None:
    from infrgate.metrics import CIRCUIT_STATE_CHANGES_TOTAL, PROVIDER_CIRCUIT_STATE

    CIRCUIT_STATE_CHANGES_TOTAL.labels(provider=provider, transition=transition).inc()
    PROVIDER_CIRCUIT_STATE.labels(provider=provider).set(gauge_value)


async def acquire_circuit_permit(redis: Redis, provider: str, config: CircuitBreakerConfig) -> bool:
    """
    May a request be sent to this provider right now?

    HALF_OPEN admits at most `half_open_max_requests` probes at a time, so a
    recovering provider is not hit with the full traffic at once.
    """
    state = await get_circuit_state(redis, provider, config)
    if state == CircuitState.OPEN:
        return False
    if state == CircuitState.CLOSED:
        return True

    probes_key = f"{_circuit_key(provider)}:probes"
    try:
        in_flight = await redis.incr(probes_key)
        # TTL stops a crashed or cancelled probe from holding its slot forever.
        await redis.expire(probes_key, config.recovery_timeout_s)
        if in_flight > config.half_open_max_requests:
            await redis.decr(probes_key)
            return False
    except RedisError:
        pass
    return True


def counts_against_provider(error: ProviderError) -> bool:
    """
    Only provider-side faults trip the breaker. A 400 caused by one client's
    bad input must not take the provider away from every other tenant.
    """
    return error.retryable or isinstance(error, ProviderAuthError)


async def record_circuit_result(
    redis: Redis,
    provider: str,
    success: bool,
    config: CircuitBreakerConfig,
) -> None:
    """
    Feed one call outcome into the breaker.

    CLOSED counts failures in a sliding window (a sorted set scored by time),
    so five failures spread over an hour do not trip it, but five within
    `failure_window_s` do.
    """
    key = _circuit_key(provider)
    failures_key = f"{key}:failures"
    try:
        state = await get_circuit_state(redis, provider, config)

        if state == CircuitState.CLOSED:
            if success:
                return
            now = time.time()
            pipe = redis.pipeline(transaction=True)
            pipe.zremrangebyscore(failures_key, 0, now - config.failure_window_s)
            pipe.zadd(failures_key, {uuid.uuid4().hex: now})
            pipe.zcard(failures_key)
            pipe.expire(failures_key, config.failure_window_s)
            failures = (await pipe.execute())[2]
            if failures >= config.failure_threshold:
                await redis.hset(key, mapping={"state": "open", "opened_at": str(now)})  # type: ignore
                await redis.delete(failures_key)
                logger.error("circuit_opened", provider=provider)
                _record_transition(provider, "closed_to_open", 1)

        elif state == CircuitState.HALF_OPEN:
            await redis.decr(f"{key}:probes")
            if not success:
                await redis.hset(  # type: ignore
                    key, mapping={"state": "open", "opened_at": str(time.time()), "success_count": "0"}
                )
                logger.warning("circuit_reopened", provider=provider)
                _record_transition(provider, "half_open_to_open", 1)
                return
            if await redis.hincrby(key, "success_count", 1) >= config.success_threshold:  # type: ignore
                await redis.delete(key, failures_key, f"{key}:probes")
                logger.info("circuit_closed", provider=provider)
                _record_transition(provider, "half_open_to_closed", 0)
    except RedisError as e:
        logger.warning("circuit_breaker_degraded", provider=provider, error=str(e))


@dataclass
class EligibleProvider:
    adapter: ProviderAdapter
    config: Any  # Actually ProviderConfig, but typed to avoid circular import
    timeout_config: TimeoutConfig
    retry_policy: RetryPolicy
    upstream_model: str | None = None  # Set when the requested name is an alias


@dataclass
class RoutingDecision:
    request_id: str
    requested_model: str
    eligible_providers: list[str]
    selected_provider: str | None = None
    upstream_model: str | None = None
    fallback_used: bool = False
    reason: str = ""
    scores: dict[str, dict] | None = None
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    tenant_id: str | None = None


async def execute_with_failover(
    providers: list[EligibleProvider],
    request: ProviderRequest,
    redis: Redis,
    cb_config: CircuitBreakerConfig,
    scores: dict[str, dict] | None = None,
    tenant_id: str | None = None,
) -> tuple[ProviderResponse, RoutingDecision]:
    """Execute request with failover across providers."""
    errors = []
    decision = RoutingDecision(
        request_id=request.request_id,
        requested_model=request.model,
        eligible_providers=[p.adapter.provider_name for p in providers],
        scores=scores,
        tenant_id=tenant_id,
    )

    for i, provider in enumerate(providers):
        if not await acquire_circuit_permit(redis, provider.adapter.provider_name, cb_config):
            errors.append(f"{provider.adapter.provider_name}: circuit open")
            continue

        upstream_model = provider.upstream_model or request.model
        upstream_request = replace(request, model=upstream_model)
        start_time = time.monotonic()
        try:
            response = await execute_with_retry(
                provider.adapter,
                upstream_request,
                provider.timeout_config,
                provider.retry_policy,
            )
            from infrgate.metrics import PROVIDER_REQUESTS_TOTAL, PROVIDER_LATENCY, FAILOVERS_TOTAL
            PROVIDER_REQUESTS_TOTAL.labels(provider=provider.adapter.provider_name, status="success").inc()
            
            latency_ms = int((time.monotonic() - start_time) * 1000)
            PROVIDER_LATENCY.labels(provider=provider.adapter.provider_name).observe(latency_ms / 1000.0)
            
            if i > 0:
                FAILOVERS_TOTAL.labels(
                    from_provider=providers[0].adapter.provider_name,
                    to_provider=provider.adapter.provider_name
                ).inc()
            from infrgate.services.scoring import record_health_signal, log_routing_decision
            await record_health_signal(redis, provider.adapter.provider_name, latency_ms, False)
            await record_circuit_result(redis, provider.adapter.provider_name, True, cb_config)

            decision.selected_provider = provider.adapter.provider_name
            decision.upstream_model = upstream_model
            decision.fallback_used = i > 0
            if not decision.reason:
                decision.reason = "fallback" if i > 0 else "primary"
                
            await log_routing_decision(redis, decision)
            return response, decision

        except ProviderError as e:
            from infrgate.metrics import PROVIDER_REQUESTS_TOTAL
            PROVIDER_REQUESTS_TOTAL.labels(provider=provider.adapter.provider_name, status="error").inc()
            
            latency_ms = int((time.monotonic() - start_time) * 1000)
            from infrgate.services.scoring import record_health_signal
            await record_health_signal(redis, provider.adapter.provider_name, latency_ms, True)
            await record_circuit_result(
                redis, provider.adapter.provider_name, not counts_against_provider(e), cb_config
            )
            errors.append(f"{provider.adapter.provider_name}: {e.message}")

            if not counts_against_provider(e):
                raise

    raise HTTPException(
        503,
        detail={
            "error": {
                "type": "provider_unavailable",
                "message": "All providers failed.",
                "details": errors,
            }
        },
    )


async def execute_stream_with_failover(
    providers: list[EligibleProvider],
    request: ProviderRequest,
    redis: Redis,
    cb_config: CircuitBreakerConfig,
    scores: dict[str, dict] | None = None,
    tenant_id: str | None = None,
) -> tuple[AsyncGenerator[StreamChunk, None], RoutingDecision]:
    """Execute streaming request with failover across providers (before first chunk)."""
    errors = []
    decision = RoutingDecision(
        request_id=request.request_id,
        requested_model=request.model,
        eligible_providers=[p.adapter.provider_name for p in providers],
        scores=scores,
        tenant_id=tenant_id,
    )

    for i, provider in enumerate(providers):
        if not await acquire_circuit_permit(redis, provider.adapter.provider_name, cb_config):
            errors.append(f"{provider.adapter.provider_name}: circuit open")
            continue

        upstream_model = provider.upstream_model or request.model
        upstream_request = replace(request, model=upstream_model)
        start_time = time.monotonic()
        try:
            stream = provider.adapter.stream(upstream_request)

            try:
                first_chunk = await asyncio.wait_for(
                    anext(stream),
                    timeout=provider.timeout_config.total_timeout_s
                )
            except asyncio.TimeoutError:
                raise ProviderTimeoutError(provider.adapter.provider_name, provider.timeout_config.total_timeout_s)

            latency_ms = int((time.monotonic() - start_time) * 1000)
            from infrgate.metrics import PROVIDER_REQUESTS_TOTAL, PROVIDER_LATENCY, FAILOVERS_TOTAL
            PROVIDER_REQUESTS_TOTAL.labels(provider=provider.adapter.provider_name, status="success").inc()
            PROVIDER_LATENCY.labels(provider=provider.adapter.provider_name).observe(latency_ms / 1000.0)
            if i > 0:
                FAILOVERS_TOTAL.labels(
                    from_provider=providers[0].adapter.provider_name,
                    to_provider=provider.adapter.provider_name,
                ).inc()
            from infrgate.services.scoring import record_health_signal, log_routing_decision
            await record_health_signal(redis, provider.adapter.provider_name, latency_ms, False)
            await record_circuit_result(redis, provider.adapter.provider_name, True, cb_config)

            decision.selected_provider = provider.adapter.provider_name
            decision.upstream_model = upstream_model
            decision.fallback_used = i > 0
            if not decision.reason:
                decision.reason = "fallback" if i > 0 else "primary"
                
            await log_routing_decision(redis, decision)

            # Bind this iteration's values; the generator runs after the loop ends.
            async def stream_generator(
                stream=stream, first_chunk=first_chunk, provider=provider
            ) -> AsyncGenerator[StreamChunk, None]:
                try:
                    yield first_chunk
                    while True:
                        try:
                            chunk = await asyncio.wait_for(
                                anext(stream),
                                timeout=provider.timeout_config.stream_read_timeout_s
                            )
                            yield chunk
                        except StopAsyncIteration:
                            break
                        except asyncio.TimeoutError:
                            raise ProviderTimeoutError(provider.adapter.provider_name, provider.timeout_config.stream_read_timeout_s)
                except ProviderError as e:
                    # Too late to fail over (bytes already sent), but the breaker must know.
                    if counts_against_provider(e):
                        await record_circuit_result(redis, provider.adapter.provider_name, False, cb_config)
                    raise
                finally:
                    if hasattr(stream, 'aclose'):
                        await stream.aclose()

            return stream_generator(), decision

        except ProviderError as e:
            import structlog
            structlog.get_logger().error("provider_error_caught", provider=provider.adapter.provider_name, error=str(e), type=type(e).__name__)
            latency_ms = int((time.monotonic() - start_time) * 1000)
            from infrgate.services.scoring import record_health_signal
            await record_health_signal(redis, provider.adapter.provider_name, latency_ms, True)
            await record_circuit_result(
                redis, provider.adapter.provider_name, not counts_against_provider(e), cb_config
            )
            errors.append(f"{provider.adapter.provider_name}: {e.message}")

            if not counts_against_provider(e):
                raise
        except StopAsyncIteration:
            import structlog
            structlog.get_logger().error("provider_stream_ended", provider=provider.adapter.provider_name)
            latency_ms = int((time.monotonic() - start_time) * 1000)
            from infrgate.services.scoring import record_health_signal
            await record_health_signal(redis, provider.adapter.provider_name, latency_ms, True)
            await record_circuit_result(redis, provider.adapter.provider_name, False, cb_config)
            errors.append(f"{provider.adapter.provider_name}: Stream ended before first chunk")
        except Exception as e:
            import structlog
            structlog.get_logger().error("provider_unhandled_exception", provider=provider.adapter.provider_name, error=str(e), type=type(e).__name__)
            latency_ms = int((time.monotonic() - start_time) * 1000)
            from infrgate.services.scoring import record_health_signal
            await record_health_signal(redis, provider.adapter.provider_name, latency_ms, True)
            await record_circuit_result(redis, provider.adapter.provider_name, False, cb_config)
            errors.append(f"{provider.adapter.provider_name}: {type(e).__name__}: {str(e)}")

    raise HTTPException(
        503,
        detail={
            "error": {
                "type": "provider_unavailable",
                "message": "All providers failed.",
                "details": errors,
            }
        },
    )
