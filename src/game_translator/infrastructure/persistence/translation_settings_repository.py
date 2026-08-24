from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session

from game_translator.application.translation_settings import (
    TranslationSettingsDefaults,
)
from game_translator.domain.glossary import (
    GLOSSARY_NORMALIZATION_VERSION,
    GlossaryEntry,
    GlossaryEntryType,
    normalize_glossary_text,
)
from game_translator.domain.translation_settings import (
    AiProviderKind,
    AiProviderProfile,
    GlossaryDistributionScope,
    GlossaryDocument,
    GlossaryRecordEntry,
    GlossaryReviewStatus,
    ProfileTranslationSettings,
    PromptProfile,
    TokenLimitField,
)
from game_translator.infrastructure.persistence.models import (
    AiProfileRecord,
    GameProfileRecord,
    GlossaryEntryRecord,
    GlossaryRecord,
    ProfileTranslationSettingsRecord,
    PromptProfileRecord,
)


def _canonical_uuid(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string UUID.")
    try:
        parsed = UUID(value)
    except (AttributeError, ValueError):
        raise ValueError(f"{field_name} must be a canonical UUID.") from None
    if parsed.int == 0 or str(parsed) != value:
        raise ValueError(f"{field_name} must be a non-nil canonical UUID.")
    return value


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class SqlAlchemyTranslationSettingsRepository:
    """Persist one complete immutable translation-settings snapshot per Profile."""

    def __init__(self, engine: Engine) -> None:
        if not isinstance(engine, Engine):
            raise TypeError("engine must be a SQLAlchemy Engine.")
        self._engine = engine

    def load(self, profile_id: str) -> ProfileTranslationSettings | None:
        canonical = _canonical_uuid(profile_id, "profile_id")
        with Session(self._engine) as session:
            return self._load(session, canonical)

    def get_or_create(
        self,
        profile_id: str,
        defaults: TranslationSettingsDefaults,
    ) -> ProfileTranslationSettings:
        canonical = _canonical_uuid(profile_id, "profile_id")
        if not isinstance(defaults, TranslationSettingsDefaults):
            raise TypeError("defaults must be TranslationSettingsDefaults.")
        with Session(self._engine) as session, session.begin():
            loaded = self._load(session, canonical)
            if loaded is not None:
                return loaded
            if session.get(GameProfileRecord, canonical) is None:
                raise ValueError("The translation settings Profile must already exist.")
            now = datetime.now(UTC)
            fast_id = str(uuid4())
            detail_id = str(uuid4())
            prompt_id = str(uuid4())
            glossary_id = str(uuid4())
            session.add_all(
                (
                    AiProfileRecord(
                        id=fast_id,
                        owner_game_profile_id=canonical,
                        stage="FAST",
                        name="빠른 번역",
                        provider=defaults.provider.value,
                        base_url=defaults.base_url,
                        model=defaults.model,
                        timeout_ms=defaults.timeout_ms,
                        max_new_tokens=64,
                        temperature=0.7,
                        token_limit_field=TokenLimitField.MAX_COMPLETION_TOKENS.value,
                        credential_id=f"GameTranslator/{canonical}/fast",
                        enabled=True,
                        created_at=now,
                        updated_at=now,
                    ),
                    AiProfileRecord(
                        id=detail_id,
                        owner_game_profile_id=canonical,
                        stage="DETAIL",
                        name="학습 상세",
                        provider=defaults.provider.value,
                        base_url=defaults.base_url,
                        model=defaults.model,
                        timeout_ms=defaults.timeout_ms,
                        max_new_tokens=1_024,
                        temperature=0.7,
                        token_limit_field=TokenLimitField.MAX_COMPLETION_TOKENS.value,
                        credential_id=f"GameTranslator/{canonical}/detail",
                        enabled=True,
                        created_at=now,
                        updated_at=now,
                    ),
                    PromptProfileRecord(
                        id=prompt_id,
                        owner_game_profile_id=canonical,
                        name="기본 학습 Prompt",
                        version=1,
                        stage1_custom_prompt="",
                        stage2_custom_prompt="",
                        created_at=now,
                        updated_at=now,
                    ),
                    GlossaryRecord(
                        id=glossary_id,
                        game_profile_id=canonical,
                        name="게임 용어집",
                        version=1,
                        normalization_version=GLOSSARY_NORMALIZATION_VERSION,
                        created_at=now,
                        updated_at=now,
                    ),
                )
            )
            session.flush()
            session.add(
                ProfileTranslationSettingsRecord(
                    game_profile_id=canonical,
                    fast_ai_profile_id=fast_id,
                    detail_ai_profile_id=detail_id,
                    prompt_profile_id=prompt_id,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.flush()
            result = self._load(session, canonical)
            if result is None:
                raise RuntimeError("translation settings creation did not persist.")
            return result

    def save_ai_prompt(
        self,
        profile_id: str,
        fast_ai: AiProviderProfile,
        detail_ai: AiProviderProfile,
        prompt: PromptProfile,
    ) -> ProfileTranslationSettings:
        canonical = _canonical_uuid(profile_id, "profile_id")
        if not isinstance(fast_ai, AiProviderProfile):
            raise TypeError("fast_ai must be AiProviderProfile.")
        if not isinstance(detail_ai, AiProviderProfile):
            raise TypeError("detail_ai must be AiProviderProfile.")
        if not isinstance(prompt, PromptProfile):
            raise TypeError("prompt must be PromptProfile.")
        with Session(self._engine) as session, session.begin():
            binding = session.get(ProfileTranslationSettingsRecord, canonical)
            if binding is None:
                raise ValueError("Translation settings must be created before saving.")
            fast_record = session.get(AiProfileRecord, binding.fast_ai_profile_id)
            detail_record = session.get(AiProfileRecord, binding.detail_ai_profile_id)
            prompt_record = session.get(PromptProfileRecord, binding.prompt_profile_id)
            if fast_record is None or detail_record is None or prompt_record is None:
                raise RuntimeError("Translation settings references are incomplete.")
            if (fast_ai.id, detail_ai.id, prompt.id) != (
                fast_record.id,
                detail_record.id,
                prompt_record.id,
            ):
                raise ValueError("Saved settings IDs must match the Profile binding.")
            now = datetime.now(UTC)
            self._copy_ai(fast_record, fast_ai, now)
            self._copy_ai(detail_record, detail_ai, now)
            changed_prompt = (
                prompt_record.name != prompt.name
                or prompt_record.stage1_custom_prompt != prompt.stage1_custom_prompt
                or prompt_record.stage2_custom_prompt != prompt.stage2_custom_prompt
            )
            prompt_record.name = prompt.name
            prompt_record.stage1_custom_prompt = prompt.stage1_custom_prompt
            prompt_record.stage2_custom_prompt = prompt.stage2_custom_prompt
            if changed_prompt:
                prompt_record.version += 1
            prompt_record.updated_at = now
            binding.updated_at = now
            session.flush()
            result = self._load(session, canonical)
            if result is None:
                raise RuntimeError("saved translation settings could not be reloaded.")
            return result

    def upsert_glossary_entry(
        self,
        profile_id: str,
        entry: GlossaryRecordEntry,
    ) -> ProfileTranslationSettings:
        canonical = _canonical_uuid(profile_id, "profile_id")
        if not isinstance(entry, GlossaryRecordEntry):
            raise TypeError("entry must be GlossaryRecordEntry.")
        with Session(self._engine) as session, session.begin():
            glossary = self._glossary(session, canonical)
            now = datetime.now(UTC)
            record = session.get(GlossaryEntryRecord, entry.entry.entry_id)
            if record is not None and record.glossary_id != glossary.id:
                raise ValueError("glossary entry belongs to another Profile.")
            normalized_source = normalize_glossary_text(
                entry.entry.source,
                case_sensitive=False,
            )
            if record is None:
                record = GlossaryEntryRecord(
                    id=entry.entry.entry_id,
                    glossary_id=glossary.id,
                    source=entry.entry.source,
                    normalized_source=normalized_source,
                    target=entry.entry.target,
                    entry_type=entry.entry.entry_type.value,
                    case_sensitive=entry.entry.case_sensitive,
                    priority=entry.entry.priority,
                    enabled=entry.enabled,
                    notes=entry.notes,
                    review_status=entry.review_status.value,
                    distribution_scope=entry.distribution_scope.value,
                    created_at=now,
                    updated_at=now,
                )
                session.add(record)
            else:
                record.source = entry.entry.source
                record.normalized_source = normalized_source
                record.target = entry.entry.target
                record.entry_type = entry.entry.entry_type.value
                record.case_sensitive = entry.entry.case_sensitive
                record.priority = entry.entry.priority
                record.enabled = entry.enabled
                record.notes = entry.notes
                record.review_status = entry.review_status.value
                record.distribution_scope = entry.distribution_scope.value
                record.updated_at = now
            self._bump_glossary(glossary, now)
            self._touch_binding(session, canonical, now)
            session.flush()
            return self._required_load(session, canonical)

    def delete_glossary_entry(
        self,
        profile_id: str,
        entry_id: str,
    ) -> ProfileTranslationSettings:
        canonical = _canonical_uuid(profile_id, "profile_id")
        entry_key = _canonical_uuid(entry_id, "entry_id")
        with Session(self._engine) as session, session.begin():
            glossary = self._glossary(session, canonical)
            result = session.execute(
                delete(GlossaryEntryRecord).where(
                    GlossaryEntryRecord.id == entry_key,
                    GlossaryEntryRecord.glossary_id == glossary.id,
                )
            )
            if result.rowcount != 1:
                raise KeyError("glossary entry does not exist.")
            now = datetime.now(UTC)
            self._bump_glossary(glossary, now)
            self._touch_binding(session, canonical, now)
            session.flush()
            return self._required_load(session, canonical)

    def import_glossary_entries(
        self,
        profile_id: str,
        entries: tuple[GlossaryRecordEntry, ...],
    ) -> ProfileTranslationSettings:
        canonical = _canonical_uuid(profile_id, "profile_id")
        if not isinstance(entries, tuple) or not entries or any(
            not isinstance(entry, GlossaryRecordEntry) for entry in entries
        ):
            raise ValueError("entries must be a non-empty tuple of glossary records.")
        if any(
            entry.review_status is not GlossaryReviewStatus.PENDING or entry.enabled
            for entry in entries
        ):
            raise ValueError("imported entries must be pending and disabled.")
        with Session(self._engine) as session, session.begin():
            glossary = self._glossary(session, canonical)
            existing_keys = set(
                session.scalars(
                    select(GlossaryEntryRecord.normalized_source).where(
                        GlossaryEntryRecord.glossary_id == glossary.id
                    )
                )
            )
            imported_keys = [
                normalize_glossary_text(entry.entry.source, case_sensitive=False)
                for entry in entries
            ]
            if len(imported_keys) != len(set(imported_keys)) or existing_keys.intersection(
                imported_keys
            ):
                raise ValueError("import contains a duplicate normalized source.")
            now = datetime.now(UTC)
            session.add_all(
                GlossaryEntryRecord(
                    id=entry.entry.entry_id,
                    glossary_id=glossary.id,
                    source=entry.entry.source,
                    normalized_source=normalized,
                    target=entry.entry.target,
                    entry_type=entry.entry.entry_type.value,
                    case_sensitive=entry.entry.case_sensitive,
                    priority=entry.entry.priority,
                    enabled=False,
                    notes=entry.notes,
                    review_status=GlossaryReviewStatus.PENDING.value,
                    distribution_scope=entry.distribution_scope.value,
                    created_at=now,
                    updated_at=now,
                )
                for entry, normalized in zip(entries, imported_keys, strict=True)
            )
            self._bump_glossary(glossary, now)
            self._touch_binding(session, canonical, now)
            session.flush()
            return self._required_load(session, canonical)

    @staticmethod
    def _copy_ai(
        record: AiProfileRecord,
        profile: AiProviderProfile,
        now: datetime,
    ) -> None:
        record.name = profile.name
        record.provider = profile.provider.value
        record.base_url = profile.base_url
        record.model = profile.model
        record.timeout_ms = profile.timeout_ms
        record.max_new_tokens = profile.max_new_tokens
        record.temperature = profile.temperature
        record.token_limit_field = profile.token_limit_field.value
        record.credential_id = profile.credential_id
        record.enabled = profile.enabled
        record.updated_at = now

    @staticmethod
    def _bump_glossary(record: GlossaryRecord, now: datetime) -> None:
        record.version += 1
        record.updated_at = now

    @staticmethod
    def _touch_binding(session: Session, profile_id: str, now: datetime) -> None:
        binding = session.get(ProfileTranslationSettingsRecord, profile_id)
        if binding is None:
            raise RuntimeError("translation settings binding is missing.")
        binding.updated_at = now

    @staticmethod
    def _glossary(session: Session, profile_id: str) -> GlossaryRecord:
        glossary = session.scalar(
            select(GlossaryRecord).where(GlossaryRecord.game_profile_id == profile_id)
        )
        if glossary is None:
            raise ValueError("Translation settings must be created before glossary edits.")
        return glossary

    def _required_load(
        self,
        session: Session,
        profile_id: str,
    ) -> ProfileTranslationSettings:
        result = self._load(session, profile_id)
        if result is None:
            raise RuntimeError("translation settings could not be reloaded.")
        return result

    @staticmethod
    def _load(
        session: Session,
        profile_id: str,
    ) -> ProfileTranslationSettings | None:
        binding = session.get(ProfileTranslationSettingsRecord, profile_id)
        if binding is None:
            return None
        fast = session.get(AiProfileRecord, binding.fast_ai_profile_id)
        detail = session.get(AiProfileRecord, binding.detail_ai_profile_id)
        prompt = session.get(PromptProfileRecord, binding.prompt_profile_id)
        glossary = session.scalar(
            select(GlossaryRecord).where(GlossaryRecord.game_profile_id == profile_id)
        )
        if fast is None or detail is None or prompt is None or glossary is None:
            raise RuntimeError("translation settings references are incomplete.")
        entries = tuple(
            session.scalars(
                select(GlossaryEntryRecord)
                .where(GlossaryEntryRecord.glossary_id == glossary.id)
                .order_by(
                    GlossaryEntryRecord.normalized_source,
                    GlossaryEntryRecord.id,
                )
            )
        )
        return ProfileTranslationSettings(
            profile_id=profile_id,
            fast_ai=SqlAlchemyTranslationSettingsRepository._ai_profile(fast),
            detail_ai=SqlAlchemyTranslationSettingsRepository._ai_profile(detail),
            prompt=PromptProfile(
                prompt.id,
                prompt.name,
                prompt.version,
                prompt.stage1_custom_prompt,
                prompt.stage2_custom_prompt,
            ),
            glossary=GlossaryDocument(
                glossary.id,
                profile_id,
                glossary.name,
                glossary.version,
                glossary.normalization_version,
                tuple(
                    GlossaryRecordEntry(
                        GlossaryEntry(
                            entry.id,
                            entry.source,
                            entry.target,
                            GlossaryEntryType(entry.entry_type),
                            entry.case_sensitive,
                            entry.priority,
                        ),
                        entry.enabled,
                        entry.notes,
                        GlossaryReviewStatus(entry.review_status),
                        GlossaryDistributionScope(entry.distribution_scope),
                    )
                    for entry in entries
                ),
            ),
            created_at=_utc(binding.created_at),
            updated_at=_utc(binding.updated_at),
        )

    @staticmethod
    def _ai_profile(record: AiProfileRecord) -> AiProviderProfile:
        return AiProviderProfile(
            record.id,
            record.name,
            AiProviderKind(record.provider),
            record.base_url,
            record.model,
            record.timeout_ms,
            record.max_new_tokens,
            record.temperature,
            TokenLimitField(record.token_limit_field),
            record.credential_id,
            record.enabled,
        )


__all__ = ["SqlAlchemyTranslationSettingsRepository"]
