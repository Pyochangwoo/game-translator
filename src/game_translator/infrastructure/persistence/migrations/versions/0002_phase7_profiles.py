"""Create the Phase 7 game profile and OCR region tables."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_phase7_profiles"
down_revision: str | None = "0001_foundation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ACTIVE_PROFILE_KEY = "active_game_profile_id"


def upgrade() -> None:
    op.create_table(
        "games",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "game_profiles",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("game_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("process_name", sa.String(length=1024), nullable=False),
        sa.Column("window_class", sa.String(length=1024), nullable=False),
        sa.Column("title_pattern", sa.String(length=1024), nullable=False),
        sa.Column("default_region_id", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("length(trim(name)) > 0", name="ck_game_profiles_name"),
        sa.CheckConstraint(
            "length(trim(process_name)) > 0",
            name="ck_game_profiles_process_name",
        ),
        sa.CheckConstraint(
            "length(trim(window_class)) > 0",
            name="ck_game_profiles_window_class",
        ),
        sa.CheckConstraint(
            "length(trim(title_pattern)) > 0",
            name="ck_game_profiles_title_pattern",
        ),
        sa.ForeignKeyConstraint(
            ["game_id"],
            ["games.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["default_region_id", "id"],
            ["ocr_regions.id", "ocr_regions.game_profile_id"],
            name="fk_game_profiles_default_region",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_game_profiles_game_id"),
        "game_profiles",
        ["game_id"],
        unique=False,
    )
    op.create_table(
        "ocr_regions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("game_profile_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("region_type", sa.String(length=32), nullable=False),
        sa.Column("normalized_x", sa.Float(), nullable=False),
        sa.Column("normalized_y", sa.Float(), nullable=False),
        sa.Column("normalized_width", sa.Float(), nullable=False),
        sa.Column("normalized_height", sa.Float(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("is_additional_target", sa.Boolean(), nullable=False),
        sa.Column("ocr_model", sa.String(length=32), nullable=False),
        sa.Column("confidence_threshold", sa.Float(), nullable=False),
        sa.Column("preprocess_scale", sa.Float(), nullable=False),
        sa.Column("preprocess_grayscale", sa.Boolean(), nullable=False),
        sa.Column("preprocess_contrast", sa.Float(), nullable=False),
        sa.Column("preprocess_threshold", sa.Integer(), nullable=True),
        sa.Column("preprocess_sharpen", sa.Float(), nullable=False),
        sa.Column("context_enabled", sa.Boolean(), nullable=False),
        sa.Column("overlay_anchor", sa.String(length=64), nullable=False),
        sa.Column("display_order", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("length(trim(name)) > 0", name="ck_ocr_regions_name"),
        sa.CheckConstraint(
            "region_type IN ('DIALOGUE', 'CHOICE', 'BATTLE', "
            "'DESCRIPTION', 'MENU', 'CUSTOM')",
            name="ck_ocr_regions_type",
        ),
        sa.CheckConstraint(
            "normalized_x >= 0 AND normalized_x <= 1",
            name="ck_ocr_regions_x",
        ),
        sa.CheckConstraint(
            "normalized_y >= 0 AND normalized_y <= 1",
            name="ck_ocr_regions_y",
        ),
        sa.CheckConstraint(
            "normalized_width > 0 AND normalized_width <= 1",
            name="ck_ocr_regions_width",
        ),
        sa.CheckConstraint(
            "normalized_height > 0 AND normalized_height <= 1",
            name="ck_ocr_regions_height",
        ),
        sa.CheckConstraint(
            "normalized_x + normalized_width <= 1",
            name="ck_ocr_regions_right",
        ),
        sa.CheckConstraint(
            "normalized_y + normalized_height <= 1",
            name="ck_ocr_regions_bottom",
        ),
        sa.CheckConstraint("enabled IN (0, 1)", name="ck_ocr_regions_enabled"),
        sa.CheckConstraint(
            "is_additional_target IN (0, 1)",
            name="ck_ocr_regions_additional",
        ),
        sa.CheckConstraint(
            "context_enabled IN (0, 1)",
            name="ck_ocr_regions_context",
        ),
        sa.CheckConstraint(
            "ocr_model IN ('PP-OCRv6-small', 'PP-OCRv6-tiny')",
            name="ck_ocr_regions_model",
        ),
        sa.CheckConstraint(
            "confidence_threshold >= 0 AND confidence_threshold <= 1",
            name="ck_ocr_regions_confidence",
        ),
        sa.CheckConstraint(
            "preprocess_scale >= 0.25 AND preprocess_scale <= 8",
            name="ck_ocr_regions_scale",
        ),
        sa.CheckConstraint(
            "preprocess_grayscale IN (0, 1)",
            name="ck_ocr_regions_grayscale",
        ),
        sa.CheckConstraint(
            "preprocess_contrast >= 0.1 AND preprocess_contrast <= 4",
            name="ck_ocr_regions_contrast",
        ),
        sa.CheckConstraint(
            "preprocess_threshold IS NULL OR "
            "(preprocess_threshold >= 0 AND preprocess_threshold <= 255)",
            name="ck_ocr_regions_threshold",
        ),
        sa.CheckConstraint(
            "preprocess_sharpen >= 0 AND preprocess_sharpen <= 5",
            name="ck_ocr_regions_sharpen",
        ),
        sa.CheckConstraint(
            "display_order >= 0",
            name="ck_ocr_regions_display_order",
        ),
        sa.ForeignKeyConstraint(
            ["game_profile_id"],
            ["game_profiles.id"],
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "game_profile_id", name="uq_ocr_regions_profile"),
    )
    op.create_index(
        op.f("ix_ocr_regions_game_profile_id"),
        "ocr_regions",
        ["game_profile_id"],
        unique=False,
    )
    op.execute(
        sa.text(
            "INSERT INTO app_metadata (key, value) VALUES (:key, '')"
        ).bindparams(key=_ACTIVE_PROFILE_KEY)
    )


def downgrade() -> None:
    op.execute(
        sa.text("DELETE FROM app_metadata WHERE key = :key").bindparams(
            key=_ACTIVE_PROFILE_KEY
        )
    )
    op.execute("PRAGMA defer_foreign_keys=ON")
    op.drop_index(op.f("ix_ocr_regions_game_profile_id"), table_name="ocr_regions")
    op.drop_index(op.f("ix_game_profiles_game_id"), table_name="game_profiles")
    op.drop_table("ocr_regions")
    op.drop_table("game_profiles")
    op.drop_table("games")
