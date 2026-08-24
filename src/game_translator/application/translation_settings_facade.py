from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum

from game_translator.application.ports.context_settings import ContextSettingsRepository
from game_translator.application.ports.secrets import SecretStore
from game_translator.application.translation_settings import (
    GlossaryImportPreview,
    ManageProfileTranslationSettings,
    TranslationSettingsDefaults,
)
from game_translator.application.translation_settings_runtime import (
    ActiveTranslationSettings,
)
from game_translator.domain.context import ContextSettings
from game_translator.domain.translation_settings import (
    AiProviderKind,
    AiProviderProfile,
    GlossaryRecordEntry,
    ProfileTranslationSettings,
    PromptProfile,
)


class SecretUpdateKind(StrEnum):
    KEEP = "KEEP"
    REPLACE = "REPLACE"
    CLEAR = "CLEAR"


@dataclass(frozen=True, slots=True)
class SecretUpdate:
    kind: SecretUpdateKind = SecretUpdateKind.KEEP
    secret: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.kind, SecretUpdateKind):
            raise TypeError("kind must be SecretUpdateKind.")
        if self.kind is SecretUpdateKind.REPLACE:
            if (
                not isinstance(self.secret, str)
                or not self.secret
                or self.secret != self.secret.strip()
            ):
                raise ValueError("REPLACE requires a non-empty trimmed secret.")
        elif self.secret is not None:
            raise ValueError("KEEP and CLEAR must not carry secret text.")


@dataclass(frozen=True, slots=True)
class TranslationSettingsView:
    settings: ProfileTranslationSettings
    credential_store_available: bool
    fast_secret_present: bool
    detail_secret_present: bool
    context_settings: ContextSettings = field(default_factory=ContextSettings)

    def __post_init__(self) -> None:
        if not isinstance(self.settings, ProfileTranslationSettings):
            raise TypeError("settings must be ProfileTranslationSettings.")
        for field_name in (
            "credential_store_available",
            "fast_secret_present",
            "detail_secret_present",
        ):
            if not isinstance(getattr(self, field_name), bool):
                raise TypeError(f"{field_name} must be a boolean.")
        if not isinstance(self.context_settings, ContextSettings):
            raise TypeError("context_settings must be ContextSettings.")


