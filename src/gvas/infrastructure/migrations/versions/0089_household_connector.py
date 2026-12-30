"""Household: a read-only connector for outside assistants (off by default)

Revision ID: 0089_household_connector
Revises: 0088_calendar_word_index
"""

import sqlalchemy as sa
from alembic import op

revision = "0089_household_connector"
down_revision = "0088_calendar_word_index"
branch_labels = None
depends_on = None


def _business() -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(
        "business_id", sa.Uuid(), sa.ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "household_connector_clients",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("redirect_uris", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "household_connector_links",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _business(),
        sa.Column("label", sa.String(80), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("code_hash", sa.String(64), unique=True),
        sa.Column("client_id", sa.String(64)),
        sa.Column("redirect_uri", sa.String(512)),
        sa.Column("challenge", sa.String(128)),
        sa.Column("grant_hash", sa.String(64), unique=True),
        sa.Column("granted_at", sa.DateTime(timezone=True)),
        sa.Column("token_hash", sa.String(64), unique=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("last_seen_at", sa.DateTime(timezone=True)),
    )
    op.create_index(
        "ix_household_connector_links_business_id", "household_connector_links", ["business_id"]
    )
    op.create_table(
        "household_connector_settings",
        sa.Column(
            "business_id",
            sa.Uuid(),
            sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("chores", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("shopping", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_table(
        "household_connector_reads",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _business(),
        sa.Column(
            "link_id",
            sa.Uuid(),
            sa.ForeignKey("household_connector_links.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("tool", sa.String(40), nullable=False),
        sa.Column("outcome", sa.String(16), nullable=False),
        sa.Column("lines", sa.Integer(), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_household_connector_reads_business_id", "household_connector_reads", ["business_id"]
    )
    op.create_index(
        "ix_household_connector_reads_link_id", "household_connector_reads", ["link_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_household_connector_reads_link_id", table_name="household_connector_reads")
    op.drop_index(
        "ix_household_connector_reads_business_id", table_name="household_connector_reads"
    )
    op.drop_table("household_connector_reads")
    op.drop_table("household_connector_settings")
    op.drop_index(
        "ix_household_connector_links_business_id", table_name="household_connector_links"
    )
    op.drop_table("household_connector_links")
    op.drop_table("household_connector_clients")
