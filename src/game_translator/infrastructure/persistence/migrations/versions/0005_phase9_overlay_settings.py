"""Create Profile-owned Phase 9 overlay settings."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_phase9_overlay_settings"
down_revision: str | None = "0004_phase8_hotkeys"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "overlay_settings",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("game_profile_id", sa.String(length=36), nullable=False),
        sa.Column("overlay_type", sa.String(length=32), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("activation_mode", sa.String(length=32), nullable=False),
        sa.Column("x", sa.Float(), nullable=False),
        sa.Column("y", sa.Float(), nullable=False),
        sa.Column("width", sa.Float(), nullable=False),
        sa.Column("height", sa.Float(), nullable=False),
        sa.Column("opacity", sa.Float(), nullable=False),
        sa.Column("locked", sa.Boolean(), nullable=False),
        sa.CheckConstraint(
            "overlay_type IN ('TRANSLATION')",
            name="ck_overlay_settings_type",
        ),
        sa.CheckConstraint(
            "activation_mode IN ('HIDDEN', 'VISIBLE', 'INTERACTIVE', "
            "'EDITING', 'DISABLED')",
            name="ck_overlay_settings_activation_mode",
        ),
        sa.CheckConstraint(
            "enabled IN (0, 1)",
            name="ck_overlay_settings_enabled",
        ),
        sa.CheckConstraint(
            "locked IN (0, 1)",
            name="ck_overlay_settings_locked",
        ),
        sa.CheckConstraint(
            "x >= 0 AND x <= 1 AND y >= 0 AND y <= 1 AND "
            "width > 0 AND width <= 1 AND height > 0 AND height <= 1 AND "
            "x + width <= 1 AND y + height <= 1",
            name="ck_overlay_settings_normalized_rect",
        ),
        sa.CheckConstraint(
            "opacity >= 0.1 AND opacity <= 1.0",
            name="ck_overlay_settings_opacity",
        ),
        sa.CheckConstraint(
            "(enabled = 0 AND activation_mode = 'DISABLED') OR "
            "(enabled = 1 AND activation_mode <> 'DISABLED')",
            name="ck_overlay_settings_enabled_mode",
        ),
        sa.ForeignKeyConstraint(
            ["game_profile_id"],
            ["game_profiles.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "game_profile_id",
            "overlay_type",
            name="uq_overlay_settings_profile_type",
        ),
    )
    op.create_index(
        op.f("ix_overlay_settings_game_profile_id"),
        "overlay_settings",
        ["game_profile_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_overlay_settings_game_profile_id"),
        table_name="overlay_settings",
    )
    op.drop_table("overlay_settings")
