"""
Chat completions endpoint — OpenAI-compatible POST /v1/chat/completions.

Order of work:
  1. Authenticate and enforce requests-per-minute (dependencies)
  2. Check the model is allowed for this tenant
  3. Claim the idempotency slot, or replay the stored response
  4. Check spend cap and tokens-per-minute
  5. Resolve, filter and score providers; call with retry and failover
  6. Settle the ledger row exactly once, whatever happened
  7. Respond, as JSON or Server-Sent Events

For streaming requests the provider is selected before the response starts,
so "no provider available" is a real HTTP error status. Failover stops once
the first chunk has been received.

Spec reference: 02-api-design.md §3.1
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Any, Awaitable, Callable

import anyio
import structlog
from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from infrgate.api.dependencies import enforce_rate_limit, enforce_token_limit, rate_limit_headers
from infrgate.auth.policy import check_model_authorization, check_spend_cap
from infrgate.db.engine import get_db
from infrgate.db.models.provider_config import ProviderConfig
from infrgate.db.models.tenant import Tenant
from infrgate.exceptions import ProviderError, ProviderTimeoutError
from infrgate.providers.base import ProviderRequest
from infrgate.schemas.chat import ChatCompletionRequest, build_completion_response
from infrgate.schemas.streaming import StreamChunk, StreamUsageTracker
from infrgate.services.idempotency import (
    claim_or_replay_request,
    finalize_request,
    heartbeat,
    request_fingerprint,
)
from infrgate.services.reliability import (
    CircuitBreakerConfig,
    execute_stream_with_failover,
    execute_with_failover,
)
from infrgate.services.routing import filter_healthy, resolve_providers
from infrgate.services.scoring import score_providers
from infrgate.services.usage_service import calculate_cost_microcents, estimate_prompt_tokens

logger = structlog.get_logger()

router = APIRouter()

# Kept below the idempotency lease, so a live request is never taken over.
REQUEST_DEADLINE_S = 150.0
HEARTBEAT_INTERVAL_S = 30.0


async def _run_to_completion(work: Awaitable[Any]) -> Any:
    """
    Await `work` even if the caller is being cancelled, then re-raise.

    Covers both kinds of cancellation: anyio cancel scopes (what Starlette
    uses on client disconnect) and a plain asyncio Task.cancel().
    """
    task = asyncio.ensure_future(work)
    with anyio.CancelScope(shield=True):
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            raise


class _Settlement:
    """
    Settles one ledger row, at most once.

    It uses its own database session: the request's session may be closed, or
    in an unusable state, by the time a cancelled stream gets here.
    """

    def __init__(self, session_factory, row_id: uuid.UUID, tenant_id: uuid.UUID, request_id: str):
        self._session_factory = session_factory
        self._row_id = row_id
        self._tenant_id = tenant_id
        self._request_id = request_id
        self.done = False

    async def settle(self, **fields: Any) -> None:
        if self.done:
            return
        self.done = True
        await _run_to_completion(self._write(fields))

    async def _write(self, fields: dict[str, Any]) -> None:
        try:
            async with self._session_factory() as session:
                await finalize_request(
                    db=session, row_id=self._row_id, tenant_id=self._tenant_id, **fields
                )
        except Exception as e:
            # Do not turn a successful completion into a 500. The row stays
            # pending and its lease expires.
            logger.error("usage_finalize_failed", error=str(e), request_id=self._request_id)

    async def heartbeat(self) -> None:
        try:
            async with self._session_factory() as session:
                await heartbeat(session, self._row_id)
        except Exception as e:
            logger.warning("idempotency_heartbeat_failed", error=str(e), request_id=self._request_id)


class _SettlingStreamingResponse(StreamingResponse):
    """
    A StreamingResponse that always runs `on_close`.

    On disconnect the body generator may be left suspended, or never started
    at all, so its own `finally` block is not enough.
    """

    def __init__(self, content, on_close: Callable[[], Awaitable[None]], **kwargs: Any):
        super().__init__(content, **kwargs)
        self._on_close = on_close

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await self._on_close()


def _count_tokens(tenant_id: str, prompt_tokens: int, completion_tokens: int) -> None:
    from infrgate.metrics import TOKENS_TOTAL

    if prompt_tokens:
        TOKENS_TOTAL.labels(tenant=tenant_id, type="prompt").inc(prompt_tokens)
    if completion_tokens:
        TOKENS_TOTAL.labels(tenant=tenant_id, type="completion").inc(completion_tokens)


def _rates_for(provider_configs, provider_name: str | None) -> dict:
    config = next((c for c in provider_configs if c.provider_name == provider_name), None)
    return config.cost_per_1k_tokens if config else {}


def _routing_headers(decision) -> dict[str, str]:
    """Tell the caller which provider and upstream model actually answered."""
    headers = {}
    if decision.selected_provider:
        headers["X-InfrGate-Provider"] = decision.selected_provider
    if decision.upstream_model:
        headers["X-InfrGate-Model"] = decision.upstream_model
    return headers


def _sse_headers(request: Request) -> dict[str, str]:
    return {
        "Cache-Control": "no-cache",
        "X-Request-ID": request.state.request_id,
        **rate_limit_headers(request),
    }


def _replay_response(request: Request, cached: dict, stream: bool):
    """Return a stored completion in whichever shape this caller asked for."""
    headers = {
        "X-Request-ID": request.state.request_id,
        "Idempotency-Replayed": "true",
        **rate_limit_headers(request),
    }
    if not stream:
        return JSONResponse(content=cached, headers=headers)

    choice = cached["choices"][0]
    common = {"id": cached["id"].removeprefix("chatcmpl-"), "model": cached["model"]}
    chunks = [
        StreamChunk(**common, delta_role="assistant", delta_content=choice["message"]["content"]),
        StreamChunk(**common, finish_reason=choice.get("finish_reason"), usage=cached.get("usage")),
    ]
    events = [chunk.to_sse_event() for chunk in chunks] + ["data: [DONE]\n\n"]
    return StreamingResponse(iter(events), media_type="text/event-stream", headers=headers)


@router.post("/chat/completions")
async def chat_completions(
    request: Request,
    body: ChatCompletionRequest,
    tenant: Tenant = Depends(enforce_rate_limit),
    db: AsyncSession = Depends(get_db),
    idempotency_key: str | None = Header(None, alias="Idempotency-Key", max_length=255),
):
    """OpenAI-compatible chat completion endpoint."""
    request_id = request.state.request_id
    tenant_id = tenant.id
    tenant_label = str(tenant_id)
    request.state.tenant_id = tenant_label

    logger.info(
        "request_started",
        method="POST",
        path="/v1/chat/completions",
        tenant_id=tenant_label,
        model=body.model,
        idempotency_key=idempotency_key,
    )

    check_model_authorization(tenant, body.model)
    # Set only after authorization, which keeps the metric label set bounded.
    request.state.requested_model = body.model

    claim = await claim_or_replay_request(
        db=db,
        idempotency_key=idempotency_key,
        tenant_id=tenant_id,
        request_id=request_id,
        model=body.model,
        # `stream` changes the response shape, not what was asked.
        request_hash=request_fingerprint(body.model_dump(exclude={"stream"})),
    )
    if claim.replay is not None:
        return _replay_response(request, claim.replay, body.stream)

    settlement = _Settlement(request.app.state.db_session_factory, claim.row_id, tenant_id, request_id)
    started = time.monotonic()

    def elapsed_ms() -> int:
        return int((time.monotonic() - started) * 1000)

    try:
        messages = [m.model_dump() for m in body.messages]
        estimated_prompt_tokens = estimate_prompt_tokens(messages)
        check_spend_cap(tenant)
        await enforce_token_limit(request, tenant, estimated_prompt_tokens)

        provider_configs = (await db.execute(select(ProviderConfig))).scalars().all()
        # End the transaction so no connection is held during the upstream call.
        await db.commit()

        redis = request.app.state.redis
        cb_config = CircuitBreakerConfig()
        eligible = resolve_providers(body.model, request.app.state.provider_registry, provider_configs)
        healthy = await filter_healthy(eligible, redis, cb_config)
        ranked, scores = await score_providers(healthy, body.model, redis)

        provider_request = ProviderRequest(
            model=body.model,
            messages=messages,
            temperature=body.temperature,
            max_tokens=body.max_tokens,
            top_p=body.top_p,
            stop=body.stop,
            stream=body.stream,
            request_id=request_id,
        )

        if body.stream:
            stream, decision = await execute_stream_with_failover(
                ranked, provider_request, redis, cb_config, scores=scores, tenant_id=tenant_label
            )
            return _stream_completion(
                request,
                body.model,
                stream,
                decision,
                _rates_for(provider_configs, decision.selected_provider),
                settlement,
                tenant_label,
                estimated_prompt_tokens,
                started,
            )

        try:
            response, decision = await asyncio.wait_for(
                execute_with_failover(
                    ranked, provider_request, redis, cb_config, scores=scores, tenant_id=tenant_label
                ),
                timeout=REQUEST_DEADLINE_S,
            )
        except asyncio.TimeoutError:
            raise ProviderTimeoutError("upstream", REQUEST_DEADLINE_S)

        completion = build_completion_response(
            request_id=request_id,
            model=body.model,
            content=response.content,
            finish_reason=response.finish_reason,
            prompt_tokens=response.prompt_tokens,
            completion_tokens=response.completion_tokens,
            total_tokens=response.total_tokens,
        ).model_dump()

        await settlement.settle(
            status="completed",
            provider=decision.selected_provider,
            prompt_tokens=response.prompt_tokens,
            completion_tokens=response.completion_tokens,
            total_tokens=response.total_tokens,
            cost_microcents=calculate_cost_microcents(
                decision.upstream_model,
                response.prompt_tokens,
                response.completion_tokens,
                _rates_for(provider_configs, decision.selected_provider),
            ),
            latency_ms=elapsed_ms(),
            response_body=completion,
            metadata={
                "finish_reason": response.finish_reason,
                "upstream_model": decision.upstream_model,
                "routing_reason": decision.reason,
                "fallback_used": decision.fallback_used,
            },
        )
        _count_tokens(tenant_label, response.prompt_tokens, response.completion_tokens)

        logger.info(
            "request_completed",
            status_code=200,
            latency_ms=elapsed_ms(),
            model=body.model,
            provider=decision.selected_provider,
            prompt_tokens=response.prompt_tokens,
            completion_tokens=response.completion_tokens,
        )
        return JSONResponse(
            content=completion,
            headers={"X-Request-ID": request_id, **rate_limit_headers(request), **_routing_headers(decision)},
        )

    except asyncio.CancelledError:
        await settlement.settle(
            status="partial",
            provider="unknown",
            latency_ms=elapsed_ms(),
            response_status_code=499,
            metadata={"error": "cancelled"},
        )
        raise
    except Exception as e:
        await settlement.settle(
            status="failed",
            provider="unknown",
            latency_ms=elapsed_ms(),
            response_status_code=getattr(e, "status_code", 500),
            metadata={"error": str(e)},
        )
        raise


def _stream_completion(
    request: Request,
    model: str,
    stream,
    decision,
    rates: dict,
    settlement: _Settlement,
    tenant_label: str,
    estimated_prompt_tokens: int,
    started: float,
) -> StreamingResponse:
    """Relay provider chunks as SSE and settle the ledger however it ends."""
    request_id = request.state.request_id
    tracker = StreamUsageTracker(prompt_tokens=estimated_prompt_tokens)
    # "partial" until proven otherwise: any exit we don't handle is a disconnect.
    outcome = {"status": "partial", "error": None}

    async def finish() -> None:
        if settlement.done:
            return
        status = outcome["status"]
        usage = tracker.finalize(status=status)
        completion = None
        if status == "completed":
            completion = build_completion_response(
                request_id=request_id,
                model=model,
                content="".join(tracker.content_buffer),
                finish_reason=tracker.finish_reason,
                prompt_tokens=usage["prompt_tokens"],
                completion_tokens=usage["completion_tokens"],
                total_tokens=usage["total_tokens"],
            ).model_dump()
        metadata = {
            "finish_reason": usage["finish_reason"],
            "upstream_model": decision.upstream_model,
            "routing_reason": decision.reason,
            "fallback_used": decision.fallback_used,
        }
        if outcome["error"]:
            metadata["error"] = outcome["error"]
        await settlement.settle(
            status=status,
            provider=decision.selected_provider,
            prompt_tokens=usage["prompt_tokens"],
            completion_tokens=usage["completion_tokens"],
            total_tokens=usage["total_tokens"],
            cost_microcents=calculate_cost_microcents(
                decision.upstream_model, usage["prompt_tokens"], usage["completion_tokens"], rates
            ),
            latency_ms=int((time.monotonic() - started) * 1000),
            response_status_code={"completed": 200, "partial": 499}.get(status, 502),
            response_body=completion,
            metadata=metadata,
        )
        _count_tokens(tenant_label, usage["prompt_tokens"], usage["completion_tokens"])

    async def events():
        last_heartbeat = time.monotonic()
        try:
            async for chunk in stream:
                tracker.update(chunk)
                chunk.model = model  # Report the name the client asked for
                if time.monotonic() - last_heartbeat > HEARTBEAT_INTERVAL_S:
                    last_heartbeat = time.monotonic()
                    await settlement.heartbeat()
                yield chunk.to_sse_event()
            outcome["status"] = "completed"
            # Settle before [DONE] so an immediate retry sees the stored result.
            await finish()
            yield "data: [DONE]\n\n"
        except ProviderError as e:
            outcome.update(status="failed", error=e.message)
            await finish()
            error = {"error": {"type": e.error_type, "message": e.message, "code": e.status_code}}
            yield f"data: {json.dumps(error)}\n\n"
            yield "data: [DONE]\n\n"
        except Exception as e:
            outcome.update(status="failed", error=str(e))
            logger.error("stream_unexpected_error", error=str(e), request_id=request_id)
            raise
        finally:
            await finish()

    body = events()

    async def on_close() -> None:
        await body.aclose()
        await finish()  # The generator may never have started
        await stream.aclose()

    return _SettlingStreamingResponse(
        body,
        on_close=on_close,
        media_type="text/event-stream",
        headers={**_sse_headers(request), **_routing_headers(decision)},
    )
