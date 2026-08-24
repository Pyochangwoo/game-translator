"""Create Phase 8 global and Profile hotkey bindings."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_phase8_hotkeys"
down_revision: str | None = "0003_phase7_ocr_column_contract"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_DEFAULT_GLOBAL_BINDINGS = (
    ("10000000-0000-4000-8000-000000000001", "TRANSLATE_DEFAULT", "T"),
    (
        "10000000-0000-4000-8000-000000000002",
        "TRANSLATE_DEFAULT_AND_ADDITIONAL",
        "A",
    ),
    ("10000000-0000-4000-8000-000000000003", "TRANSLATE_ALL_ENABLED", "E"),
    ("10000000-0000-4000-8000-000000000004", "OPEN_REGION_SELECTOR", "R"),
    ("10000000-0000-4000-8000-000000000005", "RESET_CONTEXT", "C"),
    ("10000000-0000-4000-8000-000000000006", "TOGGLE_OVERLAY", "O"),
    (
        "10000000-0000-4000-8000-000000000007",
        "TOGGLE_OVERLAY_INTERACTION",
        "I",
    ),
    ("10000000-0000-4000-8000-000000000008", "SHOW_SHORTCUT_HELP", "H"),
)


def upgrade() -> None:
    table = op.create_table(
        "hotkey_bindings",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("game_profile_id", sa.String(length=36), nullable=True),
        sa.Column("region_id", sa.String(length=36), nullable=True),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("key", sa.String(length=32), nullable=False),
        sa.Column("ctrl", sa.Boolean(), nullable=False),
        sa.Column("alt", sa.Boolean(), nullable=False),
        sa.Column("shift", sa.Boolean(), nullable=False),
        sa.Column("win", sa.Boolean(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.CheckConstraint(
            "action IN ('TRANSLATE_DEFAULT', "
            "'TRANSLATE_DEFAULT_AND_ADDITIONAL', 'TRANSLATE_ALL_ENABLED', "
            "'OPEN_REGION_SELECTOR', 'RESET_CONTEXT', 'TOGGLE_OVERLAY', "
            "'TOGGLE_OVERLAY_INTERACTION', 'SHOW_SHORTCUT_HELP', "
            "'TRANSLATE_REGION')",
            name="ck_hotkey_bindings_action",
        ),
        sa.CheckConstraint(
            "length(key) > 0 AND length(key) <= 32 AND key = upper(key)",
            name="ck_hotkey_bindings_key",
        ),
        sa.CheckConstraint("ctrl IN (0, 1)", name="ck_hotkey_bindings_ctrl"),
        sa.CheckConstraint("alt IN (0, 1)", name="ck_hotkey_bindings_alt"),
        sa.CheckConstraint("shift IN (0, 1)", name="ck_hotkey_bindings_shift"),
        sa.CheckConstraint("win IN (0, 1)", name="ck_hotkey_bindings_win"),
        sa.CheckConstraint("enabled IN (0, 1)", name="ck_hotkey_bindings_enabled"),
        sa.CheckConstraint(
            "(action = 'TRANSLATE_REGION' AND game_profile_id IS NOT NULL "
            "AND region_id IS NOT NULL) OR "
            "(action <> 'TRANSLATE_REGION' AND region_id IS NULL)",
            name="ck_hotkey_bindings_region_action",
        ),
        sa.ForeignKeyConstraint(
            ["game_profile_id"],
            ["game_profiles.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["region_id", "game_profile_id"],
            ["ocr_regions.id", "ocr_regions.game_profile_id"],
            name="fk_hotkey_bindings_region_profile",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_hotkey_bindings_game_profile_id"),
        "hotkey_bindings",
        ["game_profile_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_hotkey_bindings_region_id"),
        "hotkey_bindings",
        ["region_id"],
        unique=False,
    )
    op.create_index(
        "uq_hotkey_global_action",
        "hotkey_bindings",
        ["action"],
        unique=True,
        sqlite_where=sa.text("game_profile_id IS NULL"),
    )
    op.create_index(
        "uq_hotkey_profile_action",
        "hotkey_bindings",
        ["game_profile_id", "action"],
        unique=True,
        sqlite_where=sa.text(
            "game_profile_id IS NOT NULL AND action <> 'TRANSLATE_REGION'"
        ),
    )
    op.create_index(
        "uq_hotkey_profile_region_action",
        "hotkey_bindings",
        ["game_profile_id", "action", "region_id"],
        unique=True,
        sqlite_where=sa.text("action = 'TRANSLATE_REGION'"),
    )
    op.bulk_insert(
        table,
        [
            {
                "id": binding_id,
                "game_profile_id": None,
                "region_id": None,
                "action": action,
                "key": key,
                "ctrl": True,
                "alt": False,
                "shift": True,
                "win": False,
                "enabled": True,
            }
            for binding_id, action, key in _DEFAULT_GLOBAL_BINDINGS
        ],
    )


def downgrade() -> None:
    op.drop_index("uq_hotkey_profile_region_action", table_name="hotkey_bindings")
    op.drop_index("uq_hotkey_profile_action", table_name="hotkey_bindings")
    op.drop_index("uq_hotkey_global_action", table_name="hotkey_bindings")
    op.drop_index(
        op.f("ix_hotkey_bindings_region_id"),
        table_name="hotkey_bindings",
    )
    op.drop_index(
        op.f("ix_hotkey_bindings_game_profile_id"),
        table_name="hotkey_bindings",
    )
    op.drop_table("hotkey_bindings")