class TranslationSettingsFacade:
    """Coordinate DB snapshots and secret presence without returning secret text."""

    def __init__(
        self,
        manager: ManageProfileTranslationSettings,
        active_settings: ActiveTranslationSettings,
        secret_store: SecretStore,
        defaults: TranslationSettingsDefaults,
        context_repository: ContextSettingsRepository | None = None,
        context_activator: Callable[[str, ContextSettings], None] | None = None,
    ) -> None:
        if not isinstance(manager, ManageProfileTranslationSettings):
            raise TypeError("manager must be ManageProfileTranslationSettings.")
        if not isinstance(active_settings, ActiveTranslationSettings):
            raise TypeError("active_settings must be ActiveTranslationSettings.")
        if not isinstance(defaults, TranslationSettingsDefaults):
            raise TypeError("defaults must be TranslationSettingsDefaults.")
        if context_repository is not None and any(
            not callable(getattr(context_repository, method_name, None))
            for method_name in ("load", "save", "delete")
        ):
            raise TypeError("context_repository does not implement its contract.")
        if context_activator is not None and not callable(context_activator):
            raise TypeError("context_activator must be callable or None.")
        self._manager = manager
        self._active_settings = active_settings
        self._secret_store = secret_store
        self._defaults = defaults
        self._context_repository = context_repository
        self._context_activator = context_activator

    def load(self, profile_id: str) -> TranslationSettingsView:
        settings = self._manager.get_or_create(profile_id, self._defaults)
        context_settings = (
            ContextSettings()
            if self._context_repository is None
            else self._context_repository.load(profile_id)
        )
        return self.view_for_snapshot(settings, context_settings)

    def view_for_snapshot(
        self,
        settings: ProfileTranslationSettings,
        context_settings: ContextSettings,
    ) -> TranslationSettingsView:
        if not isinstance(settings, ProfileTranslationSettings):
            raise TypeError("settings must be ProfileTranslationSettings.")
        if not isinstance(context_settings, ContextSettings):
            raise TypeError("context_settings must be ContextSettings.")
        available = self._secret_store.available
        return TranslationSettingsView(
            settings,
            available,
            available
            and settings.fast_ai.provider is AiProviderKind.OPENAI_COMPATIBLE
            and self._secret_store.read(settings.fast_ai.credential_id) is not None,
            available
            and settings.detail_ai.provider is AiProviderKind.OPENAI_COMPATIBLE
            and self._secret_store.read(settings.detail_ai.credential_id) is not None,
            context_settings,
        )

    def save_context(
        self,
        profile_id: str,
        context_settings: ContextSettings,
    ) -> TranslationSettingsView:
        if not isinstance(context_settings, ContextSettings):
            raise TypeError("context_settings must be ContextSettings.")
        repository = self._context_repository
        if repository is None:
            raise RuntimeError("Profile Context settings are unavailable.")
        repository.save(profile_id, context_settings)
        if self._context_activator is not None:
            self._context_activator(profile_id, context_settings)
        return self.load(profile_id)

    def save_ai_prompt(
        self,
        profile_id: str,
        fast_ai: AiProviderProfile,
        detail_ai: AiProviderProfile,
        prompt: PromptProfile,
        fast_secret: SecretUpdate | None = None,
        detail_secret: SecretUpdate | None = None,
    ) -> TranslationSettingsView:
        fast_secret = fast_secret or SecretUpdate()
        detail_secret = detail_secret or SecretUpdate()
        for profile, update in (
            (fast_ai, fast_secret),
            (detail_ai, detail_secret),
        ):
            if not isinstance(update, SecretUpdate):
                raise TypeError("secret updates must be SecretUpdate values.")
            if (
                profile.provider is AiProviderKind.OPENAI_COMPATIBLE
                and update.kind is not SecretUpdateKind.KEEP
                and not self._secret_store.available
            ):
                raise RuntimeError(
                    "Windows Credential Manager is unavailable; plaintext fallback is disabled."
                )
        saved = self._manager.save_ai_prompt(
            profile_id,
            fast_ai,
            detail_ai,
            prompt,
        )
        self._apply_secret(saved.fast_ai, fast_secret)
        self._apply_secret(saved.detail_ai, detail_secret)
        self._activate_if_current(saved)
        return self.load(profile_id)

    def save_glossary_entry(
        self,
        profile_id: str,
        entry: GlossaryRecordEntry,
    ) -> TranslationSettingsView:
        saved = self._manager.save_glossary_entry(profile_id, entry)
        self._activate_if_current(saved)
        return self.load(profile_id)

    def delete_glossary_entry(
        self,
        profile_id: str,
        entry_id: str,
    ) -> TranslationSettingsView:
        saved = self._manager.delete_glossary_entry(profile_id, entry_id)
        self._activate_if_current(saved)
        return self.load(profile_id)

    def apply_import(
        self,
        profile_id: str,
        preview: GlossaryImportPreview,
    ) -> TranslationSettingsView:
        saved = self._manager.apply_import(profile_id, preview)
        self._activate_if_current(saved)
        return self.load(profile_id)

    def _activate_if_current(self, settings: ProfileTranslationSettings) -> None:
        try:
            current = self._active_settings.current()
        except ValueError:
            return
        if current.profile_id == settings.profile_id:
            self._active_settings.activate(settings)

    def _apply_secret(self, profile: AiProviderProfile, update: SecretUpdate) -> None:
        if profile.provider is AiProviderKind.LOCAL_BUNDLED:
            return
        if update.kind is SecretUpdateKind.KEEP:
            return
        if update.kind is SecretUpdateKind.CLEAR:
            self._secret_store.delete(profile.credential_id)
            return
        secret = update.secret
        if secret is None:
            raise AssertionError("validated secret update lost its value.")
        self._secret_store.write(profile.credential_id, secret)


__all__ = [
    "SecretUpdate",
    "SecretUpdateKind",
    "TranslationSettingsFacade",
    "TranslationSettingsView",
]
