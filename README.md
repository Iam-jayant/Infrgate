<div align="center">
  <h1>InfrGate</h1>
  <p><strong>A multi-tenant gateway for Large Language Model APIs.</strong></p>

  [![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
  [![FastAPI](https://img.shields.io/badge/FastAPI-005571?style=flat&logo=fastapi)](https://fastapi.tiangolo.com)
  [![Next.js](https://img.shields.io/badge/Next.js-000000?style=flat&logo=next.js&logoColor=white)](https://nextjs.org/)

  [Website](http://infrgate.vercel.app/) • [Architecture](#architecture) • [Getting started](#getting-started) • [API](#api)
</div>

---

## What it does

Applications that call several LLM providers keep rebuilding the same infrastructure. InfrGate puts it behind one OpenAI-compatible endpoint:

- **Tenants and API keys.** Hashed keys, per-plan model allowlists, per-tenant overrides.
- **Limits.** Sliding-window requests and tokens per minute; monthly spend caps with webhook alerts.
- **Idempotency.** A retried request with the same `Idempotency-Key` does not call the provider twice.
- **Routing and failover.** Health-aware ranking, retries with backoff, a shared circuit breaker, and failover across providers.
- **Streaming.** Server-Sent Events, with usage recorded even if the client disconnects.
- **Accounting and observability.** A PostgreSQL usage ledger, Prometheus metrics, structured logs.

## Architecture

```mermaid
graph TD
    Client["Client (OpenAI SDK or HTTP)"] --> Auth["Auth: key prefix + SHA-256"]
    Auth --> Limits["RPM limit, model allowlist"]
    Limits --> Claim["Claim Idempotency-Key (Postgres)"]
    Claim --> Policy["Spend cap, TPM limit"]
    Policy --> Route["Resolve, filter and score providers (Redis)"]
    Route --> Call["Provider call: timeout, retry, failover"]
    Call --> Settle["Settle ledger and spend in one transaction"]
    Settle --> Jobs["Spend alerts: SKIP LOCKED worker"]
```

PostgreSQL is the system of record. Redis holds only rebuildable state (rate-limit windows, breaker state, health scores), and the gateway keeps serving if Redis is down.

### Routing

A model name resolves to every enabled provider that lists it. `infrgate/fast` is a shared alias served by Gemini (`gemini-2.5-flash`), OpenAI (`gpt-4o-mini`) and Hugging Face (`Qwen/Qwen2.5-72B-Instruct`), so it can fail over between them. A concrete model name such as `gpt-4o` has a single provider.

Only providers whose API key is configured take part.

### Idempotency

| Situation | Response |
|---|---|
| First request | Runs, and the result is stored |
| Same key and body, finished | Stored response, with `Idempotency-Replayed: true` |
| Same key and body, still running | `409` with `Retry-After` |
| Same key, different body | `422` |
| Previous attempt failed or was interrupted | Runs again |
| Owner crashed | Claim can be taken over after 180 s |

This prevents duplicate calls through the gateway. It cannot make the upstream provider exactly-once: if the gateway dies after the provider answers but before the result is stored, a retry calls the provider again.

## Getting started

### With Docker

```bash
cp .env.example .env      # set ADMIN_API_KEY and at least one provider key
docker compose up -d --build
```

The gateway runs migrations on start and serves a demo page at <http://localhost:8000/> and API docs at <http://localhost:8000/docs>.

### Without Docker

Needs Python 3.11+, PostgreSQL and Redis.

```bash
python -m venv .venv
.venv/bin/pip install -e ".[dev]"     # Windows: .venv\Scripts\pip
cp .env.example .env
alembic upgrade head
infrgate                              # gateway
python -m infrgate.worker             # worker, in a second terminal
```

### Create a tenant and key

```bash
curl -X POST http://localhost:8000/admin/tenants \
  -H "Authorization: Bearer $ADMIN_API_KEY" -H "Content-Type: application/json" \
  -d '{"name": "demo", "plan": "standard", "spend_cap_cents": 500}'

curl -X POST http://localhost:8000/admin/tenants/<tenant-id>/api-keys \
  -H "Authorization: Bearer $ADMIN_API_KEY" -H "Content-Type: application/json" \
  -d '{"name": "local"}'
```

The full key is shown once, in that response.

### Landing page

```bash
cd Frontend
pnpm install
pnpm run dev
```

## API

`POST /v1/chat/completions`

```bash
curl -X POST http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer $INFRGATE_API_KEY" \
  -H "Idempotency-Key: $(uuidgen)" \
  -H "Content-Type: application/json" \
  -d '{"model": "infrgate/fast", "messages": [{"role": "user", "content": "Hello"}], "stream": true}'
```

Text chat only: `model`, `messages`, `temperature`, `top_p`, `max_tokens`, `stop`, `stream`. Tool calling, images and embeddings are not supported.

| Admin and operations | |
|---|---|
| `/admin/tenants`, `/admin/tenants/{id}/api-keys` | Tenant and key management |
| `/admin/usage`, `/admin/usage/summary` | Usage ledger and aggregates |
| `/admin/providers`, `/admin/providers/health` | Provider config and breaker state |
| `/admin/routing/decisions` | Recent routing decisions |
| `/health/live`, `/health/ready`, `/metrics` | Probes and Prometheus metrics (unauthenticated: restrict at the network) |

## SDKs

- [`sdk/`](sdk/) — Python client for the gateway and its admin API.
- [`packages/sdk/`](packages/sdk/) — `inference-by-infrgate`, standalone TypeScript versions of the control-plane primitives (in-memory; does not require the gateway).

## Testing

```bash
pytest                                   # gateway: in-memory SQLite and fake Redis
cd sdk && pytest                         # Python SDK
cd packages/sdk && npm test              # TypeScript SDK
```

## Known limitations

- Spend caps are checked before a call and charged after it, so concurrent requests can overshoot a cap.
- TPM counts estimated prompt tokens, not completion tokens.
- Token counts for interrupted streams are estimates.
- Provider prices are seeded values in `provider_configs`; check them against current price lists. Hugging Face is priced at zero, so spend caps do not limit it.

## Design documents

Specifications are in [`supporting_docs/`](supporting_docs/), including a table of where the implementation differs.

---
<div align="center">
  <sub>MIT licensed.</sub>
</div>
