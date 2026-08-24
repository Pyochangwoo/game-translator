"""Align Phase 7 OCR Region column names with the frozen data contract.

Revision ID: 0003_phase7_ocr_column_contract
Revises: 0002_phase7_profiles
"""

from __future__ import annotations

from alembic import op

revision = "0003_phase7_ocr_column_contract"
down_revision = "0002_phase7_profiles"
branch_labels = None
depends_on = None

_RENAMES = (
    ("region_type", "type"),
    ("confidence_threshold", "ocr_confidence_threshold"),
    ("preprocess_scale", "ocr_scale"),
    ("preprocess_grayscale", "ocr_grayscale"),
    ("preprocess_contrast", "ocr_contrast"),
    ("preprocess_threshold", "ocr_threshold"),
    ("preprocess_sharpen", "ocr_sharpen"),
)


def upgrade() -> None:
    for previous_name, contract_name in _RENAMES:
        op.alter_column(
            "ocr_regions",
            previous_name,
            new_column_name=contract_name,
        )


def downgrade() -> None:
    for previous_name, contract_name in reversed(_RENAMES):
        op.alter_column(
            "ocr_regions",
            contract_name,
            new_column_name=previous_name,
        )
