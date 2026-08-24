"""Create the Phase 14 context-aware translation cache."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010_phase14_translation_cache"
down_revision: str | None = "0009_phase13_learning"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "translation_cache",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("cache_key", sa.String(length=64), nullable=False),
        sa.Column("cache_kind", sa.String(length=32), nullable=False),
        sa.Column("result_json", sa.Text(), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=256), nullable=False),
        sa.Column("prompt_version", sa.String(length=64), nullable=False),
        sa.Column("schema_version", sa.String(length=64), nullable=False),
        sa.Column("glossary_id", sa.String(length=128), nullable=True),
        sa.Column("glossary_version", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("hit_count", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "length(cache_key) = 64 AND cache_key NOT GLOB '*[^0-9a-f]*'",
            name="ck_translation_cache_key",
        ),
        sa.CheckConstraint(
            "cache_kind IN ('FAST', 'DETAIL_STAGE_1', 'DETAIL_STAGE_2')",
            name="ck_translation_cache_kind",
        ),
        sa.CheckConstraint(
            "length(trim(result_json)) > 0",
            name="ck_translation_cache_result",
        ),
        sa.CheckConstraint(
            "hit_count >= 0",
            name="ck_translation_cache_hit_count",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("cache_key", name="uq_translation_cache_key"),
    )
    op.create_index(
        "ix_translation_cache_kind_last_used",
        "translation_cache",
        ["cache_kind", "last_used_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_translation_cache_kind_last_used",
        table_name="translation_cache",
    )
    op.drop_table("translation_cache")
