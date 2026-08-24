"""Add Profile-scoped automatic dialogue detection settings."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_phase12b_auto_translation"
down_revision: str | None = "0007_phase12a_text_sources"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "auto_translation_settings",
        sa.Column("game_profile_id", sa.String(length=36), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("poll_interval_ms", sa.Integer(), nullable=False),
        sa.Column("stability_ms", sa.Integer(), nullable=False),
        sa.Column("max_ocr_interval_ms", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "enabled IN (0, 1)",
            name="ck_auto_translation_enabled",
        ),
        sa.CheckConstraint(
            "poll_interval_ms BETWEEN 100 AND 1000",
            name="ck_auto_translation_poll_interval",
        ),
        sa.CheckConstraint(
            "stability_ms BETWEEN 150 AND 2000",
            name="ck_auto_translation_stability",
        ),
        sa.CheckConstraint(
            "max_ocr_interval_ms BETWEEN 250 AND 5000",
            name="ck_auto_translation_max_ocr_interval",
        ),
        sa.CheckConstraint(
            "max_ocr_interval_ms >= poll_interval_ms",
            name="ck_auto_translation_interval_order",
        ),
        sa.ForeignKeyConstraint(
            ["game_profile_id"],
            ["game_profiles.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("game_profile_id"),
    )


def downgrade() -> None:
    op.drop_table("auto_translation_settings")
