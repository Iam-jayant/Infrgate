# InfrGate: walkthrough and interview guide

Everything here matches the code. Where something is weak or missing, it says so, because interviewers probe exactly there.

---

## 1. The pitch

**30 seconds**

> InfrGate is a multi-tenant gateway in front of LLM providers. Apps call one OpenAI-style endpoint, and the gateway handles API keys, rate limits, spend caps, idempotent retries, circuit breaking, failover and usage accounting. It is FastAPI with PostgreSQL as the system of record, Redis for fast shared state, and a Postgres-backed job queue for spend alerts.

**2 minutes: add the three hard problems**

1. **Not paying twice.** A retry must not call the provider again, even if it arrives while the first call is still running.
2. **Recording what you paid for.** A client can hang up in the middle of a stream, and the tokens were still generated.
3. **Surviving a bad provider.** Fail fast, move traffic elsewhere, and probe carefully for recovery.

---

## 2. Architecture

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant G as Gateway
    participant R as Redis
    participant P as PostgreSQL
    participant L as LLM provider
    participant W as Worker

    C->>G: POST /v1/chat/completions
    G->>P: Look up key by prefix, verify hash, load tenant
    G->>R: Requests-per-minute check
    G->>G: Model allowed for this tenant?
    G->>P: Claim Idempotency-Key (insert 'pending', COMMIT)
    G->>G: Spend cap check
    G->>R: Tokens-per-minute check
    G->>R: Filter open breakers, score providers
    G->>L: Call, with timeout, retry and failover
    L-->>G: Response or SSE chunks
    G->>P: Settle row + add spend + enqueue alerts (one transaction)
    G-->>C: JSON, or SSE ending in [DONE]
    W->>P: Take a job (FOR UPDATE SKIP LOCKED)
    W->>W: Deliver webhook
