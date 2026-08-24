"""Allow Profile snapshots to own the bundled local AI provider."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012_phase18_ai_provider_ownership"
down_revision: str | None = "0011_phase15_translation_settings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PROVIDER_CONSTRAINT = "ck_ai_profiles_provider"
_EXTERNAL_ONLY = "provider = 'OPENAI_COMPATIBLE'"
_PROFILE_PROVIDERS = "provider IN ('OPENAI_COMPATIBLE', 'LOCAL_BUNDLED')"
_BINDING_TABLE = "profile_translation_settings"
_BINDING_BACKUP = "_phase18_profile_translation_settings_backup"
_BINDING_COLUMNS = (
    "game_profile_id",
    "fast_ai_profile_id",
    "detail_ai_profile_id",
    "prompt_profile_id",
    "created_at",
    "updated_at",
)


def _detach_profile_bindings() -> None:
    op.create_table(
        _BINDING_BACKUP,
        sa.Column("game_profile_id", sa.String(length=36), nullable=False),
        sa.Column("fast_ai_profile_id", sa.String(length=36), nullable=False),
        sa.Column("detail_ai_profile_id", sa.String(length=36), nullable=False),
        sa.Column("prompt_profile_id", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    columns = ", ".join(_BINDING_COLUMNS)
    op.execute(
        sa.text(
            f"INSERT INTO {_BINDING_BACKUP} ({columns}) "
            f"SELECT {columns} FROM {_BINDING_TABLE}"
        )
    )
    op.drop_table(_BINDING_TABLE)


def _restore_profile_bindings() -> None:
    op.create_table(
        _BINDING_TABLE,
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
    columns = ", ".join(_BINDING_COLUMNS)
    op.execute(
        sa.text(
            f"INSERT INTO {_BINDING_TABLE} ({columns}) "
            f"SELECT {columns} FROM {_BINDING_BACKUP}"
        )
    )
    op.drop_table(_BINDING_BACKUP)


def upgrade() -> None:
    _detach_profile_bindings()
    with op.batch_alter_table("ai_profiles") as batch_op:
        batch_op.drop_constraint(_PROVIDER_CONSTRAINT, type_="check")
        batch_op.create_check_constraint(
            _PROVIDER_CONSTRAINT,
            _PROFILE_PROVIDERS,
        )
    _restore_profile_bindings()


def downgrade() -> None:
    # The 0011 schema cannot represent app-owned providers. Converting to the
    # user-owned kind prevents an older app from claiming lifecycle ownership.
    op.execute(
        sa.text(
            "UPDATE ai_profiles SET provider = 'OPENAI_COMPATIBLE' "
            "WHERE provider = 'LOCAL_BUNDLED'"
        )
    )
    _detach_profile_bindings()
    with op.batch_alter_table("ai_profiles") as batch_op:
        batch_op.drop_constraint(_PROVIDER_CONSTRAINT, type_="check")
        batch_op.create_check_constraint(
            _PROVIDER_CONSTRAINT,
            _EXTERNAL_ONLY,
        )
    _restore_profile_bindings()
