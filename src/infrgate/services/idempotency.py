"""
Idempotency service: claim-first deduplication and ledger settlement.

Deduplication has to happen BEFORE the upstream call. Calling the provider
first and deduplicating the ledger afterwards protects the bookkeeping but
not the wallet: both duplicates have already been billed upstream.

Flow:
  1. claim_or_replay_request() inserts a 'pending' row and COMMITS it, so
     other requests (and other gateway instances) can see the claim and no
     transaction stays open while the provider is working.
  2. If the (tenant, key) pair already exists:
       - different request body  -> 422, the key is being reused wrongly
       - 'completed'             -> replay the stored response
       - 'pending', lease alive  -> 409, try again shortly
       - 'pending', lease expired -> the owner died; take the claim over
  3. finalize_request() settles the row. Only successful responses stay
     bound to the key. A failed or interrupted attempt keeps its ledger row
     for audit but releases the key, so a retry really retries.

Fencing: the row's primary key is the owner's token. Taking over an expired
claim gives the row a new id, so a late finalize from the previous owner
matches nothing and cannot double-record spend.

Spec reference: 10-usage-accounting.md §4
"""

from __future__ import annotations

import datetime
import hashlib
import json
import uuid
from dataclasses import dataclass
from typing import Any

import structlog
from sqlalchemy import case, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from infrgate.db.models.tenant import Tenant
from infrgate.db.models.usage_ledger import UsageLedger
from infrgate.exceptions import IdempotencyInProgress, IdempotencyKeyReuse
from infrgate.money import MICROCENTS_PER_CENT, current_billing_period

logger = structlog.get_logger()

# Must exceed the longest a live request can go without a heartbeat.
LEASE_WINDOW_SECONDS = 180

SPEND_ALERT_THRESHOLDS = (50, 75, 90, 100)


@dataclass
class Claim:
    """Either a ledger row we now own, or a stored response to replay."""

    row_id: uuid.UUID | None = None
    replay: dict[str, Any] | None = None


