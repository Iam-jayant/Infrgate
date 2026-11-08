"""
Tenant model — multi-tenant identity, plan, spend cap, and status.

Spec reference: 03-data-model.md §3.1
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Index, String, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import JSON

from infrgate.db.models import Base, TimestampMixin, UUIDPrimaryKeyMixin
from infrgate.money import current_billing_period, to_cents, to_microcents


class Tenant(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Multi-tenant identity with plan configuration and spend tracking."""

    __tablename__ = "tenants"

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    plan: Mapped[str] = mapped_column(String(50), nullable=False, server_default="free")
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="active")
    spend_cap_cents: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # Spend for `spend_period` only; a new month implicitly starts from zero.
    current_spend_microcents: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    spend_period: Mapped[str | None] = mapped_column(String(7), nullable=True)
    config: Mapped[dict] = mapped_column(JSON().with_variant(JSONB, "postgresql"), nullable=False, server_default="{}")

    @property
    def current_spend_cents(self) -> float:
        """This month's spend in cents. Last month's total reads as zero."""
        if self.spend_period != current_billing_period():
            return 0.0
        return to_cents(self.current_spend_microcents or 0)

    @current_spend_cents.setter
    def current_spend_cents(self, cents: float) -> None:
        self.current_spend_microcents = to_microcents(cents)
        self.spend_period = current_billing_period()

    # ── Relationships ─────────────────────────────────────────────────────
    api_keys = relationship("ApiKey", back_populates="tenant", cascade="all, delete-orphan")
    usage_records = relationship("UsageLedger", back_populates="tenant")

    # ── Constraints ───────────────────────────────────────────────────────
    __table_args__ = (
        CheckConstraint(
            "plan IN ('free', 'standard', 'enterprise')",
            name="chk_tenant_plan",
        ),
        CheckConstraint(
            "status IN ('active', 'suspended')",
            name="chk_tenant_status",
        ),
        Index("idx_tenants_status", "status"),
        Index("idx_tenants_plan", "plan"),
    )
