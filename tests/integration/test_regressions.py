"""
Regression tests, one per defect that the earlier suite did not catch.
"""

from __future__ import annotations

import asyncio
import uuid

import anyio
import pytest
from sqlalchemy import select

from infrgate.db.models.job import Job
from infrgate.db.models.provider_config import ProviderConfig
from infrgate.db.models.tenant import Tenant
from infrgate.db.models.usage_ledger import UsageLedger
from infrgate.exceptions import ProviderAuthError, ProviderError, ProviderTimeoutError
from infrgate.money import current_billing_period
from infrgate.schemas.streaming import StreamChunk
from infrgate.services.reliability import (
    CircuitBreakerConfig,
    CircuitState,
    acquire_circuit_permit,
    counts_against_provider,
    get_circuit_state,
    record_circuit_result,
)

BODY = {"model": "gemini-2.0-flash", "messages": [{"role": "user", "content": "hi"}]}


def _headers(api_key: str, key: str | None = None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {api_key}"}
    if key:
        headers["Idempotency-Key"] = key
    return headers


async def _rows(db_session, tenant_id) -> list[UsageLedger]:
    stmt = (
        select(UsageLedger)
        .where(UsageLedger.tenant_id == uuid.UUID(str(tenant_id)))
        .execution_options(populate_existing=True)
    )
    return list((await db_session.execute(stmt)).scalars().all())


async def _price_gemini(db_session, prompt: float, completion: float) -> None:
    config = (
        await db_session.execute(select(ProviderConfig).where(ProviderConfig.provider_name == "gemini"))
    ).scalar_one()
    config.cost_per_1k_tokens = {"gemini-2.0-flash": {"prompt": prompt, "completion": completion}}
    await db_session.commit()


# ── Idempotency ──────────────────────────────────────────────────────────


async def test_failure_is_not_cached(client, setup_tenant, mock_registry, db_session):
    tenant, api_key = setup_tenant
    adapter = mock_registry.get("gemini")
    ok = adapter.complete.return_value
    adapter.complete.side_effect = ProviderError("boom", provider="gemini", retryable=False)

    first = await client.post("/v1/chat/completions", json=BODY, headers=_headers(api_key, "k1"))
    assert first.status_code == 502

    adapter.complete.side_effect = None
    adapter.complete.return_value = ok
    second = await client.post("/v1/chat/completions", json=BODY, headers=_headers(api_key, "k1"))
    assert second.status_code == 200

    statuses = sorted(row.status for row in await _rows(db_session, tenant["id"]))
    assert statuses == ["completed", "failed"]  # Both attempts stay on record


async def test_key_reused_with_different_body_is_rejected(client, setup_tenant):
    _, api_key = setup_tenant
    await client.post("/v1/chat/completions", json=BODY, headers=_headers(api_key, "k2"))

    other = {**BODY, "messages": [{"role": "user", "content": "something else"}]}
    resp = await client.post("/v1/chat/completions", json=other, headers=_headers(api_key, "k2"))

    assert resp.status_code == 422
    assert resp.json()["error"]["type"] == "idempotency_key_reuse"


async def test_replay_of_a_stream_is_a_stream(client, setup_tenant, mock_registry):
    _, api_key = setup_tenant
    body = {**BODY, "stream": True}
    first = await client.post("/v1/chat/completions", json=body, headers=_headers(api_key, "k3"))
    second = await client.post("/v1/chat/completions", json=body, headers=_headers(api_key, "k3"))

    assert second.headers["idempotency-replayed"] == "true"
    assert second.headers["content-type"].startswith("text/event-stream")
    assert "Hello stream" in first.text and "Hello stream" in second.text
    assert second.text.endswith("data: [DONE]\n\n")


async def test_claim_is_committed_before_the_provider_is_called(
    client, setup_tenant, mock_registry, db_engine
):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    tenant, api_key = setup_tenant
    adapter = mock_registry.get("gemini")
    response = adapter.complete.return_value
    seen = []

    async def check_then_answer(request):
        async with async_sessionmaker(db_engine)() as other:
            await other.rollback()
            seen.extend(row.status for row in await _rows(other, tenant["id"]))
        return response

    adapter.complete.side_effect = check_then_answer
    await client.post("/v1/chat/completions", json=BODY, headers=_headers(api_key, "k4"))

    assert seen == ["pending"]


# ── Streaming disconnect ─────────────────────────────────────────────────


@pytest.mark.parametrize("spec_version", ["2.3", "2.4"])
async def test_client_disconnect_mid_stream_is_recorded(
    app, setup_tenant, mock_registry, db_session, spec_version
):
    """Drive the ASGI app directly and hang up after the first chunk."""
    tenant, api_key = setup_tenant

    async def endless(request):
        yield StreamChunk(id=request.request_id, model=request.model, delta_content="partial answer")
        await asyncio.sleep(30)

    mock_registry.get("gemini").stream = endless

    import json

    body = json.dumps({**BODY, "stream": True}).encode()
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": spec_version},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/v1/chat/completions",
        "raw_path": b"/v1/chat/completions",
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"authorization", f"Bearer {api_key}".encode()),
            (b"content-type", b"application/json"),
            (b"idempotency-key", b"k5"),
        ],
        "client": ("test", 1),
        "server": ("test", 80),
    }
    got_chunk = asyncio.Event()
    sent_request = False

    async def receive():
        nonlocal sent_request
        if not sent_request:
            sent_request = True
            return {"type": "http.request", "body": body, "more_body": False}
        await got_chunk.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if got_chunk.is_set() and spec_version == "2.4":
            raise OSError("client went away")
        if message["type"] == "http.response.body" and b"partial answer" in message.get("body", b""):
            got_chunk.set()
            if spec_version == "2.4":
                raise OSError("client went away")

    with anyio.fail_after(10):
        try:
            await app(scope, receive, send)
        except Exception:
            pass  # How the hang-up surfaces depends on the server

    await asyncio.sleep(0.2)
    (row,) = await _rows(db_session, tenant["id"])
    assert row.status == "partial"
    assert row.completion_tokens > 0
    assert row.idempotency_key is None


