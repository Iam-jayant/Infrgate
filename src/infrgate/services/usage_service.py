"""
Usage maths: token estimation and cost calculation.

Ledger writes live in services/idempotency.py, next to the claim they finalize.

Spec reference: 10-usage-accounting.md §5, §6
"""

from __future__ import annotations


def estimate_prompt_tokens(messages: list[dict]) -> int:
    """
    Rough token estimation from message content (~4 characters per token).

    Used for TPM limiting before the provider call, and as a fallback when
    a stream ends before the provider reports usage.
    """
    total_chars = sum(len(m.get("content", "")) for m in messages)
    overhead = len(messages) * 4  # Per-message overhead
    return max(1, (total_chars + overhead) // 4)


def calculate_cost_microcents(
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    cost_config: dict[str, dict[str, float]],
) -> int:
    """
    Cost in micro-cents. Rates in `cost_config` are cents per 1,000 tokens.

        cents      = tokens * rate / 1000
        microcents = cents * 1,000,000 = tokens * rate * 1000
    """
    rates = cost_config.get(model, {})
    return round(
        (prompt_tokens * rates.get("prompt", 0.0) + completion_tokens * rates.get("completion", 0.0))
        * 1000
    )
