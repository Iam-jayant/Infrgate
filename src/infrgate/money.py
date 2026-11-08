"""
Money units and billing periods.

A single request often costs a fraction of a cent, so costs are stored as
integer micro-cents (1 cent = 1,000,000). Integers never drift the way
floats do, and nothing is lost to per-request rounding. Caps and API
responses stay in cents.
"""

from __future__ import annotations

from datetime import datetime, timezone

MICROCENTS_PER_CENT = 1_000_000


def to_cents(microcents: int) -> float:
    return microcents / MICROCENTS_PER_CENT


def to_microcents(cents: float) -> int:
    return round(cents * MICROCENTS_PER_CENT)


def current_billing_period() -> str:
    """Calendar month in UTC, e.g. '2026-12'."""
    return datetime.now(timezone.utc).strftime("%Y-%m")
