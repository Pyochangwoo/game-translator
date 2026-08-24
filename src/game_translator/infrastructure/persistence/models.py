from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class AppMetadata(Base):
    __tablename__ = "app_metadata"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)


class GameRecord(Base):
    __tablename__ = "games"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class GameProfileRecord(Base):
    __tablename__ = "game_profiles"
    __table_args__ = (
        ForeignKeyConstraint(
            ["default_region_id", "id"],
            ["ocr_regions.id", "ocr_regions.game_profile_id"],
            name="fk_game_profiles_default_region",
            deferrable=True,
            initially="DEFERRED",
            use_alter=True,
        ),
        CheckConstraint("length(trim(name)) > 0", name="ck_game_profiles_name"),
        CheckConstraint(
            "length(trim(process_name)) > 0",
            name="ck_game_profiles_process_name",
        ),
        CheckConstraint(
            "length(trim(window_class)) > 0",
            name="ck_game_profiles_window_class",
        ),
        CheckConstraint(
            "length(trim(title_pattern)) > 0",
            name="ck_game_profiles_title_pattern",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    game_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("games.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    process_name: Mapped[str] = mapped_column(String(1024), nullable=False)
    window_class: Mapped[str] = mapped_column(String(1024), nullable=False)
    title_pattern: Mapped[str] = mapped_column(String(1024), nullable=False)
    default_region_id: Mapped[str] = mapped_column(String(36), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class OcrRegionRecord(Base):
    __tablename__ = "ocr_regions"
    __table_args__ = (
        UniqueConstraint("id", "game_profile_id", name="uq_ocr_regions_profile"),
        CheckConstraint("length(trim(name)) > 0", name="ck_ocr_regions_name"),
        CheckConstraint(
            "type IN ('DIALOGUE', 'CHOICE', 'BATTLE', "
            "'DESCRIPTION', 'MENU', 'CUSTOM')",
            name="ck_ocr_regions_type",
        ),
        CheckConstraint("normalized_x >= 0 AND normalized_x <= 1", name="ck_ocr_regions_x"),
        CheckConstraint("normalized_y >= 0 AND normalized_y <= 1", name="ck_ocr_regions_y"),
        CheckConstraint(
            "normalized_width > 0 AND normalized_width <= 1",
            name="ck_ocr_regions_width",
        ),
        CheckConstraint(
            "normalized_height > 0 AND normalized_height <= 1",
            name="ck_ocr_regions_height",
        ),
        CheckConstraint(
            "normalized_x + normalized_width <= 1",
            name="ck_ocr_regions_right",
        ),
        CheckConstraint(
            "normalized_y + normalized_height <= 1",
            name="ck_ocr_regions_bottom",
        ),
        CheckConstraint("enabled IN (0, 1)", name="ck_ocr_regions_enabled"),
        CheckConstraint(
            "is_additional_target IN (0, 1)",
            name="ck_ocr_regions_additional",
        ),
        CheckConstraint("context_enabled IN (0, 1)", name="ck_ocr_regions_context"),
        CheckConstraint(
            "ocr_model IN ('PP-OCRv6-small', 'PP-OCRv6-tiny')",
            name="ck_ocr_regions_model",
        ),
        CheckConstraint(
            "ocr_confidence_threshold >= 0 AND ocr_confidence_threshold <= 1",
            name="ck_ocr_regions_confidence",
        ),
        CheckConstraint(
            "ocr_scale >= 0.25 AND ocr_scale <= 8",
            name="ck_ocr_regions_scale",
        ),
        CheckConstraint(
            "ocr_grayscale IN (0, 1)",
            name="ck_ocr_regions_grayscale",
        ),
        CheckConstraint(
            "ocr_contrast >= 0.1 AND ocr_contrast <= 4",
            name="ck_ocr_regions_contrast",
        ),
        CheckConstraint(
            "ocr_threshold IS NULL OR "
            "(ocr_threshold >= 0 AND ocr_threshold <= 255)",
            name="ck_ocr_regions_threshold",
        ),
        CheckConstraint(
            "ocr_sharpen >= 0 AND ocr_sharpen <= 5",
            name="ck_ocr_regions_sharpen",
        ),
        CheckConstraint("display_order >= 0", name="ck_ocr_regions_display_order"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    game_profile_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey(
            "game_profiles.id",
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    region_type: Mapped[str] = mapped_column("type", String(32), nullable=False)
    normalized_x: Mapped[float] = mapped_column(Float, nullable=False)
    normalized_y: Mapped[float] = mapped_column(Float, nullable=False)
    normalized_width: Mapped[float] = mapped_column(Float, nullable=False)
    normalized_height: Mapped[float] = mapped_column(Float, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    is_additional_target: Mapped[bool] = mapped_column(Boolean, nullable=False)
    ocr_model: Mapped[str] = mapped_column(String(32), nullable=False)
    confidence_threshold: Mapped[float] = mapped_column(
        "ocr_confidence_threshold",
        Float,
        nullable=False,
    )
    preprocess_scale: Mapped[float] = mapped_column(
        "ocr_scale",
        Float,
        nullable=False,
    )
    preprocess_grayscale: Mapped[bool] = mapped_column(
        "ocr_grayscale",
        Boolean,
        nullable=False,
    )
    preprocess_contrast: Mapped[float] = mapped_column(
        "ocr_contrast",
        Float,
        nullable=False,
    )
    preprocess_threshold: Mapped[int | None] = mapped_column(
        "ocr_threshold",
        Integer,
        nullable=True,
    )
    preprocess_sharpen: Mapped[float] = mapped_column(
        "ocr_sharpen",
        Float,
        nullable=False,
    )
    context_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    overlay_anchor: Mapped[str] = mapped_column(String(64), nullable=False)
    display_order: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AutoTranslationSettingsRecord(Base):
    __tablename__ = "auto_translation_settings"
    __table_args__ = (
        CheckConstraint("enabled IN (0, 1)", name="ck_auto_translation_enabled"),
        CheckConstraint(
            "poll_interval_ms BETWEEN 100 AND 1000",
            name="ck_auto_translation_poll_interval",
        ),
        CheckConstraint(
            "stability_ms BETWEEN 150 AND 2000",
            name="ck_auto_translation_stability",
        ),
        CheckConstraint(
            "max_ocr_interval_ms BETWEEN 250 AND 5000",
            name="ck_auto_translation_max_ocr_interval",
        ),
        CheckConstraint(
            "max_ocr_interval_ms >= poll_interval_ms",
            name="ck_auto_translation_interval_order",
        ),
    )

    game_profile_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("game_profiles.id", ondelete="CASCADE"),
        primary_key=True,
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    poll_interval_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    stability_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    max_ocr_interval_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ProfileTextSourceRecord(Base):
    __tablename__ = "profile_text_sources"
    __table_args__ = (
        CheckConstraint(
            "kind = 'MELONDS_GDB'",
            name="ck_profile_text_sources_kind",
        ),
        CheckConstraint(
            "arm9_port >= 1 AND arm9_port <= 65535",
            name="ck_profile_text_sources_arm9_port",
        ),
        CheckConstraint(
            "arm7_port >= 1 AND arm7_port <= 65535",
            name="ck_profile_text_sources_arm7_port",
        ),
        CheckConstraint(
            "arm9_port <> arm7_port",
            name="ck_profile_text_sources_distinct_ports",
        ),
        CheckConstraint(
            "timeout_ms >= 10 AND timeout_ms <= 5000",
            name="ck_profile_text_sources_timeout",
        ),
        CheckConstraint(
            "length(expected_game_identity) = 4 "
            "AND expected_game_identity NOT GLOB '*[^A-Z0-9]*'",
            name="ck_profile_text_sources_identity",
        ),
    )

    game_profile_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("game_profiles.id", ondelete="CASCADE"),
        primary_key=True,
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    arm9_port: Mapped[int] = mapped_column(Integer, nullable=False)
    arm7_port: Mapped[int] = mapped_column(Integer, nullable=False)
    timeout_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    expected_game_identity: Mapped[str] = mapped_column(
        String(4),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class RegionTextSourceRecord(Base):
    __tablename__ = "region_text_sources"
    __table_args__ = (
        CheckConstraint(
            "kind = 'MELONDS_GDB'",
            name="ck_region_text_sources_kind",
        ),
        CheckConstraint(
            "cpu IN ('ARM9', 'ARM7')",
            name="ck_region_text_sources_cpu",
        ),
        CheckConstraint(
            "address >= 33554432 AND address <= 50331647",
            name="ck_region_text_sources_address",
        ),
        CheckConstraint(
            "length(pointer_offsets) BETWEEN 2 AND 128",
            name="ck_region_text_sources_pointer_offsets",
        ),
        CheckConstraint(
            "max_bytes >= 1 AND max_bytes <= 512",
            name="ck_region_text_sources_max_bytes",
        ),
        CheckConstraint(
            "decoder_id IN ('ascii-nul', 'utf8-nul', 'utf16le-nul')",
            name="ck_region_text_sources_decoder",
        ),
        CheckConstraint(
            "length(terminator) BETWEEN 1 AND 8",
            name="ck_region_text_sources_terminator",
        ),
        CheckConstraint(
            "fallback_to_ocr IN (0, 1)",
            name="ck_region_text_sources_fallback",
        ),
    )

    region_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("ocr_regions.id", ondelete="CASCADE"),
        primary_key=True,
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    cpu: Mapped[str] = mapped_column(String(8), nullable=False)
    address: Mapped[int] = mapped_column(Integer, nullable=False)
    pointer_offsets_json: Mapped[str] = mapped_column(
        "pointer_offsets",
        String(128),
        nullable=False,
    )
    max_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    decoder_id: Mapped[str] = mapped_column(String(32), nullable=False)
    terminator: Mapped[bytes] = mapped_column(LargeBinary(8), nullable=False)
    fallback_to_ocr: Mapped[bool] = mapped_column(Boolean, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class HotkeyBindingRecord(Base):
    __tablename__ = "hotkey_bindings"
    __table_args__ = (
        ForeignKeyConstraint(
            ["region_id", "game_profile_id"],
            ["ocr_regions.id", "ocr_regions.game_profile_id"],
            name="fk_hotkey_bindings_region_profile",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "action IN ('TRANSLATE_DEFAULT', "
            "'TRANSLATE_DEFAULT_AND_ADDITIONAL', 'TRANSLATE_ALL_ENABLED', "
            "'OPEN_REGION_SELECTOR', 'RESET_CONTEXT', 'TOGGLE_OVERLAY', "
            "'TOGGLE_OVERLAY_INTERACTION', 'TOGGLE_OVERLAY_EDITING', "
            "'SHOW_SHORTCUT_HELP', "
            "'TRANSLATE_REGION')",
            name="ck_hotkey_bindings_action",
        ),
        CheckConstraint(
            "length(key) > 0 AND length(key) <= 32 AND key = upper(key)",
            name="ck_hotkey_bindings_key",
        ),
        CheckConstraint("ctrl IN (0, 1)", name="ck_hotkey_bindings_ctrl"),
        CheckConstraint("alt IN (0, 1)", name="ck_hotkey_bindings_alt"),
        CheckConstraint("shift IN (0, 1)", name="ck_hotkey_bindings_shift"),
        CheckConstraint("win IN (0, 1)", name="ck_hotkey_bindings_win"),
        CheckConstraint("enabled IN (0, 1)", name="ck_hotkey_bindings_enabled"),
        CheckConstraint(
            "(action = 'TRANSLATE_REGION' AND game_profile_id IS NOT NULL "
            "AND region_id IS NOT NULL) OR "
            "(action <> 'TRANSLATE_REGION' AND region_id IS NULL)",
            name="ck_hotkey_bindings_region_action",
        ),
        Index(
            "uq_hotkey_global_action",
            "action",
            unique=True,
            sqlite_where=text("game_profile_id IS NULL"),
        ),
        Index(
            "uq_hotkey_profile_action",
            "game_profile_id",
            "action",
            unique=True,
            sqlite_where=text(
                "game_profile_id IS NOT NULL AND action <> 'TRANSLATE_REGION'"
            ),
        ),
        Index(
            "uq_hotkey_profile_region_action",
            "game_profile_id",
            "action",
            "region_id",
            unique=True,
            sqlite_where=text("action = 'TRANSLATE_REGION'"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    game_profile_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("game_profiles.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    region_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    key: Mapped[str] = mapped_column(String(32), nullable=False)
    ctrl: Mapped[bool] = mapped_column(Boolean, nullable=False)
    alt: Mapped[bool] = mapped_column(Boolean, nullable=False)
    shift: Mapped[bool] = mapped_column(Boolean, nullable=False)
    win: Mapped[bool] = mapped_column(Boolean, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)


class OverlaySettingsRecord(Base):
    __tablename__ = "overlay_settings"
    __table_args__ = (
        CheckConstraint(
            "overlay_type IN ('TRANSLATION')",
            name="ck_overlay_settings_type",
        ),
        CheckConstraint(
            "activation_mode IN ('HIDDEN', 'VISIBLE', 'INTERACTIVE', "
            "'EDITING', 'DISABLED')",
            name="ck_overlay_settings_activation_mode",
        ),
        CheckConstraint(
            "enabled IN (0, 1)",
            name="ck_overlay_settings_enabled",
        ),
        CheckConstraint(
            "locked IN (0, 1)",
            name="ck_overlay_settings_locked",
        ),
        CheckConstraint(
            "x >= 0 AND x <= 1 AND y >= 0 AND y <= 1 AND "
            "width > 0 AND width <= 1 AND height > 0 AND height <= 1 AND "
            "x + width <= 1 AND y + height <= 1",
            name="ck_overlay_settings_normalized_rect",
        ),
        CheckConstraint(
            "opacity >= 0.1 AND opacity <= 1.0",
            name="ck_overlay_settings_opacity",
        ),
        CheckConstraint(
            "(enabled = 0 AND activation_mode = 'DISABLED') OR "
            "(enabled = 1 AND activation_mode <> 'DISABLED')",
            name="ck_overlay_settings_enabled_mode",
        ),
        UniqueConstraint(
            "game_profile_id",
            "overlay_type",
            name="uq_overlay_settings_profile_type",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    game_profile_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("game_profiles.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    overlay_type: Mapped[str] = mapped_column(String(32), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    activation_mode: Mapped[str] = mapped_column(String(32), nullable=False)
    x: Mapped[float] = mapped_column(Float, nullable=False)
    y: Mapped[float] = mapped_column(Float, nullable=False)
    width: Mapped[float] = mapped_column(Float, nullable=False)
    height: Mapped[float] = mapped_column(Float, nullable=False)
    opacity: Mapped[float] = mapped_column(Float, nullable=False)
    locked: Mapped[bool] = mapped_column(Boolean, nullable=False)


class ContextSettingsRecord(Base):
    __tablename__ = "context_settings"
    __table_args__ = (
        CheckConstraint(
            "enabled IN (0, 1)",
            name="ck_context_settings_enabled",
        ),
        CheckConstraint(
            "previous_sentence_count >= 0 AND previous_sentence_count <= 10",
            name="ck_context_settings_previous_sentence_count",
        ),
        CheckConstraint(
            "token_budget >= 1 AND token_budget <= 1200",
            name="ck_context_settings_token_budget",
        ),
        CheckConstraint(
            "include_previous_translation IN (0, 1)",
            name="ck_context_settings_include_previous_translation",
        ),
        CheckConstraint(
            "inactivity_reset_minutes = 0 OR "
            "(inactivity_reset_minutes >= 1 AND inactivity_reset_minutes <= 1440)",
            name="ck_context_settings_inactivity_reset_minutes",
        ),
        UniqueConstraint(
            "game_profile_id",
            name="uq_context_settings_game_profile_id",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    game_profile_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("game_profiles.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    previous_sentence_count: Mapped[int] = mapped_column(Integer, nullable=False)
    token_budget: Mapped[int] = mapped_column(Integer, nullable=False)
    include_previous_translation: Mapped[bool] = mapped_column(Boolean, nullable=False)
    inactivity_reset_minutes: Mapped[int] = mapped_column(Integer, nullable=False)


class AiProfileRecord(Base):
    __tablename__ = "ai_profiles"
    __table_args__ = (
        CheckConstraint("stage IN ('FAST', 'DETAIL')", name="ck_ai_profiles_stage"),
        CheckConstraint(
            "provider IN ('OPENAI_COMPATIBLE', 'LOCAL_BUNDLED')",
            name="ck_ai_profiles_provider",
        ),
        CheckConstraint(
            "timeout_ms BETWEEN 100 AND 600000",
            name="ck_ai_profiles_timeout",
        ),
        CheckConstraint(
            "max_new_tokens BETWEEN 1 AND 8192",
            name="ck_ai_profiles_max_new_tokens",
        ),
        CheckConstraint(
            "temperature >= 0 AND temperature <= 2",
            name="ck_ai_profiles_temperature",
        ),
        CheckConstraint(
            "token_limit_field IN ('max_completion_tokens', 'max_tokens')",
            name="ck_ai_profiles_token_limit_field",
        ),
        CheckConstraint("enabled IN (0, 1)", name="ck_ai_profiles_enabled"),
        UniqueConstraint(
            "owner_game_profile_id",
            "stage",
            name="uq_ai_profiles_owner_stage",
        ),
        UniqueConstraint("credential_id", name="uq_ai_profiles_credential_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_game_profile_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("game_profiles.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    stage: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    base_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    model: Mapped[str] = mapped_column(String(256), nullable=False)
    timeout_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    max_new_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    temperature: Mapped[float] = mapped_column(Float, nullable=False)
    token_limit_field: Mapped[str] = mapped_column(String(32), nullable=False)
    credential_id: Mapped[str] = mapped_column(String(256), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PromptProfileRecord(Base):
    __tablename__ = "prompt_profiles"
    __table_args__ = (
        CheckConstraint("version >= 1", name="ck_prompt_profiles_version"),
        UniqueConstraint(
            "owner_game_profile_id",
            name="uq_prompt_profiles_owner_game_profile_id",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_game_profile_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("game_profiles.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    stage1_custom_prompt: Mapped[str] = mapped_column(Text, nullable=False)
    stage2_custom_prompt: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ProfileTranslationSettingsRecord(Base):
    __tablename__ = "profile_translation_settings"
    __table_args__ = (
        CheckConstraint(
            "fast_ai_profile_id <> detail_ai_profile_id",
            name="ck_profile_translation_settings_distinct_ai",
        ),
        UniqueConstraint(
            "fast_ai_profile_id",
            name="uq_profile_translation_settings_fast_ai",
        ),
        UniqueConstraint(
            "detail_ai_profile_id",
            name="uq_profile_translation_settings_detail_ai",
        ),
        UniqueConstraint(
            "prompt_profile_id",
            name="uq_profile_translation_settings_prompt",
        ),
    )

    game_profile_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("game_profiles.id", ondelete="CASCADE"),
        primary_key=True,
    )
    fast_ai_profile_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("ai_profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )
    detail_ai_profile_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("ai_profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )
    prompt_profile_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("prompt_profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class GlossaryRecord(Base):
    __tablename__ = "glossaries"
    __table_args__ = (
        CheckConstraint("version >= 1", name="ck_glossaries_version"),
        UniqueConstraint(
            "game_profile_id",
            name="uq_glossaries_game_profile_id",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    game_profile_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("game_profiles.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    normalization_version: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class GlossaryEntryRecord(Base):
    __tablename__ = "glossary_entries"
    __table_args__ = (
        CheckConstraint(
            "entry_type IN ('PROPER_NOUN', 'CHARACTER', 'LOCATION', 'ITEM', "
            "'MOVE', 'TERM', 'OTHER')",
            name="ck_glossary_entries_type",
        ),
        CheckConstraint(
            "case_sensitive IN (0, 1)",
            name="ck_glossary_entries_case_sensitive",
        ),
        CheckConstraint("enabled IN (0, 1)", name="ck_glossary_entries_enabled"),
        CheckConstraint(
            "review_status IN ('APPROVED', 'PENDING')",
            name="ck_glossary_entries_review_status",
        ),
        CheckConstraint(
            "review_status = 'APPROVED' OR enabled = 0",
            name="ck_glossary_entries_pending_disabled",
        ),
        CheckConstraint(
            "distribution_scope IN ('LOCAL_ONLY', 'REDISTRIBUTABLE')",
            name="ck_glossary_entries_distribution_scope",
        ),
        UniqueConstraint(
            "glossary_id",
            "normalized_source",
            name="uq_glossary_entries_normalized_source",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    glossary_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("glossaries.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    source: Mapped[str] = mapped_column(String(300), nullable=False)
    normalized_source: Mapped[str] = mapped_column(String(300), nullable=False)
    target: Mapped[str] = mapped_column(String(300), nullable=False)
    entry_type: Mapped[str] = mapped_column(String(32), nullable=False)
    case_sensitive: Mapped[bool] = mapped_column(Boolean, nullable=False)
    priority: Mapped[int] = mapped_column(Integer, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    notes: Mapped[str] = mapped_column(String(1000), nullable=False)
    review_status: Mapped[str] = mapped_column(String(16), nullable=False)
    distribution_scope: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class TranslationSessionRecord(Base):
    __tablename__ = "sessions"
    __table_args__ = (
        Index("ix_sessions_profile", "game_profile_id"),
        Index("ix_sessions_started", "started_at"),
    )

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    game_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("games.id", ondelete="SET NULL"),
        nullable=True,
    )
    game_profile_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("game_profiles.id", ondelete="SET NULL"),
        nullable=True,
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class TranslationRequestRecord(Base):
    __tablename__ = "translation_requests"
    __table_args__ = (
        CheckConstraint(
            "request_type IN ('FAST', 'STRUCTURED_STAGE_1', 'STRUCTURED_STAGE_2')",
            name="ck_translation_requests_type",
        ),
        CheckConstraint(
            "status IN ('SUCCEEDED', 'FAILED', 'CANCELLED', 'STALE')",
            name="ck_translation_requests_status",
        ),
        CheckConstraint(
            "requested_text_source IS NULL OR requested_text_source IN "
            "('SCREEN_OCR', 'MELONDS_GDB')",
            name="ck_translation_requests_requested_source",
        ),
        CheckConstraint(
            "resolved_text_source IS NULL OR resolved_text_source IN "
            "('SCREEN_OCR', 'MELONDS_GDB')",
            name="ck_translation_requests_resolved_source",
        ),
        CheckConstraint(
            "text_source_fallback_used IN (0, 1)",
            name="ck_translation_requests_fallback",
        ),
        Index("ix_translation_requests_session", "session_id", "completed_at"),
        Index("ix_translation_requests_capture_group", "capture_group_id"),
    )

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("sessions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    capture_group_id: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
    )
    request_type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(256), nullable=False)
    context_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    prompt_version: Mapped[str] = mapped_column(String(64), nullable=False)
    schema_version: Mapped[str] = mapped_column(String(64), nullable=False)
    glossary_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    glossary_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    glossary_normalization_version: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )
    glossary_selection_fingerprint: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )
    requested_text_source: Mapped[str | None] = mapped_column(
        String(32),
        nullable=True,
    )
    resolved_text_source: Mapped[str | None] = mapped_column(
        String(32),
        nullable=True,
    )
    text_source_fallback_used: Mapped[bool] = mapped_column(Boolean, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)


class SentenceRecord(Base):
    __tablename__ = "sentences"
    __table_args__ = (
        CheckConstraint(
            "length(trim(source_text)) > 0 AND length(trim(translation)) > 0",
            name="ck_sentences_text",
        ),
        CheckConstraint("length(sentence_hash) = 64", name="ck_sentences_hash"),
        UniqueConstraint(
            "translation_request_id",
            name="uq_sentences_translation_request",
        ),
        Index("ix_sentences_region", "region_id"),
        Index("ix_sentences_hash", "sentence_hash"),
    )

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    translation_request_id: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("translation_requests.id", ondelete="RESTRICT"),
        nullable=False,
    )
    region_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("ocr_regions.id", ondelete="SET NULL"),
        nullable=True,
    )
    source_text: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_text: Mapped[str] = mapped_column(Text, nullable=False)
    translation: Mapped[str] = mapped_column(Text, nullable=False)
    sentence_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    context_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class LearningItemRecord(Base):
    __tablename__ = "learning_items"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('word', 'expression')",
            name="ck_learning_items_kind",
        ),
        CheckConstraint(
            "length(trim(normalized_text)) > 0",
            name="ck_learning_items_text",
        ),
        UniqueConstraint(
            "kind",
            "normalized_text",
            name="uq_learning_items_identity",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    normalized_text: Mapped[str] = mapped_column(String(300), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SentenceLearningItemRecord(Base):
    __tablename__ = "sentence_learning_items"
    __table_args__ = (
        CheckConstraint(
            "length(trim(surface_text)) > 0 AND "
            "length(trim(meaning_in_context)) > 0",
            name="ck_sentence_learning_items_text",
        ),
        CheckConstraint(
            "display_order >= 0",
            name="ck_sentence_learning_items_order",
        ),
        CheckConstraint(
            "detail_status IN ('PENDING', 'COMPLETE', 'RELATED')",
            name="ck_sentence_learning_items_detail_status",
        ),
        UniqueConstraint(
            "sentence_id",
            "learning_item_id",
            name="uq_sentence_learning_items_identity",
        ),
        UniqueConstraint(
            "sentence_id",
            "display_order",
            name="uq_sentence_learning_items_order",
        ),
        Index("ix_sentence_learning_items_sentence", "sentence_id"),
    )

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    sentence_id: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("sentences.id", ondelete="RESTRICT"),
        nullable=False,
    )
    learning_item_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("learning_items.id", ondelete="RESTRICT"),
        nullable=False,
    )
    surface_text: Mapped[str] = mapped_column(String(300), nullable=False)
    meaning_in_context: Mapped[str] = mapped_column(Text, nullable=False)
    explanation_in_context: Mapped[str | None] = mapped_column(Text, nullable=True)
    display_order: Mapped[int] = mapped_column(Integer, nullable=False)
    detail_status: Mapped[str] = mapped_column(String(32), nullable=False)


class LearningItemRelationRecord(Base):
    __tablename__ = "learning_item_relations"
    __table_args__ = (
        CheckConstraint(
            "relation_type IN ('NEAR_SYNONYM', 'ALTERNATIVE_EXPRESSION')",
            name="ck_learning_item_relations_type",
        ),
        CheckConstraint(
            "generated_by = 'AI_STAGE_2'",
            name="ck_learning_item_relations_generated_by",
        ),
        CheckConstraint(
            "source_learning_item_id <> related_learning_item_id",
            name="ck_learning_item_relations_distinct",
        ),
        UniqueConstraint(
            "source_learning_item_id",
            "related_learning_item_id",
            "relation_type",
            "source_sentence_id",
            name="uq_learning_item_relations_context",
        ),
        Index("ix_learning_item_relations_sentence", "source_sentence_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    source_learning_item_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("learning_items.id", ondelete="RESTRICT"),
        nullable=False,
    )
    related_learning_item_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("learning_items.id", ondelete="RESTRICT"),
        nullable=False,
    )
    relation_type: Mapped[str] = mapped_column(String(64), nullable=False)
    meaning_in_context: Mapped[str] = mapped_column(Text, nullable=False)
    difference: Mapped[str] = mapped_column(Text, nullable=False)
    source_sentence_id: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("sentences.id", ondelete="RESTRICT"),
        nullable=False,
    )
    generated_by: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class LearningEventRecord(Base):
    __tablename__ = "learning_events"
    __table_args__ = (
        CheckConstraint("event_order > 0", name="ck_learning_events_order"),
        CheckConstraint(
            "event_type IN ('ENCOUNTERED', 'DISCOVERED_RELATED', "
            "'MARKED_UNKNOWN', 'UNMARKED', 'SENTENCE_DIFFICULT', "
            "'DETAIL_GENERATED')",
            name="ck_learning_events_type",
        ),
        CheckConstraint(
            "(sentence_learning_item_id IS NOT NULL AND sentence_id IS NULL) OR "
            "(sentence_learning_item_id IS NULL AND sentence_id IS NOT NULL)",
            name="ck_learning_events_target",
        ),
        UniqueConstraint("event_order", name="uq_learning_events_order"),
        Index(
            "ix_learning_events_item_order",
            "sentence_learning_item_id",
            "event_order",
        ),
        Index(
            "ix_learning_events_sentence_order",
            "sentence_id",
            "event_order",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    event_order: Mapped[int] = mapped_column(Integer, nullable=False)
    sentence_learning_item_id: Mapped[str | None] = mapped_column(
        String(128),
        ForeignKey("sentence_learning_items.id", ondelete="RESTRICT"),
        nullable=True,
    )
    sentence_id: Mapped[str | None] = mapped_column(
        String(128),
        ForeignKey("sentences.id", ondelete="RESTRICT"),
        nullable=True,
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PerformanceMetricRecord(Base):
    __tablename__ = "performance_metrics"
    __table_args__ = (
        CheckConstraint(
            "text_source_ms >= 0 AND capture_ms >= 0 AND crop_ms >= 0 AND "
            "preprocess_ms >= 0 AND ocr_ms >= 0 AND model_load_ms >= 0 AND "
            "glossary_ms >= 0 AND stage1_ai_ms >= 0 AND validation_ms >= 0 AND "
            "total_stage1_ms >= 0",
            name="ck_performance_metrics_non_negative",
        ),
        CheckConstraint("cache_hit IN (0, 1)", name="ck_performance_metrics_cache"),
        UniqueConstraint(
            "translation_request_id",
            name="uq_performance_metrics_request",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    translation_request_id: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("translation_requests.id", ondelete="RESTRICT"),
        nullable=False,
    )
    hotkey_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    text_source_ms: Mapped[float] = mapped_column(Float, nullable=False)
    capture_ms: Mapped[float] = mapped_column(Float, nullable=False)
    crop_ms: Mapped[float] = mapped_column(Float, nullable=False)
    preprocess_ms: Mapped[float] = mapped_column(Float, nullable=False)
    ocr_ms: Mapped[float] = mapped_column(Float, nullable=False)
    model_load_ms: Mapped[float] = mapped_column(Float, nullable=False)
    glossary_ms: Mapped[float] = mapped_column(Float, nullable=False)
    context_build_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    queue_wait_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    prompt_eval_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    stage1_first_token_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    stage1_first_preview_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    generated_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tokens_per_second: Mapped[float | None] = mapped_column(Float, nullable=True)
    stage1_ai_ms: Mapped[float] = mapped_column(Float, nullable=False)
    stage2_ai_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    validation_ms: Mapped[float] = mapped_column(Float, nullable=False)
    overlay_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    total_stage1_ms: Mapped[float] = mapped_column(Float, nullable=False)
    cache_hit: Mapped[bool] = mapped_column(Boolean, nullable=False)
    vram_used_mb: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class TranslationCacheRecord(Base):
    __tablename__ = "translation_cache"
    __table_args__ = (
        CheckConstraint(
            "length(cache_key) = 64 AND cache_key NOT GLOB '*[^0-9a-f]*'",
            name="ck_translation_cache_key",
        ),
        CheckConstraint(
            "cache_kind IN ('FAST', 'DETAIL_STAGE_1', 'DETAIL_STAGE_2')",
            name="ck_translation_cache_kind",
        ),
        CheckConstraint(
            "length(trim(result_json)) > 0",
            name="ck_translation_cache_result",
        ),
        CheckConstraint("hit_count >= 0", name="ck_translation_cache_hit_count"),
        UniqueConstraint("cache_key", name="uq_translation_cache_key"),
        Index("ix_translation_cache_kind_last_used", "cache_kind", "last_used_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    cache_key: Mapped[str] = mapped_column(String(64), nullable=False)
    cache_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    result_json: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(256), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(64), nullable=False)
    schema_version: Mapped[str] = mapped_column(String(64), nullable=False)
    glossary_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    glossary_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_used_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    hit_count: Mapped[int] = mapped_column(Integer, nullable=False)
