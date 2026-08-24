from __future__ import annotations

import csv
import io
from dataclasses import dataclass, replace
from typing import Protocol
from uuid import uuid4

from game_translator.domain.glossary import GlossaryEntryType
from game_translator.domain.translation_settings import (
    BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
    BUNDLED_LOCAL_MODEL_ALIAS,
    AiProviderKind,
    AiProviderProfile,
    GlossaryDistributionScope,
    GlossaryRecordEntry,
    GlossaryReviewStatus,
    ProfileTranslationSettings,
    PromptProfile,
    new_glossary_record_entry,
)

GLOSSARY_IMPORT_HEADERS = (
    "source",
    "target",
    "entry_type",
    "case_sensitive",
    "priority",
    "notes",
)
GLOSSARY_EXPORT_HEADERS = (
    *GLOSSARY_IMPORT_HEADERS,
    "enabled",
    "review_status",
    "distribution_scope",
)


@dataclass(frozen=True, slots=True)
class TranslationSettingsDefaults:
    base_url: str
    model: str
    timeout_ms: int = 60_000
    provider: AiProviderKind = AiProviderKind.OPENAI_COMPATIBLE

    def __post_init__(self) -> None:
        if not isinstance(self.base_url, str) or not self.base_url.strip():
            raise ValueError("base_url must be non-empty text.")
        if not isinstance(self.model, str) or not self.model.strip():
            raise ValueError("model must be non-empty text.")
        if isinstance(self.timeout_ms, bool) or not isinstance(self.timeout_ms, int):
            raise TypeError("timeout_ms must be an integer.")
        if not 100 <= self.timeout_ms <= 600_000:
            raise ValueError("timeout_ms must be between 100 and 600000.")
        if not isinstance(self.provider, AiProviderKind):
            raise TypeError("provider must be AiProviderKind.")
        if self.provider is AiProviderKind.LOCAL_BUNDLED and (
            self.base_url != BUNDLED_LOCAL_CHAT_COMPLETIONS_URL
            or self.model != BUNDLED_LOCAL_MODEL_ALIAS
        ):
            raise ValueError(
                "LOCAL_BUNDLED defaults require the fixed local endpoint and "
                "model alias."
            )


@dataclass(frozen=True, slots=True)
class GlossaryImportPreview:
    entries: tuple[GlossaryRecordEntry, ...]

    def __post_init__(self) -> None:
        if not self.entries:
            raise ValueError("glossary import must contain at least one entry.")
        if any(not isinstance(entry, GlossaryRecordEntry) for entry in self.entries):
            raise TypeError("entries must contain GlossaryRecordEntry values.")
        if any(
            entry.review_status is not GlossaryReviewStatus.PENDING or entry.enabled
            for entry in self.entries
        ):
            raise ValueError("import preview entries must be pending and disabled.")


class ProfileTranslationSettingsRepository(Protocol):
    def load(self, profile_id: str) -> ProfileTranslationSettings | None: ...

    def get_or_create(
        self,
        profile_id: str,
        defaults: TranslationSettingsDefaults,
    ) -> ProfileTranslationSettings: ...

    def save_ai_prompt(
        self,
        profile_id: str,
        fast_ai: AiProviderProfile,
        detail_ai: AiProviderProfile,
        prompt: PromptProfile,
    ) -> ProfileTranslationSettings: ...

    def upsert_glossary_entry(
        self,
        profile_id: str,
        entry: GlossaryRecordEntry,
    ) -> ProfileTranslationSettings: ...

    def delete_glossary_entry(
        self,
        profile_id: str,
        entry_id: str,
    ) -> ProfileTranslationSettings: ...

    def import_glossary_entries(
        self,
        profile_id: str,
        entries: tuple[GlossaryRecordEntry, ...],
    ) -> ProfileTranslationSettings: ...