# ── Money ────────────────────────────────────────────────────────────────


async def test_small_requests_accumulate_spend(client, setup_tenant, db_session):
    tenant, api_key = setup_tenant
    await _price_gemini(db_session, 0.015, 0.06)

    for _ in range(3):
        await client.post("/v1/chat/completions", json=BODY, headers=_headers(api_key))

    resp = await client.get(
        f"/admin/tenants/{tenant['id']}", headers={"Authorization": "Bearer test-admin-key"}
    )
    # 10 prompt + 8 completion tokens = 630 micro-cents per request
    assert resp.json()["current_spend_cents"] == pytest.approx(3 * 0.00063)


async def test_new_month_starts_from_zero(client, setup_tenant, db_session):
    tenant, api_key = setup_tenant
    row = await db_session.get(Tenant, uuid.UUID(tenant["id"]))
    row.spend_cap_cents = 100
    row.current_spend_microcents = 500_000_000
    row.spend_period = "2000-01"
    await db_session.commit()

    resp = await client.post("/v1/chat/completions", json=BODY, headers=_headers(api_key))
    assert resp.status_code == 200

    row.spend_period = current_billing_period()
    await db_session.commit()
    resp = await client.post("/v1/chat/completions", json=BODY, headers=_headers(api_key))
    assert resp.status_code == 403


async def test_crossing_a_threshold_enqueues_one_alert_each(client, setup_tenant, db_session):
    tenant, api_key = setup_tenant
    await _price_gemini(db_session, 1.0, 1.0)  # 18 tokens = 0.018 cents
    row = await db_session.get(Tenant, uuid.UUID(tenant["id"]))
    row.spend_cap_cents = 1
    row.current_spend_cents = 0.49
    await db_session.commit()

    for _ in range(2):
        resp = await client.post("/v1/chat/completions", json=BODY, headers=_headers(api_key))
        assert resp.status_code == 200

    jobs = (await db_session.execute(select(Job).where(Job.job_type == "spend_alert"))).scalars().all()
    assert [job.payload["threshold"] for job in jobs] == ["50"]


# ── Limits ───────────────────────────────────────────────────────────────


