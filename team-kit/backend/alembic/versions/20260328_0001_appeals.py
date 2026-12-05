"""Таблица appeals для истории обращений.

Revision ID: 20260328_0001
Revises:
Create Date: 2026-03-28

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "20260328_0001"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "appeals",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("msisdn", sa.String(length=16), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.String(length=40), nullable=False),
        sa.Column("updated_at", sa.String(length=40), nullable=False),
        sa.Column("touched_at", sa.Float(), nullable=False, server_default="0"),
        sa.Column("intents", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("decision", sa.String(length=64), nullable=True),
        sa.Column("ticket_id", sa.String(length=64), nullable=True),
        sa.Column("model_calls", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("messages", sa.Text(), nullable=False, server_default="[]"),
    )
    op.create_index("ix_appeals_msisdn", "appeals", ["msisdn"])
    op.create_index("appeals_msisdn_updated", "appeals", ["msisdn", "updated_at"])


def downgrade() -> None:
    op.drop_index("appeals_msisdn_updated", table_name="appeals")
    op.drop_index("ix_appeals_msisdn", table_name="appeals")
    op.drop_table("appeals")