```

**Why two stores?** PostgreSQL holds anything that costs money to lose. Redis holds state that can be rebuilt in a minute. If Redis is down, rate limiting and breaking *fail open*: requests are still served, unprotected. Say that this is a choice favouring availability, and that a stricter business might fail closed.

**Order matters.** Cheap rejections come first. The claim comes before anything that costs money.

---

## 3. Code map

| Area | File | What to know |
|---|---|---|
| Startup | [main.py](src/infrgate/main.py) | One pooled HTTP client, Redis pool and DB engine per process. A provider is registered only if its key is set |
| Request handler | [chat_completions.py](src/infrgate/api/v1/chat_completions.py) | The orchestration. Read this one twice |
| Auth | [auth/dependencies.py](src/infrgate/auth/dependencies.py) | Prefix lookup, SHA-256, constant-time compare |
| Policy | [auth/policy.py](src/infrgate/auth/policy.py) | Allowlist and limits: tenant override, then plan default |
| Idempotency | [idempotency.py](src/infrgate/services/idempotency.py) | Claim, replay, lease takeover, settlement, spend |
| Rate limits | [rate_limiter.py](src/infrgate/services/rate_limiter.py) | Sliding-window log in Redis sorted sets |
| Reliability | [reliability.py](src/infrgate/services/reliability.py) | Timeout, retry, breaker, failover |
| Routing | [routing.py](src/infrgate/services/routing.py), [scoring.py](src/infrgate/services/scoring.py) | Aliases, then EWMA health ranking |
| Providers | [providers/](src/infrgate/providers/) | Adapter per provider behind one interface |
| Money | [money.py](src/infrgate/money.py) | Integer micro-cents, monthly period |
| Worker | [worker/](src/infrgate/worker/) | Job loop, spend alerts, webhooks |
| Schema | [alembic/versions/](alembic/versions/) | Migrations |

---

## 4. Deep dives

### 4.1 Idempotency (your strongest topic)

**Idea:** claim *before* calling the provider. Deduplicating after the call protects your bookkeeping but not your bill.

- `UNIQUE (tenant_id, idempotency_key)` plus `INSERT ... ON CONFLICT DO NOTHING` makes the database pick one winner. No application lock, and it works across instances.
- The claim is **committed immediately**. Otherwise nobody else can see it, duplicates block on the unique index, and a transaction stays open for the whole provider call.
- A **hash of the request body** catches one key being reused for a different question (`422`).
- Only **successful** responses are replayed. A failure releases the key but keeps the row for audit, so retrying a 503 actually retries.
- A **lease** (180 s) handles a crashed owner. A long stream sends a heartbeat every 30 s. A non-streaming request is cut off at 150 s, safely inside the lease.
- **Fencing:** taking over a claim changes the row's id, so a slow previous owner's update matches nothing and cannot double-charge.

**"Is it exactly-once?"** No, and don't claim it. If the process dies after the provider answers but before the commit, a retry calls the provider again. Exactly-once would need the provider to accept an idempotency key.

### 4.2 Streaming and cancellation

When a client disconnects, Starlette cancels the task. Three traps:

1. `CancelledError` is not an `Exception`, so ordinary handlers miss it.
2. Inside a cancelled scope, **every later `await` is cancelled too**, including the one in your `finally` block that records usage.
3. The generator may be left suspended, or never started, so its `finally` might not run at all.

**Solution:** the final write is shielded from cancellation, uses its own DB session, runs at most once, and is also triggered by the response object itself when it closes. The status starts as `partial` and becomes `completed` only if the stream really finishes. Partial usage is billed using estimated tokens.

Failover works only **until the first chunk**. After that you have already sent bytes and cannot switch models mid-sentence.

### 4.3 Circuit breaker

| State | Behaviour | Leaves when |
|---|---|---|
| Closed | Calls pass | 5 failures within 60 s |
| Open | Provider skipped | 30 s elapse |
| Half-open | At most 3 probes at once | 2 successes close it; 1 failure reopens it |

- State lives in Redis, so all gateway instances agree.
- The window is a sorted set of failure timestamps; old ones are trimmed.
- **Only provider faults count** (timeouts, 429, 5xx, bad credentials). A client's malformed request must not take a provider away from everyone.
- Retries (3 attempts, exponential backoff with full jitter) happen *inside* one breaker attempt.

**Trade-off to name:** a count threshold is simple but ignores traffic volume. At high volume an error-*rate* threshold is better.

**Known race:** the read-then-write transitions are not atomic. Concurrent instances can record a transition twice. A Lua script would fix it.

### 4.4 Routing

1. Find enabled providers that serve the model. `infrgate/fast` is an alias that three providers serve under their own model names.
2. Drop providers whose breaker is open.
3. Rank by score: availability 35%, error rate 30%, latency 20%, cost 15%. Latency and errors are exponentially weighted moving averages (alpha 0.3) that expire after 5 minutes.

**Honest weaknesses**

- The cost term barely matters: prices are tiny next to its normalisation constant.
- A provider with no data gets a default latency, so a fast, warm provider can keep all the traffic until stats expire. There is no deliberate exploration.
- A concrete model name has one provider, so only aliases fail over across providers.

### 4.5 Rate limiting

Sliding-window **log**: a sorted set per tenant, scored by timestamp. Trim, add, count, inside one `MULTI`; remove the entry if over the limit. This is not a token bucket.

| Algorithm | Memory | Accuracy |
|---|---|---|
| Fixed window | Tiny | Allows 2x bursts at the boundary |
| Sliding log (used) | One entry per request | Exact |
| Token bucket | Tiny | Allows controlled bursts |

TPM is the same structure, weighted by **estimated** prompt tokens (about 4 characters per token).

### 4.6 Money

- A request often costs less than a cent, so costs are **integer micro-cents**. Whole cents rounded most requests to zero; floats drift.
- The ledger update and the tenant's spend increment are **one transaction**.
- The increment happens in SQL (`spend = spend + x`), so concurrent requests don't lose updates.
- The monthly reset is **lazy**: a `spend_period` column, and a new month starts from zero. No cron job to miss.
- Caps are **soft**: checked before, charged after. Fix by reserving an estimated cost up front, then reconciling.

### 4.7 Jobs and webhooks

- Spend alerts at 50, 75, 90 and 100% are enqueued **in the same transaction** as the spend (a transactional outbox).
- A partial unique index allows one alert per tenant, threshold and month.
- Workers take jobs with `FOR UPDATE SKIP LOCKED`, so several can run without grabbing the same row.
- Delivery is **at-least-once**: receivers should deduplicate on the delivery ID.
- Retries back off in minutes, then dead-letter. Jobs stuck in processing for 15 minutes are recovered.
- **SSRF protection:** the URL's resolved IP must be public, the connection is pinned to that IP (against DNS rebinding), and redirects are off.

**Why not Kafka or RabbitMQ?** One less system, and the enqueue is atomic with the data. Move to a broker when job volume strains the database.

**Gaps:** webhooks are not signed, and a `429` from a receiver is treated as permanent.

### 4.8 Authentication

Keys are `sk-infr_<id>.<secret>`. The part before the dot is stored in clear for an indexed lookup; only a SHA-256 hash of the whole key is stored.

**"Why not bcrypt?"** Slow hashes protect low-entropy passwords. These keys are long random strings, and a slow hash would add latency to every request.

---

## 5. War stories

A review of the first version found real bugs. They make good interview material **if you can explain them in your own words**. The fixes were AI-assisted, so be straightforward about that if asked, and read each diff before telling the story.

**The breaker that never opened.** Redis was configured to return strings, but the code looked up byte keys, so every read fell back to the default: "closed". Tests passed because the mock Redis always returned empty. *Lesson: a test double has to behave like the production configuration.*

**Free requests.** Cost was truncated to whole cents per request, so small calls never counted toward a cap. *Lesson: choose the unit of money before writing the schema.*

**The cleanup that was cancelled.** The `finally` block ran a query before saving usage. On disconnect that query was cancelled and nothing was saved. *Lesson: cancellation applies to your cleanup code too.*

**The uncommitted claim.** The pending row was flushed but not committed, so no other request could see it. *Lesson: a lock only you can see is not a lock. SQLite tests will not reveal this.*

**Cached failures.** A temporary 503 was stored and replayed forever for that key. *Lesson: decide which outcomes are final.*

**SQL that only fails in production.** Alerts used `ON CONFLICT ON CONSTRAINT` against an index, which PostgreSQL rejects. *Lesson: run the real database at least once.*

---

## 6. Questions you are likely to get

**Two identical requests arrive at the same millisecond?** Both try to insert; the unique constraint lets one through. The other reads a pending row and gets `409`.

**Redis goes down?** Requests are served. Limits and breaking are off, and routing uses default scores. Idempotency and accounting are unaffected.

**PostgreSQL goes down?** New requests fail: nothing can be authenticated or recorded. If it fails *after* a provider call, the client still gets the answer, the error is logged, and the row stays pending.

**The gateway crashes mid-request?** The row stays pending. A retry with the same key takes it over after 180 s. A request sent without a key stays pending; there is no sweeper yet.

**Scaling?** The gateway is stateless, so add instances. Then, in order: connection pooling (PgBouncer), caching key and provider lookups (queried on every request today), partitioning the ledger by month, moving replay bodies out of the ledger.

**What is the latency overhead?** **Not measured.** There is a [locust file](tests/load/locustfile.py), but no benchmark numbers. Don't invent one. Run it and quote what you get, with the setup.

**What would you do next?** Reserve spend before the call; atomic breaker transitions in Lua; error-rate thresholds; signed webhooks; a sweeper for orphaned rows; cache auth lookups; tool calling.

**What did you learn?** Pick one war story and tell it as: symptom, cause, fix, how you would catch it earlier.

---

## 7. Live demo (PowerShell)

Rehearse this with your own keys first. The automated checks used a fake provider, so real providers have not been exercised since the rewrite.

**Before:** `.env` needs `ADMIN_API_KEY` and at least one provider key (two, to talk about failover).

```powershell
docker compose up -d --build
```

```powershell
$admin = @{ Authorization = "Bearer $((Select-String '^ADMIN_API_KEY=(.*)$' .env).Matches.Groups[1].Value)" }
$tenant = Invoke-RestMethod http://localhost:8000/admin/tenants -Method Post -Headers $admin -ContentType application/json -Body '{"name":"demo","plan":"standard","spend_cap_cents":500}'
$key = (Invoke-RestMethod "http://localhost:8000/admin/tenants/$($tenant.id)/api-keys" -Method Post -Headers $admin -ContentType application/json -Body '{"name":"demo"}').key
```

**1. A request**

```powershell
$headers = @{ Authorization = "Bearer $key"; "Idempotency-Key" = "demo-1" }
$body = '{"model":"infrgate/fast","messages":[{"role":"user","content":"Explain idempotency in one sentence."}]}'
Invoke-WebRequest http://localhost:8000/v1/chat/completions -Method Post -Headers $headers -ContentType application/json -Body $body -UseBasicParsing | Select-Object StatusCode, Content
```

**2. The replay:** run the same command with `Select-Object -ExpandProperty Headers` and point at `Idempotency-Replayed: true`.

**3. Key misuse:** change the question, keep the key, and show the `422`.

**4. The ledger and the routing decision**

```powershell
Invoke-RestMethod "http://localhost:8000/admin/usage?tenant_id=$($tenant.id)" -Headers $admin | ConvertTo-Json -Depth 5
Invoke-RestMethod http://localhost:8000/admin/routing/decisions -Headers $admin | ConvertTo-Json -Depth 6
```

**5. Streaming in the browser:** open <http://localhost:8000/> and paste `$key`. The side panel illustrates the lifecycle; it is not a server-side trace, so don't present it as one.

**6. Failover and breaker:** hard to stage against real providers. Run the tests instead (install the dev dependencies first with `.venv\Scripts\python -m pip install -e ".[dev]"`):

```powershell
pytest tests/unit/test_circuit_breaker.py tests/integration/test_regressions.py -v
```

---

## 8. Facts to have ready

| | |
|---|---|
| Stack | Python, FastAPI, SQLAlchemy (async), PostgreSQL 16, Redis 7, Docker Compose; Next.js landing page |
| Gateway tests | 99, on in-memory SQLite and fake Redis |
| SDKs | Python (39 tests), TypeScript (34 tests) |
| Timeouts | Up to 60 s to first response per attempt, 30 s between stream chunks, 150 s per non-streaming request |
| Retries | 3 attempts, 0.5 s base, 8 s cap, full jitter |
| Not supported | Tool calling, images, embeddings |

The TypeScript package is a separate, in-memory version of the primitives. It is not a thin client for this gateway, and its internals may differ from what is described here.

**Words to avoid** unless you can back them up: "exactly-once", "high-throughput", "enterprise-grade", "token bucket" (for the gateway).