class ManageProfileTranslationSettings:
    def __init__(self, repository: ProfileTranslationSettingsRepository) -> None:
        for method_name in (
            "load",
            "get_or_create",
            "save_ai_prompt",
            "upsert_glossary_entry",
            "delete_glossary_entry",
            "import_glossary_entries",
        ):
            if not callable(getattr(repository, method_name, None)):
                raise TypeError("repository does not implement the settings contract.")
        self._repository = repository

    def get_or_create(
        self,
        profile_id: str,
        defaults: TranslationSettingsDefaults,
    ) -> ProfileTranslationSettings:
        return self._repository.get_or_create(profile_id, defaults)

    def save_ai_prompt(
        self,
        profile_id: str,
        fast_ai: AiProviderProfile,
        detail_ai: AiProviderProfile,
        prompt: PromptProfile,
    ) -> ProfileTranslationSettings:
        return self._repository.save_ai_prompt(
            profile_id,
            fast_ai,
            detail_ai,
            prompt,
        )

    def save_glossary_entry(
        self,
        profile_id: str,
        entry: GlossaryRecordEntry,
    ) -> ProfileTranslationSettings:
        return self._repository.upsert_glossary_entry(profile_id, entry)

    def delete_glossary_entry(
        self,
        profile_id: str,
        entry_id: str,
    ) -> ProfileTranslationSettings:
        return self._repository.delete_glossary_entry(profile_id, entry_id)

    def apply_import(
        self,
        profile_id: str,
        preview: GlossaryImportPreview,
    ) -> ProfileTranslationSettings:
        if not isinstance(preview, GlossaryImportPreview):
            raise TypeError("preview must be GlossaryImportPreview.")
        return self._repository.import_glossary_entries(profile_id, preview.entries)


def _csv_boolean(value: str, field_name: str) -> bool:
    normalized = value.strip().casefold()
    if normalized in {"true", "1", "yes"}:
        return True
    if normalized in {"false", "0", "no"}:
        return False
    raise ValueError(f"{field_name} must be true or false.")


def parse_glossary_csv(csv_text: str) -> GlossaryImportPreview:
    if not isinstance(csv_text, str):
        raise TypeError("csv_text must be a string.")
    reader = csv.DictReader(io.StringIO(csv_text, newline=""))
    headers = None if reader.fieldnames is None else tuple(reader.fieldnames)
    if headers not in {GLOSSARY_IMPORT_HEADERS, GLOSSARY_EXPORT_HEADERS}:
        raise ValueError(
            "glossary CSV headers must exactly match the import or export schema."
        )
    assert headers is not None
    entries: list[GlossaryRecordEntry] = []
    for line_number, row in enumerate(reader, start=2):
        if None in row or set(row) != set(headers):
            raise ValueError(f"glossary CSV row {line_number} has an invalid shape.")
        try:
            priority = int(row["priority"])
            entry = new_glossary_record_entry(
                entry_id=str(uuid4()),
                source=row["source"],
                target=row["target"],
                entry_type=GlossaryEntryType(row["entry_type"]),
                case_sensitive=_csv_boolean(
                    row["case_sensitive"],
                    "case_sensitive",
                ),
                priority=priority,
                enabled=False,
                notes=row["notes"],
                review_status=GlossaryReviewStatus.PENDING,
                distribution_scope=GlossaryDistributionScope.LOCAL_ONLY,
            )
        except (TypeError, ValueError) as error:
            raise ValueError(
                f"glossary CSV row {line_number} is invalid: {error}"
            ) from None
        entries.append(entry)
    return GlossaryImportPreview(tuple(entries))


def export_glossary_csv(settings: ProfileTranslationSettings) -> str:
    if not isinstance(settings, ProfileTranslationSettings):
        raise TypeError("settings must be ProfileTranslationSettings.")
    target = io.StringIO(newline="")
    writer = csv.DictWriter(target, fieldnames=GLOSSARY_EXPORT_HEADERS)
    writer.writeheader()
    for record in settings.glossary.entries:
        writer.writerow(
            {
                "source": record.entry.source,
                "target": record.entry.target,
                "entry_type": record.entry.entry_type.value,
                "case_sensitive": str(record.entry.case_sensitive).lower(),
                "priority": record.entry.priority,
                "notes": record.notes,
                "enabled": str(record.enabled).lower(),
                "review_status": record.review_status.value,
                "distribution_scope": record.distribution_scope.value,
            }
        )
    return target.getvalue()


def with_approved_entry(
    record: GlossaryRecordEntry,
    *,
    enabled: bool = True,
) -> GlossaryRecordEntry:
    if not isinstance(record, GlossaryRecordEntry):
        raise TypeError("record must be GlossaryRecordEntry.")
    return replace(
        record,
        enabled=enabled,
        review_status=GlossaryReviewStatus.APPROVED,
    )


__all__ = [
    "GLOSSARY_EXPORT_HEADERS",
    "GLOSSARY_IMPORT_HEADERS",
    "GlossaryImportPreview",
    "ManageProfileTranslationSettings",
    "ProfileTranslationSettingsRepository",
    "TranslationSettingsDefaults",
    "export_glossary_csv",
    "parse_glossary_csv",
    "with_approved_entry",
]
