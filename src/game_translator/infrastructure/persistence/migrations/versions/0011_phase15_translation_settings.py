"""Create Profile-owned Phase 15 AI, prompt, and glossary settings."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011_phase15_translation_settings"
down_revision: str | None = "0010_phase14_translation_cache"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ai_profiles",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("owner_game_profile_id", sa.String(length=36), nullable=False),
        sa.Column("stage", sa.String(length=16), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("base_url", sa.String(length=2048), nullable=False),
        sa.Column("model", sa.String(length=256), nullable=False),
        sa.Column("timeout_ms", sa.Integer(), nullable=False),
        sa.Column("max_new_tokens", sa.Integer(), nullable=False),
        sa.Column("temperature", sa.Float(), nullable=False),
        sa.Column("token_limit_field", sa.String(length=32), nullable=False),
        sa.Column("credential_id", sa.String(length=256), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("stage IN ('FAST', 'DETAIL')", name="ck_ai_profiles_stage"),
        sa.CheckConstraint(
            "provider = 'OPENAI_COMPATIBLE'",
            name="ck_ai_profiles_provider",
        ),
        sa.CheckConstraint(
            "timeout_ms BETWEEN 100 AND 600000",
            name="ck_ai_profiles_timeout",
        ),
        sa.CheckConstraint(
            "max_new_tokens BETWEEN 1 AND 8192",
            name="ck_ai_profiles_max_new_tokens",
        ),
        sa.CheckConstraint(
            "temperature >= 0 AND temperature <= 2",
            name="ck_ai_profiles_temperature",
        ),
        sa.CheckConstraint(
            "token_limit_field IN ('max_completion_tokens', 'max_tokens')",
            name="ck_ai_profiles_token_limit_field",
        ),
        sa.CheckConstraint("enabled IN (0, 1)", name="ck_ai_profiles_enabled"),
        sa.ForeignKeyConstraint(
            ["owner_game_profile_id"],
            ["game_profiles.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "owner_game_profile_id",
            "stage",
            name="uq_ai_profiles_owner_stage",
        ),
        sa.UniqueConstraint("credential_id", name="uq_ai_profiles_credential_id"),
    )
    op.create_index(
        op.f("ix_ai_profiles_owner_game_profile_id"),
        "ai_profiles",
        ["owner_game_profile_id"],
        unique=False,
    )
    op.create_table(
        "prompt_profiles",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("owner_game_profile_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("stage1_custom_prompt", sa.Text(), nullable=False),
        sa.Column("stage2_custom_prompt", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("version >= 1", name="ck_prompt_profiles_version"),
        sa.ForeignKeyConstraint(
            ["owner_game_profile_id"],
            ["game_profiles.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "owner_game_profile_id",
            name="uq_prompt_profiles_owner_game_profile_id",
        ),
    )
    op.create_index(
        op.f("ix_prompt_profiles_owner_game_profile_id"),
        "prompt_profiles",
        ["owner_game_profile_id"],
        unique=False,
    )
    op.create_table(
        "profile_translation_settings",
        sa.Column("game_profile_id", sa.String(length=36), nullable=False),
        sa.Column("fast_ai_profile_id", sa.String(length=36), nullable=False),
        sa.Column("detail_ai_profile_id", sa.String(length=36), nullable=False),
        sa.Column("prompt_profile_id", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "fast_ai_profile_id <> detail_ai_profile_id",
            name="ck_profile_translation_settings_distinct_ai",
        ),
        sa.ForeignKeyConstraint(
            ["game_profile_id"],
            ["game_profiles.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["fast_ai_profile_id"],
            ["ai_profiles.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["detail_ai_profile_id"],
            ["ai_profiles.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["prompt_profile_id"],
            ["prompt_profiles.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("game_profile_id"),
        sa.UniqueConstraint(
            "fast_ai_profile_id",
            name="uq_profile_translation_settings_fast_ai",
        ),
        sa.UniqueConstraint(
            "detail_ai_profile_id",
            name="uq_profile_translation_settings_detail_ai",
        ),
        sa.UniqueConstraint(
            "prompt_profile_id",
            name="uq_profile_translation_settings_prompt",
        ),
    )
    op.create_table(
        "glossaries",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("game_profile_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("normalization_version", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("version >= 1", name="ck_glossaries_version"),
        sa.ForeignKeyConstraint(
            ["game_profile_id"],
            ["game_profiles.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("game_profile_id", name="uq_glossaries_game_profile_id"),
    )
    op.create_index(
        op.f("ix_glossaries_game_profile_id"),
        "glossaries",
        ["game_profile_id"],
        unique=False,
    )
    op.create_table(
        "glossary_entries",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("glossary_id", sa.String(length=36), nullable=False),
        sa.Column("source", sa.String(length=300), nullable=False),
        sa.Column("normalized_source", sa.String(length=300), nullable=False),
        sa.Column("target", sa.String(length=300), nullable=False),
        sa.Column("entry_type", sa.String(length=32), nullable=False),
        sa.Column("case_sensitive", sa.Boolean(), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("notes", sa.String(length=1000), nullable=False),
        sa.Column("review_status", sa.String(length=16), nullable=False),
        sa.Column("distribution_scope", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "entry_type IN ('PROPER_NOUN', 'CHARACTER', 'LOCATION', 'ITEM', "
            "'MOVE', 'TERM', 'OTHER')",
            name="ck_glossary_entries_type",
        ),
        sa.CheckConstraint(
            "case_sensitive IN (0, 1)",
            name="ck_glossary_entries_case_sensitive",
        ),
        sa.CheckConstraint("enabled IN (0, 1)", name="ck_glossary_entries_enabled"),
        sa.CheckConstraint(
            "review_status IN ('APPROVED', 'PENDING')",
            name="ck_glossary_entries_review_status",
        ),
        sa.CheckConstraint(
            "review_status = 'APPROVED' OR enabled = 0",
            name="ck_glossary_entries_pending_disabled",
        ),
        sa.CheckConstraint(
            "distribution_scope IN ('LOCAL_ONLY', 'REDISTRIBUTABLE')",
            name="ck_glossary_entries_distribution_scope",
        ),
        sa.ForeignKeyConstraint(
            ["glossary_id"],
            ["glossaries.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "glossary_id",
            "normalized_source",
            name="uq_glossary_entries_normalized_source",
        ),
    )
    op.create_index(
        op.f("ix_glossary_entries_glossary_id"),
        "glossary_entries",
        ["glossary_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_glossary_entries_glossary_id"), table_name="glossary_entries")
    op.drop_table("glossary_entries")
    op.drop_index(op.f("ix_glossaries_game_profile_id"), table_name="glossaries")
    op.drop_table("glossaries")
    op.drop_table("profile_translation_settings")
    op.drop_index(
        op.f("ix_prompt_profiles_owner_game_profile_id"),
        table_name="prompt_profiles",
    )
    op.drop_table("prompt_profiles")
    op.drop_index(
        op.f("ix_ai_profiles_owner_game_profile_id"),
        table_name="ai_profiles",
    )
    op.drop_table("ai_profiles")