def request_fingerprint(payload: dict[str, Any]) -> str:
    """Stable hash of what was asked, independent of dict key order."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _insert_for(db: AsyncSession):
    if db.bind.dialect.name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    else:
        from sqlalchemy.dialects.postgresql import insert
    return insert


def _utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


async def claim_or_replay_request(
    db: AsyncSession,
    idempotency_key: str | None,
    tenant_id: uuid.UUID,
    request_id: str,
    model: str,
    request_hash: str | None = None,
) -> Claim:
    """
    Claim a ledger slot for this request, or return the stored response.

    Without an Idempotency-Key there is nothing to deduplicate, but a pending
    row is still written so that every request leaves a record.

    Raises:
        IdempotencyInProgress: another request holds the key.
        IdempotencyKeyReuse: the key was used for a different request body.
    """
    insert = _insert_for(db)
    req_uuid = uuid.UUID(request_id) if isinstance(request_id, str) else request_id

    # A second pass is only needed if the row changes under us.
    for _ in range(3):
        row_id = uuid.uuid4()
        stmt = insert(UsageLedger).values(
            id=row_id,
            request_id=req_uuid,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            tenant_id=tenant_id,
            model=model,
            provider="pending",
            status="pending",
            claimed_at=_utcnow(),
        )
        if idempotency_key is not None:
            stmt = stmt.on_conflict_do_nothing(index_elements=["tenant_id", "idempotency_key"])

        result = await db.execute(stmt)
        await db.commit()
        if result.rowcount > 0:
            return Claim(row_id=row_id)

        existing = (
            await db.execute(
                select(UsageLedger)
                .where(
                    UsageLedger.tenant_id == tenant_id,
                    UsageLedger.idempotency_key == idempotency_key,
                )
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if existing is None:
            continue  # Released between our insert and select

        if existing.request_hash and request_hash and existing.request_hash != request_hash:
            await db.commit()
            raise IdempotencyKeyReuse(idempotency_key)

        if existing.status == "completed":
            body = existing.response_body or {}
            await db.commit()
            logger.info("idempotency_replayed", idempotency_key=idempotency_key, tenant_id=str(tenant_id))
            return Claim(replay=body)

        if existing.status in ("failed", "partial"):
            # Rows written before keys were released on failure.
            await db.execute(
                update(UsageLedger)
                .where(UsageLedger.id == existing.id)
                .values(idempotency_key=None)
                .execution_options(synchronize_session=False)
            )
            await db.commit()
            continue

        claimed_at = existing.claimed_at
        if claimed_at.tzinfo is None:  # SQLite drops the timezone
            claimed_at = claimed_at.replace(tzinfo=datetime.timezone.utc)
        age = (_utcnow() - claimed_at).total_seconds()

        if age > LEASE_WINDOW_SECONDS:
            new_id = uuid.uuid4()
            taken = await db.execute(
                update(UsageLedger)
                .where(UsageLedger.id == existing.id, UsageLedger.status == "pending")
                .values(id=new_id, request_id=req_uuid, claimed_at=_utcnow(), model=model, request_hash=request_hash)
                .execution_options(synchronize_session=False)
            )
            await db.commit()
            if taken.rowcount > 0:
                logger.info("idempotency_reclaimed_expired_lease", idempotency_key=idempotency_key)
                return Claim(row_id=new_id)

        await db.commit()
        raise IdempotencyInProgress(idempotency_key)

    raise IdempotencyInProgress(idempotency_key)


async def heartbeat(db: AsyncSession, row_id: uuid.UUID) -> None:
    """Keep the lease alive during a long stream."""
    await db.execute(
        update(UsageLedger)
        .where(UsageLedger.id == row_id, UsageLedger.status == "pending")
        .values(claimed_at=_utcnow())
        .execution_options(synchronize_session=False)
    )
    await db.commit()


async def finalize_request(
    db: AsyncSession,
    row_id: uuid.UUID,
    tenant_id: uuid.UUID,
    provider: str,
    status: str,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    total_tokens: int = 0,
    cost_microcents: int = 0,
    latency_ms: int = 0,
    response_status_code: int = 200,
    response_body: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
) -> bool:
    """
    Settle a pending row and add its cost to the tenant's monthly spend,
    in one transaction. Returns False if we no longer own the row.
    """
    metadata = dict(metadata or {})
    values: dict[str, Any] = {
        "provider": provider,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "cost_microcents": cost_microcents,
        "latency_ms": latency_ms,
        "response_status_code": response_status_code,
        "response_body": response_body,
        "status": status,
    }
    if status != "completed":
        # Release the key so a retry is a real retry; keep it for audit.
        key = (
            await db.execute(select(UsageLedger.idempotency_key).where(UsageLedger.id == row_id))
        ).scalar_one_or_none()
        if key is not None:
            metadata["idempotency_key"] = key
        values["idempotency_key"] = None
    values["metadata_"] = metadata

    result = await db.execute(
        update(UsageLedger)
        .where(UsageLedger.id == row_id, UsageLedger.status == "pending")
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount == 0:
        from infrgate.metrics import IDEMPOTENCY_CAS_CONFLICTS

        IDEMPOTENCY_CAS_CONFLICTS.inc()
        logger.warning("idempotency_finalize_cas_conflict", row_id=str(row_id), tenant_id=str(tenant_id))
        await db.rollback()
        return False

    if cost_microcents > 0:
        await _add_spend(db, tenant_id, cost_microcents)

    await db.commit()
    logger.info(
        "usage_finalized",
        tenant_id=str(tenant_id),
        provider=provider,
        total_tokens=total_tokens,
        cost_microcents=cost_microcents,
        status=status,
    )
    return True


async def _add_spend(db: AsyncSession, tenant_id: uuid.UUID, cost_microcents: int) -> None:
    """Atomic increment that restarts from zero when the month changes."""
    period = current_billing_period()
    row = (
        await db.execute(
            update(Tenant)
            .where(Tenant.id == tenant_id)
            .values(
                current_spend_microcents=case(
                    (Tenant.spend_period == period, Tenant.current_spend_microcents + cost_microcents),
                    else_=cost_microcents,
                ),
                spend_period=period,
                updated_at=func.now(),
            )
            .returning(Tenant.spend_cap_cents, Tenant.current_spend_microcents)
            .execution_options(synchronize_session=False)
        )
    ).first()
    if not row or not row[0]:
        return

    cap = row[0] * MICROCENTS_PER_CENT
    new_spend = row[1]
    old_spend = new_spend - cost_microcents
    crossed = [t for t in SPEND_ALERT_THRESHOLDS if old_spend * 100 < t * cap <= new_spend * 100]
    if not crossed:
        return

    from infrgate.services.job_service import enqueue_spend_alert

    for threshold in crossed:
        # Same transaction as the spend update: the alert exists iff the spend does.
        await enqueue_spend_alert(db, tenant_id, str(threshold), period)