async def test_tokens_per_minute_is_enforced(client, setup_tenant):
    tenant, api_key = setup_tenant
    await client.patch(
        f"/admin/tenants/{tenant['id']}",
        json={"config": {"tpm_limit": 50}},
        headers={"Authorization": "Bearer test-admin-key"},
    )
    big = {**BODY, "messages": [{"role": "user", "content": "x" * 120}]}  # ~31 tokens

    first = await client.post("/v1/chat/completions", json=big, headers=_headers(api_key))
    second = await client.post("/v1/chat/completions", json=big, headers=_headers(api_key))

    assert first.status_code == 200
    assert second.status_code == 429
    assert int(second.headers["retry-after"]) >= 1


async def test_webhook_url_can_be_configured(client, setup_tenant):
    tenant, _ = setup_tenant
    resp = await client.patch(
        f"/admin/tenants/{tenant['id']}",
        json={"config": {"webhook_url": "https://example.com/hook"}},
        headers={"Authorization": "Bearer test-admin-key"},
    )
    assert resp.json()["config"]["webhook_url"] == "https://example.com/hook"


# ── Routing and breaker ──────────────────────────────────────────────────


async def test_alias_sends_each_provider_its_own_model_name(client, auth_headers, mock_registry):
    gemini = mock_registry.get("gemini")
    openai = mock_registry.get("openai")
    gemini.complete.side_effect = ProviderTimeoutError("gemini", 1.0)

    resp = await client.post(
        "/v1/chat/completions", json={**BODY, "model": "auto-model"}, headers=auth_headers
    )

    assert resp.status_code == 200
    assert resp.json()["model"] == "auto-model"
    assert gemini.complete.call_args.args[0].model == "gemini-2.0-flash"
    assert openai.complete.call_args.args[0].model == "gpt-4o"


async def test_bad_provider_credentials_fail_over(client, auth_headers, mock_registry):
    mock_registry.get("gemini").complete.side_effect = ProviderAuthError("gemini")

    resp = await client.post(
        "/v1/chat/completions", json={**BODY, "model": "auto-model"}, headers=auth_headers
    )

    assert resp.status_code == 200
    assert mock_registry.get("openai").complete.await_count == 1


async def test_bad_requests_do_not_count_against_a_provider():
    assert not counts_against_provider(ProviderError("400", provider="p", retryable=False))
    assert counts_against_provider(ProviderTimeoutError("p", 1.0))


async def test_failures_outside_the_window_are_forgotten(mock_redis):
    config = CircuitBreakerConfig(failure_threshold=3, failure_window_s=1)
    for _ in range(2):
        await record_circuit_result(mock_redis, "p", False, config)
    await asyncio.sleep(1.1)
    await record_circuit_result(mock_redis, "p", False, config)

    assert await get_circuit_state(mock_redis, "p", config) == CircuitState.CLOSED


async def test_half_open_limits_probes(mock_redis):
    config = CircuitBreakerConfig(failure_threshold=1, recovery_timeout_s=1, half_open_max_requests=2)
    await record_circuit_result(mock_redis, "p", False, config)
    assert not await acquire_circuit_permit(mock_redis, "p", config)
    await asyncio.sleep(1.1)

    permits = [await acquire_circuit_permit(mock_redis, "p", config) for _ in range(4)]

    assert permits == [True, True, False, False]


@pytest.mark.parametrize("adapter_module, adapter_class", [
    ("gemini", "GeminiAdapter"), ("openai", "OpenAIAdapter"), ("huggingface", "HuggingFaceAdapter"),
])
def test_out_of_credit_is_a_provider_fault(adapter_module, adapter_class):
    """HTTP 402 means the provider account is unpaid: fail over, don't blame the client."""
    import importlib
    import types

    adapter = getattr(importlib.import_module(f"infrgate.providers.{adapter_module}"), adapter_class)(
        api_key="k", http_client=None
    )
    response = types.SimpleNamespace(status_code=402, text="pay up", json=lambda: {"error": "pay up"})

    with pytest.raises(ProviderAuthError) as raised:
        adapter._handle_error(response, "req")

    assert counts_against_provider(raised.value)


async def test_response_names_the_provider_that_answered(client, setup_tenant):
    _, api_key = setup_tenant

    plain = await client.post("/v1/chat/completions", json=BODY, headers=_headers(api_key))
    streamed = await client.post("/v1/chat/completions", json={**BODY, "stream": True}, headers=_headers(api_key))

    for response in (plain, streamed):
        assert response.headers["x-infrgate-provider"] == "gemini"
        assert response.headers["x-infrgate-model"] == "gemini-2.0-flash"

