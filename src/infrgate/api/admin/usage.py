"""
Usage query endpoints.

Spec reference: 02-api-design.md §3.4
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from infrgate.auth.dependencies import verify_admin
from infrgate.db.engine import get_db
from infrgate.db.models.usage_ledger import UsageLedger
from infrgate.money import to_cents
from infrgate.schemas.common import PaginatedResponse, PaginationParams
from infrgate.schemas.usage import UsageRecordResponse, UsageSummaryByModel, UsageSummaryResponse

router = APIRouter(dependencies=[Depends(verify_admin)])


@router.get("/usage", response_model=PaginatedResponse[UsageRecordResponse])
async def query_usage(
    pagination: PaginationParams = Depends(),
    tenant_id: uuid.UUID | None = Query(default=None),
    model: str | None = Query(default=None),
    start_date: datetime | None = Query(default=None),
    end_date: datetime | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    """Query usage records with filters and pagination."""
    query = select(UsageLedger)
    count_query = select(func.count()).select_from(UsageLedger)

    if tenant_id:
        query = query.where(UsageLedger.tenant_id == tenant_id)
        count_query = count_query.where(UsageLedger.tenant_id == tenant_id)
    if model:
        query = query.where(UsageLedger.model == model)
        count_query = count_query.where(UsageLedger.model == model)
    if start_date:
        query = query.where(UsageLedger.created_at >= start_date)
        count_query = count_query.where(UsageLedger.created_at >= start_date)
    if end_date:
        query = query.where(UsageLedger.created_at <= end_date)
        count_query = count_query.where(UsageLedger.created_at <= end_date)

    if not start_date and not end_date:
        thirty_days_ago = datetime.now(timezone.utc) - timedelta(days=30)
        query = query.where(UsageLedger.created_at >= thirty_days_ago)
        count_query = count_query.where(UsageLedger.created_at >= thirty_days_ago)

    total_result = await db.execute(count_query)
    total = total_result.scalar_one()

    query = query.order_by(UsageLedger.created_at.desc()).limit(pagination.limit).offset(pagination.offset)
    result = await db.execute(query)
    records = list(result.scalars().all())

    return PaginatedResponse(
        items=[UsageRecordResponse.model_validate(r) for r in records],
        total=total,
        limit=pagination.limit,
        offset=pagination.offset,
    )


@router.get("/usage/summary", response_model=UsageSummaryResponse)
async def usage_summary(
    tenant_id: uuid.UUID | None = Query(default=None),
    start_date: datetime | None = Query(default=None),
    end_date: datetime | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    """Aggregated usage summary with per-model breakdown."""
    now = datetime.now(timezone.utc)
    period_start = start_date or (now - timedelta(days=30))
    period_end = end_date or now

    query = (
        select(
            UsageLedger.model,
            func.count(),
            func.coalesce(func.sum(UsageLedger.prompt_tokens), 0),
            func.coalesce(func.sum(UsageLedger.completion_tokens), 0),
            func.coalesce(func.sum(UsageLedger.total_tokens), 0),
            func.coalesce(func.sum(UsageLedger.cost_microcents), 0),
        )
        .where(
            UsageLedger.created_at >= period_start,
            UsageLedger.created_at <= period_end,
        )
        .group_by(UsageLedger.model)
    )
    if tenant_id:
        query = query.where(UsageLedger.tenant_id == tenant_id)

    rows = (await db.execute(query)).all()

    return UsageSummaryResponse(
        tenant_id=tenant_id,
        period_start=period_start,
        period_end=period_end,
        total_requests=sum(r[1] for r in rows),
        total_prompt_tokens=sum(r[2] for r in rows),
        total_completion_tokens=sum(r[3] for r in rows),
        total_tokens=sum(r[4] for r in rows),
        total_cost_cents=to_cents(int(sum(r[5] for r in rows))),
        by_model={
            r[0]: UsageSummaryByModel(requests=r[1], total_tokens=r[4], cost_cents=to_cents(int(r[5])))
            for r in rows
        },
    )
