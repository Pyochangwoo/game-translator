"""Create optional Profile and Region text-source settings."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_phase12a_text_sources"
down_revision: str | None = "0006_phase11_context_settings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "profile_text_sources",
        sa.Column("game_profile_id", sa.String(length=36), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("arm9_port", sa.Integer(), nullable=False),
        sa.Column("arm7_port", sa.Integer(), nullable=False),
        sa.Column("timeout_ms", sa.Integer(), nullable=False),
        sa.Column("expected_game_identity", sa.String(length=4), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "kind = 'MELONDS_GDB'",
            name="ck_profile_text_sources_kind",
        ),
        sa.CheckConstraint(
            "arm9_port >= 1 AND arm9_port <= 65535",
            name="ck_profile_text_sources_arm9_port",
        ),
        sa.CheckConstraint(
            "arm7_port >= 1 AND arm7_port <= 65535",
            name="ck_profile_text_sources_arm7_port",
        ),
        sa.CheckConstraint(
            "arm9_port <> arm7_port",
            name="ck_profile_text_sources_distinct_ports",
        ),
        sa.CheckConstraint(
            "timeout_ms >= 10 AND timeout_ms <= 5000",
            name="ck_profile_text_sources_timeout",
        ),
        sa.CheckConstraint(
            "length(expected_game_identity) = 4 "
            "AND expected_game_identity NOT GLOB '*[^A-Z0-9]*'",
            name="ck_profile_text_sources_identity",
        ),
        sa.ForeignKeyConstraint(
            ["game_profile_id"],
            ["game_profiles.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("game_profile_id"),
    )
    op.create_table(
        "region_text_sources",
        sa.Column("region_id", sa.String(length=36), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("cpu", sa.String(length=8), nullable=False),
        sa.Column("address", sa.Integer(), nullable=False),
        sa.Column("pointer_offsets", sa.String(length=128), nullable=False),
        sa.Column("max_bytes", sa.Integer(), nullable=False),
        sa.Column("decoder_id", sa.String(length=32), nullable=False),
        sa.Column("terminator", sa.LargeBinary(length=8), nullable=False),
        sa.Column("fallback_to_ocr", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "kind = 'MELONDS_GDB'",
            name="ck_region_text_sources_kind",
        ),
        sa.CheckConstraint(
            "cpu IN ('ARM9', 'ARM7')",
            name="ck_region_text_sources_cpu",
        ),
        sa.CheckConstraint(
            "address >= 33554432 AND address <= 50331647",
            name="ck_region_text_sources_address",
        ),
        sa.CheckConstraint(
            "length(pointer_offsets) BETWEEN 2 AND 128",
            name="ck_region_text_sources_pointer_offsets",
        ),
        sa.CheckConstraint(
            "max_bytes >= 1 AND max_bytes <= 512",
            name="ck_region_text_sources_max_bytes",
        ),
        sa.CheckConstraint(
            "decoder_id IN ('ascii-nul', 'utf8-nul', 'utf16le-nul')",
            name="ck_region_text_sources_decoder",
        ),
        sa.CheckConstraint(
            "length(terminator) BETWEEN 1 AND 8",
            name="ck_region_text_sources_terminator",
        ),
        sa.CheckConstraint(
            "fallback_to_ocr IN (0, 1)",
            name="ck_region_text_sources_fallback",
        ),
        sa.ForeignKeyConstraint(
            ["region_id"],
            ["ocr_regions.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("region_id"),
    )


def downgrade() -> None:
    op.drop_table("region_text_sources")
    op.drop_table("profile_text_sources")
