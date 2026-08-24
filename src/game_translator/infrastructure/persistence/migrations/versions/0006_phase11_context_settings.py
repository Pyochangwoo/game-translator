"""Create Profile-owned Phase 11 context settings."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_phase11_context_settings"
down_revision: str | None = "0005_phase9_overlay_settings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "context_settings",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("game_profile_id", sa.String(length=36), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("previous_sentence_count", sa.Integer(), nullable=False),
        sa.Column("token_budget", sa.Integer(), nullable=False),
        sa.Column("include_previous_translation", sa.Boolean(), nullable=False),
        sa.Column("inactivity_reset_minutes", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "enabled IN (0, 1)",
            name="ck_context_settings_enabled",
        ),
        sa.CheckConstraint(
            "previous_sentence_count >= 0 AND previous_sentence_count <= 10",
            name="ck_context_settings_previous_sentence_count",
        ),
        sa.CheckConstraint(
            "token_budget >= 1 AND token_budget <= 1200",
            name="ck_context_settings_token_budget",
        ),
        sa.CheckConstraint(
            "include_previous_translation IN (0, 1)",
            name="ck_context_settings_include_previous_translation",
        ),
        sa.CheckConstraint(
            "inactivity_reset_minutes = 0 OR "
            "(inactivity_reset_minutes >= 1 AND inactivity_reset_minutes <= 1440)",
            name="ck_context_settings_inactivity_reset_minutes",
        ),
        sa.ForeignKeyConstraint(
            ["game_profile_id"],
            ["game_profiles.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "game_profile_id",
            name="uq_context_settings_game_profile_id",
        ),
    )
    op.create_index(
        op.f("ix_context_settings_game_profile_id"),
        "context_settings",
        ["game_profile_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_context_settings_game_profile_id"),
        table_name="context_settings",
    )
    op.drop_table("context_settings")
