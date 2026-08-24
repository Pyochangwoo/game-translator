"""Add a global hotkey action for live Overlay geometry editing."""

from collections.abc import Sequence
from uuid import uuid4

import sqlalchemy as sa
from alembic import op

revision: str = "0013_phase12c_overlay_edit_hotkey"
down_revision: str | None = "0012_phase18_ai_provider_ownership"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ACTION_CONSTRAINT = "ck_hotkey_bindings_action"
_PREVIOUS_ACTIONS = (
    "action IN ('TRANSLATE_DEFAULT', "
    "'TRANSLATE_DEFAULT_AND_ADDITIONAL', 'TRANSLATE_ALL_ENABLED', "
    "'OPEN_REGION_SELECTOR', 'RESET_CONTEXT', 'TOGGLE_OVERLAY', "
    "'TOGGLE_OVERLAY_INTERACTION', 'SHOW_SHORTCUT_HELP', "
    "'TRANSLATE_REGION')"
)
_CURRENT_ACTIONS = (
    "action IN ('TRANSLATE_DEFAULT', "
    "'TRANSLATE_DEFAULT_AND_ADDITIONAL', 'TRANSLATE_ALL_ENABLED', "
    "'OPEN_REGION_SELECTOR', 'RESET_CONTEXT', 'TOGGLE_OVERLAY', "
    "'TOGGLE_OVERLAY_INTERACTION', 'TOGGLE_OVERLAY_EDITING', "
    "'SHOW_SHORTCUT_HELP', 'TRANSLATE_REGION')"
)
_EDIT_ACTION = "TOGGLE_OVERLAY_EDITING"
_EDIT_BINDING_ID = "10000000-0000-4000-8000-000000000009"


def _replace_action_constraint(expression: str) -> None:
    with op.batch_alter_table("hotkey_bindings") as batch_op:
        batch_op.drop_constraint(_ACTION_CONSTRAINT, type_="check")
        batch_op.create_check_constraint(_ACTION_CONSTRAINT, expression)


def _available_edit_binding_id() -> str:
    connection = op.get_bind()
    candidate = _EDIT_BINDING_ID
    while connection.execute(
        sa.text(
            "SELECT 1 FROM hotkey_bindings WHERE id = :binding_id LIMIT 1"
        ),
        {"binding_id": candidate},
    ).scalar_one_or_none() is not None:
        candidate = str(uuid4())
    return candidate


def upgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE overlay_settings "
            "SET activation_mode = 'VISIBLE', enabled = 1, locked = 1 "
            "WHERE activation_mode = 'EDITING'"
        )
    )
    _replace_action_constraint(_CURRENT_ACTIONS)
    binding_id = _available_edit_binding_id()
    op.execute(
        sa.text(
            "INSERT INTO hotkey_bindings "
            "(id, game_profile_id, region_id, action, key, ctrl, alt, shift, win, enabled) "
            "SELECT :binding_id, NULL, NULL, :action, 'M', 1, 1, 1, 0, "
            "CASE WHEN EXISTS ("
            "SELECT 1 FROM hotkey_bindings "
            "WHERE enabled = 1 AND key = 'M' AND ctrl = 1 AND alt = 1 "
            "AND shift = 1 AND win = 0"
            ") THEN 0 ELSE 1 END "
            "WHERE NOT EXISTS ("
            "SELECT 1 FROM hotkey_bindings WHERE action = :action "
            "AND game_profile_id IS NULL"
            ")"
        ).bindparams(binding_id=binding_id, action=_EDIT_ACTION)
    )


def downgrade() -> None:
    op.execute(
        sa.text("DELETE FROM hotkey_bindings WHERE action = :action").bindparams(
            action=_EDIT_ACTION
        )
    )
    _replace_action_constraint(_PREVIOUS_ACTIONS)
