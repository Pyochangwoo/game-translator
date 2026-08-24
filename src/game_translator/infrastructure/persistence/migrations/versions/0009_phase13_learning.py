"""Create Phase 13 session, translation, learning, event, and metric tables."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_phase13_learning"
down_revision: str | None = "0008_phase12b_auto_translation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "sessions",
        sa.Column("id", sa.String(length=128), nullable=False),
        sa.Column("game_id", sa.String(length=36), nullable=True),
        sa.Column("game_profile_id", sa.String(length=36), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["game_id"],
            ["games.id"],
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["game_profile_id"],
            ["game_profiles.id"],
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_sessions_profile", "sessions", ["game_profile_id"])
    op.create_index("ix_sessions_started", "sessions", ["started_at"])

    op.create_table(
        "translation_requests",
        sa.Column("id", sa.String(length=128), nullable=False),
        sa.Column("session_id", sa.String(length=128), nullable=False),
        sa.Column("capture_group_id", sa.String(length=128), nullable=False),
        sa.Column("request_type", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=256), nullable=False),
        sa.Column("context_hash", sa.String(length=64), nullable=True),
        sa.Column("prompt_version", sa.String(length=64), nullable=False),
        sa.Column("schema_version", sa.String(length=64), nullable=False),
        sa.Column("glossary_id", sa.String(length=128), nullable=True),
        sa.Column("glossary_version", sa.Integer(), nullable=True),
        sa.Column("glossary_normalization_version", sa.String(length=64), nullable=True),
        sa.Column("glossary_selection_fingerprint", sa.String(length=64), nullable=True),
        sa.Column("requested_text_source", sa.String(length=32), nullable=True),
        sa.Column("resolved_text_source", sa.String(length=32), nullable=True),
        sa.Column("text_source_fallback_used", sa.Boolean(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("error_code", sa.String(length=128), nullable=True),
        sa.CheckConstraint(
            "request_type IN ('FAST', 'STRUCTURED_STAGE_1', 'STRUCTURED_STAGE_2')",
            name="ck_translation_requests_type",
        ),
        sa.CheckConstraint(
            "status IN ('SUCCEEDED', 'FAILED', 'CANCELLED', 'STALE')",
            name="ck_translation_requests_status",
        ),
        sa.CheckConstraint(
            "requested_text_source IS NULL OR requested_text_source IN "
            "('SCREEN_OCR', 'MELONDS_GDB')",
            name="ck_translation_requests_requested_source",
        ),
        sa.CheckConstraint(
            "resolved_text_source IS NULL OR resolved_text_source IN "
            "('SCREEN_OCR', 'MELONDS_GDB')",
            name="ck_translation_requests_resolved_source",
        ),
        sa.CheckConstraint(
            "text_source_fallback_used IN (0, 1)",
            name="ck_translation_requests_fallback",
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["sessions.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_translation_requests_session",
        "translation_requests",
        ["session_id", "completed_at"],
    )
    op.create_index(
        "ix_translation_requests_capture_group",
        "translation_requests",
        ["capture_group_id"],
    )

    op.create_table(
        "sentences",
        sa.Column("id", sa.String(length=128), nullable=False),
        sa.Column("translation_request_id", sa.String(length=128), nullable=False),
        sa.Column("region_id", sa.String(length=36), nullable=True),
        sa.Column("source_text", sa.Text(), nullable=False),
        sa.Column("normalized_text", sa.Text(), nullable=False),
        sa.Column("translation", sa.Text(), nullable=False),
        sa.Column("sentence_hash", sa.String(length=64), nullable=False),
        sa.Column("context_hash", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "length(trim(source_text)) > 0 AND length(trim(translation)) > 0",
            name="ck_sentences_text",
        ),
        sa.CheckConstraint(
            "length(sentence_hash) = 64",
            name="ck_sentences_hash",
        ),
        sa.ForeignKeyConstraint(
            ["translation_request_id"],
            ["translation_requests.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["region_id"],
            ["ocr_regions.id"],
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "translation_request_id",
            name="uq_sentences_translation_request",
        ),
    )
    op.create_index("ix_sentences_region", "sentences", ["region_id"])
    op.create_index("ix_sentences_hash", "sentences", ["sentence_hash"])

    op.create_table(
        "learning_items",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("normalized_text", sa.String(length=300), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "kind IN ('word', 'expression')",
            name="ck_learning_items_kind",
        ),
        sa.CheckConstraint(
            "length(trim(normalized_text)) > 0",
            name="ck_learning_items_text",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "kind",
            "normalized_text",
            name="uq_learning_items_identity",
        ),
    )

    op.create_table(
        "sentence_learning_items",
        sa.Column("id", sa.String(length=128), nullable=False),
        sa.Column("sentence_id", sa.String(length=128), nullable=False),
        sa.Column("learning_item_id", sa.String(length=36), nullable=False),
        sa.Column("surface_text", sa.String(length=300), nullable=False),
        sa.Column("meaning_in_context", sa.Text(), nullable=False),
        sa.Column("explanation_in_context", sa.Text(), nullable=True),
        sa.Column("display_order", sa.Integer(), nullable=False),
        sa.Column("detail_status", sa.String(length=32), nullable=False),
        sa.CheckConstraint(
            "length(trim(surface_text)) > 0 AND length(trim(meaning_in_context)) > 0",
            name="ck_sentence_learning_items_text",
        ),
        sa.CheckConstraint(
            "display_order >= 0",
            name="ck_sentence_learning_items_order",
        ),
        sa.CheckConstraint(
            "detail_status IN ('PENDING', 'COMPLETE', 'RELATED')",
            name="ck_sentence_learning_items_detail_status",
        ),
        sa.ForeignKeyConstraint(
            ["sentence_id"],
            ["sentences.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["learning_item_id"],
            ["learning_items.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "sentence_id",
            "learning_item_id",
            name="uq_sentence_learning_items_identity",
        ),
        sa.UniqueConstraint(
            "sentence_id",
            "display_order",
            name="uq_sentence_learning_items_order",
        ),
    )
    op.create_index(
        "ix_sentence_learning_items_sentence",
        "sentence_learning_items",
        ["sentence_id"],
    )

    op.create_table(
        "learning_item_relations",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("source_learning_item_id", sa.String(length=36), nullable=False),
        sa.Column("related_learning_item_id", sa.String(length=36), nullable=False),
        sa.Column("relation_type", sa.String(length=64), nullable=False),
        sa.Column("meaning_in_context", sa.Text(), nullable=False),
        sa.Column("difference", sa.Text(), nullable=False),
        sa.Column("source_sentence_id", sa.String(length=128), nullable=False),
        sa.Column("generated_by", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "relation_type IN ('NEAR_SYNONYM', 'ALTERNATIVE_EXPRESSION')",
            name="ck_learning_item_relations_type",
        ),
        sa.CheckConstraint(
            "generated_by = 'AI_STAGE_2'",
            name="ck_learning_item_relations_generated_by",
        ),
        sa.CheckConstraint(
            "source_learning_item_id <> related_learning_item_id",
            name="ck_learning_item_relations_distinct",
        ),
        sa.ForeignKeyConstraint(
            ["source_learning_item_id"],
            ["learning_items.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["related_learning_item_id"],
            ["learning_items.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["source_sentence_id"],
            ["sentences.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "source_learning_item_id",
            "related_learning_item_id",
            "relation_type",
            "source_sentence_id",
            name="uq_learning_item_relations_context",
        ),
    )
    op.create_index(
        "ix_learning_item_relations_sentence",
        "learning_item_relations",
        ["source_sentence_id"],
    )

    op.create_table(
        "learning_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("event_order", sa.Integer(), nullable=False),
        sa.Column("sentence_learning_item_id", sa.String(length=128), nullable=True),
        sa.Column("sentence_id", sa.String(length=128), nullable=True),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "event_order > 0",
            name="ck_learning_events_order",
        ),
        sa.CheckConstraint(
            "event_type IN ('ENCOUNTERED', 'DISCOVERED_RELATED', "
            "'MARKED_UNKNOWN', 'UNMARKED', 'SENTENCE_DIFFICULT', "
            "'DETAIL_GENERATED')",
            name="ck_learning_events_type",
        ),
        sa.CheckConstraint(
            "(sentence_learning_item_id IS NOT NULL AND sentence_id IS NULL) OR "
            "(sentence_learning_item_id IS NULL AND sentence_id IS NOT NULL)",
            name="ck_learning_events_target",
        ),
        sa.ForeignKeyConstraint(
            ["sentence_learning_item_id"],
            ["sentence_learning_items.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["sentence_id"],
            ["sentences.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("event_order", name="uq_learning_events_order"),
    )
    op.create_index(
        "ix_learning_events_item_order",
        "learning_events",
        ["sentence_learning_item_id", "event_order"],
    )
    op.create_index(
        "ix_learning_events_sentence_order",
        "learning_events",
        ["sentence_id", "event_order"],
    )

    op.create_table(
        "performance_metrics",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("translation_request_id", sa.String(length=128), nullable=False),
        sa.Column("hotkey_ms", sa.Float(), nullable=True),
        sa.Column("text_source_ms", sa.Float(), nullable=False),
        sa.Column("capture_ms", sa.Float(), nullable=False),
        sa.Column("crop_ms", sa.Float(), nullable=False),
        sa.Column("preprocess_ms", sa.Float(), nullable=False),
        sa.Column("ocr_ms", sa.Float(), nullable=False),
        sa.Column("model_load_ms", sa.Float(), nullable=False),
        sa.Column("glossary_ms", sa.Float(), nullable=False),
        sa.Column("context_build_ms", sa.Float(), nullable=True),
        sa.Column("queue_wait_ms", sa.Float(), nullable=True),
        sa.Column("prompt_eval_ms", sa.Float(), nullable=True),
        sa.Column("stage1_first_token_ms", sa.Float(), nullable=True),
        sa.Column("stage1_first_preview_ms", sa.Float(), nullable=True),
        sa.Column("generated_tokens", sa.Integer(), nullable=True),
        sa.Column("tokens_per_second", sa.Float(), nullable=True),
        sa.Column("stage1_ai_ms", sa.Float(), nullable=False),
        sa.Column("stage2_ai_ms", sa.Float(), nullable=True),
        sa.Column("validation_ms", sa.Float(), nullable=False),
        sa.Column("overlay_ms", sa.Float(), nullable=True),
        sa.Column("total_stage1_ms", sa.Float(), nullable=False),
        sa.Column("cache_hit", sa.Boolean(), nullable=False),
        sa.Column("vram_used_mb", sa.Float(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "text_source_ms >= 0 AND capture_ms >= 0 AND crop_ms >= 0 AND "
            "preprocess_ms >= 0 AND ocr_ms >= 0 AND model_load_ms >= 0 AND "
            "glossary_ms >= 0 AND stage1_ai_ms >= 0 AND validation_ms >= 0 AND "
            "total_stage1_ms >= 0",
            name="ck_performance_metrics_non_negative",
        ),
        sa.CheckConstraint("cache_hit IN (0, 1)", name="ck_performance_metrics_cache"),
        sa.ForeignKeyConstraint(
            ["translation_request_id"],
            ["translation_requests.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "translation_request_id",
            name="uq_performance_metrics_request",
        ),
    )


def downgrade() -> None:
    op.drop_table("performance_metrics")
    op.drop_index("ix_learning_events_sentence_order", table_name="learning_events")
    op.drop_index("ix_learning_events_item_order", table_name="learning_events")
    op.drop_table("learning_events")
    op.drop_index(
        "ix_learning_item_relations_sentence",
        table_name="learning_item_relations",
    )
    op.drop_table("learning_item_relations")
    op.drop_index(
        "ix_sentence_learning_items_sentence",
        table_name="sentence_learning_items",
    )
    op.drop_table("sentence_learning_items")
    op.drop_table("learning_items")
    op.drop_index("ix_sentences_hash", table_name="sentences")
    op.drop_index("ix_sentences_region", table_name="sentences")
    op.drop_table("sentences")
    op.drop_index(
        "ix_translation_requests_capture_group",
        table_name="translation_requests",
    )
    op.drop_index(
        "ix_translation_requests_session",
        table_name="translation_requests",
    )
    op.drop_table("translation_requests")
    op.drop_index("ix_sessions_started", table_name="sessions")
    op.drop_index("ix_sessions_profile", table_name="sessions")
    op.drop_table("sessions")
