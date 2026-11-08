"""micro-cent money, monthly spend period, request hash, price fix, shared alias

Revision ID: a1f3c7d9e5b2
Revises: e4b9c1d2f3a4
Create Date: 2026-12-09
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "a1f3c7d9e5b2"
down_revision: Union[str, None] = "e4b9c1d2f3a4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# One virtual model name served by three providers, so failover has somewhere to go.
SHARED_ALIAS = "infrgate/fast"
ALIAS_TARGETS = {
    "gemini": "gemini-2.5-flash",
    "openai": "gpt-4o-mini",
    "huggingface": "Qwen/Qwen2.5-72B-Instruct",
}


def _rescale_prices(factor: str) -> None:
    op.execute(f"""
        UPDATE provider_configs SET cost_per_1k_tokens = COALESCE((
            SELECT jsonb_object_agg(m.key, jsonb_build_object(
                'prompt', (m.value->>'prompt')::numeric {factor},
                'completion', (m.value->>'completion')::numeric {factor}))
            FROM jsonb_each(provider_configs.cost_per_1k_tokens) AS m
        ), '{{}}'::jsonb)
        WHERE provider_name IN ('gemini', 'openai')
    """)


def upgrade() -> None:
    op.add_column("usage_ledger", sa.Column("request_hash", sa.String(64), nullable=True))
    op.add_column("usage_ledger", sa.Column("cost_microcents", sa.BigInteger(), nullable=False, server_default="0"))
    op.execute("UPDATE usage_ledger SET cost_microcents = cost_cents * 1000000")
    op.drop_column("usage_ledger", "cost_cents")

    op.add_column("tenants", sa.Column("current_spend_microcents", sa.BigInteger(), nullable=False, server_default="0"))
    op.add_column("tenants", sa.Column("spend_period", sa.String(7), nullable=True))
    op.execute("""
        UPDATE tenants SET current_spend_microcents = current_spend_cents * 1000000,
                           spend_period = to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM')
    """)
    op.drop_column("tenants", "current_spend_cents")

    # The seeded numbers were USD per 1M tokens; the column is cents per 1K (= value / 10).
    _rescale_prices("/ 10")

    for provider, model_id in ALIAS_TARGETS.items():
        op.execute(f"""
            UPDATE provider_configs SET models = (
                SELECT jsonb_agg(CASE WHEN m->>'model_id' = '{model_id}'
                    THEN jsonb_set(m, '{{aliases}}', COALESCE(m->'aliases', '[]'::jsonb) || '["{SHARED_ALIAS}"]'::jsonb)
                    ELSE m END)
                FROM jsonb_array_elements(provider_configs.models) AS m
            )
            WHERE provider_name = '{provider}'
        """)


def downgrade() -> None:
    op.execute(f"""
        UPDATE provider_configs SET models = (
            SELECT jsonb_agg(jsonb_set(m, '{{aliases}}', COALESCE(m->'aliases', '[]'::jsonb) - '{SHARED_ALIAS}'))
            FROM jsonb_array_elements(provider_configs.models) AS m
        )
    """)
    _rescale_prices("* 10")

    op.add_column("tenants", sa.Column("current_spend_cents", sa.BigInteger(), nullable=False, server_default="0"))
    op.execute("UPDATE tenants SET current_spend_cents = current_spend_microcents / 1000000")
    op.drop_column("tenants", "spend_period")
    op.drop_column("tenants", "current_spend_microcents")

    op.add_column("usage_ledger", sa.Column("cost_cents", sa.BigInteger(), nullable=False, server_default="0"))
    op.execute("UPDATE usage_ledger SET cost_cents = cost_microcents / 1000000")
    op.drop_column("usage_ledger", "cost_microcents")
    op.drop_column("usage_ledger", "request_hash")
