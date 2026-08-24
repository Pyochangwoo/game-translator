from __future__ import annotations

from collections.abc import Callable

import pytest

import game_translator.bootstrap.application as application_module
from game_translator.application.translation_settings import (
    TranslationSettingsDefaults,
)
from game_translator.application.translation_settings_facade import (
    SecretUpdate,
    SecretUpdateKind,
)
from game_translator.application.use_cases import ManageGameProfiles
from game_translator.bootstrap.application import build_runtime
from game_translator.domain import (
    AiProviderKind,
    AiProviderProfile,
    Availability,
    CapabilityReport,
    CapabilityState,
    GameWindow,
    TokenLimitField,
)
from game_translator.domain.translation_settings import (
    BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
    BUNDLED_LOCAL_MODEL_ALIAS,
)
from game_translator.infrastructure.config import (
    AiProviderMode,
    AiSettings,
    AppPaths,
    AppSettings,
    JsonSettingsStore,
)
from game_translator.infrastructure.persistence import (
    SqlAlchemyProfileRepository,
    SqlAlchemyTranslationSettingsRepository,
    create_sqlite_engine,
    initialize_database,
)


class _ProviderConstructionReached(RuntimeError):
    pass


class _PreviewSink:
    def update(self, _preview: object) -> None:
        raise AssertionError("translation must stop before capture and preview")

    def clear(self, _correlation: object) -> None:
        raise AssertionError("translation must stop before capture and preview")


class _FakeBundledRuntime:
    def __init__(self) -> None:
        self.ensure_calls: list[tuple[str, str, bool]] = []
        self.closed = False

    def ensure_ready(
        self,
        url: str,
        model: str,
        *,
        is_cancelled: Callable[[], bool],
    ) -> bool:
        self.ensure_calls.append((url, model, is_cancelled()))
        return True

    def close(self) -> None:
        self.closed = True


class _FakeSecretStore:
    available = True

    def __init__(self) -> None:
        self.read_calls: list[str] = []

    def read(self, credential_id: str) -> str:
        self.read_calls.append(credential_id)
        return "must-only-reach-external"

    def write(self, _credential_id: str, _secret: str) -> None:
        return None

    def delete(self, _credential_id: str) -> bool:
        return False


@pytest.mark.parametrize(
    (
        "global_mode",
        "profile_kind",
        "expected_local_starts",
        "expected_api_key",
        "expected_secret_reads",
    ),
    (
        (
            AiProviderMode.LOCAL_BUNDLED,
            AiProviderKind.OPENAI_COMPATIBLE,
            0,
            "must-only-reach-external",
            3,
        ),
        (
            AiProviderMode.OPENAI_COMPATIBLE_EXTERNAL,
            AiProviderKind.LOCAL_BUNDLED,
            1,
            None,
            0,
        ),
    ),
    ids=(
        "global-local-profile-external",
        "global-external-profile-local",
    ),
)
def test_profile_provider_kind_alone_owns_bundled_runtime_for_translation(
    tmp_path,
    qapp,
    monkeypatch,
    global_mode: AiProviderMode,
    profile_kind: AiProviderKind,
    expected_local_starts: int,
    expected_api_key: str | None,
    expected_secret_reads: int,
) -> None:
    paths = AppPaths.from_root(tmp_path / "profile-provider-ownership")
    paths.ensure()
    JsonSettingsStore(paths.config / "settings.json").save(
        AppSettings(
            minimize_to_tray=False,
            ai=AiSettings(
                provider_mode=global_mode,
                chat_completions_url=BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
                model=BUNDLED_LOCAL_MODEL_ALIAS,
                timeout_seconds=5.0,
            ),
        )
    )
    candidate = GameWindow(
        window_id=1818,
        process_id=1819,
        process_name="OwnershipGame.exe",
        window_class="Ownership Game Window",
        title="Provider ownership",
        client_x=0,
        client_y=0,
        client_width=320,
        client_height=180,
        minimized=False,
    )
    engine = create_sqlite_engine(paths.data / AppSettings().database_filename)
    initialize_database(engine)
    profiles = ManageGameProfiles(SqlAlchemyProfileRepository(engine))
    profile = profiles.save(
        profiles.new_from_window(candidate, profile_name="Provider ownership")
    )
    SqlAlchemyTranslationSettingsRepository(engine).get_or_create(
        profile.id,
        TranslationSettingsDefaults(
            BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
            BUNDLED_LOCAL_MODEL_ALIAS,
            timeout_ms=5_000,
            provider=profile_kind,
        ),
    )
    engine.dispose()

    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)

    class _Catalog:
        def list_visible(self) -> tuple[GameWindow, ...]:
            return (candidate,)

    class _CaptureProvider:
        def capture_client(self, _window: GameWindow):
            raise AssertionError("provider ownership is checked before capture")

    provider_options: list[dict[str, object]] = []

    def stop_before_transport(**options: object):
        provider_options.append(options)
        raise _ProviderConstructionReached

    monkeypatch.setattr(
        application_module.SystemNativeCapabilities,
        "inspect",
        lambda _self: capabilities,
    )
    monkeypatch.setattr(
        application_module,
        "create_window_catalog",
        lambda _capabilities: _Catalog(),
    )
    monkeypatch.setattr(
        application_module,
        "create_capture_provider",
        lambda _capabilities: _CaptureProvider(),
    )
    monkeypatch.setattr(
        application_module,
        "_phase6_ocr_modules_available",
        lambda: (True, ""),
    )
    monkeypatch.setattr(
        application_module,
        "OpenAiCompatibleStreamClient",
        stop_before_transport,
    )
    secret_store = _FakeSecretStore()
    monkeypatch.setattr(
        application_module,
        "WindowsCredentialStore",
        lambda: secret_store,
    )
    local_runtime = _FakeBundledRuntime()
    runtime = build_runtime(
        paths,
        bundled_local_ai=local_runtime,  # type: ignore[arg-type]
    )
    try:
        assert runtime.app is qapp
        runner = runtime.presenter._run_default_translation
        assert runner is not None

        with pytest.raises(_ProviderConstructionReached):
            runner(
                candidate,
                lambda: False,
                lambda: True,
                _PreviewSink(),
            )

        assert len(local_runtime.ensure_calls) == expected_local_starts
        if expected_local_starts:
            assert local_runtime.ensure_calls == [
                (
                    BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
                    BUNDLED_LOCAL_MODEL_ALIAS,
                    False,
                )
            ]
        assert provider_options
        assert provider_options[0]["api_key"] == expected_api_key
        assert len(secret_store.read_calls) == expected_secret_reads
    finally:
        runtime.close()

    assert local_runtime.closed


def _ai_profile(provider: AiProviderKind) -> AiProviderProfile:
    return AiProviderProfile(
        "11111111-1111-4111-8111-111111111111",
        "credential boundary",
        provider,
        (
            BUNDLED_LOCAL_CHAT_COMPLETIONS_URL
            if provider is AiProviderKind.LOCAL_BUNDLED
            else "https://provider.example/v1/chat/completions"
        ),
        (
            BUNDLED_LOCAL_MODEL_ALIAS
            if provider is AiProviderKind.LOCAL_BUNDLED
            else "external-model"
        ),
        5_000,
        64,
        0.7,
        TokenLimitField.MAX_COMPLETION_TOKENS,
        "GameTranslator/profile/credential-boundary",
        True,
    )


@pytest.mark.parametrize(
    "secret_update",
    (
        SecretUpdate(),
        SecretUpdate(SecretUpdateKind.REPLACE, "new-external-secret"),
    ),
    ids=("retained", "newly-entered"),
)
def test_bundled_profile_probe_ignores_every_external_credential(
    secret_update: SecretUpdate,
) -> None:
    secret_store = _FakeSecretStore()

    assert (
        application_module._profile_probe_api_key(
            _ai_profile(AiProviderKind.LOCAL_BUNDLED),
            secret_update,
            secret_store,
        )
        is None
    )
    assert secret_store.read_calls == []


def test_external_profile_probe_still_uses_credential_updates() -> None:
    secret_store = _FakeSecretStore()
    external = _ai_profile(AiProviderKind.OPENAI_COMPATIBLE)

    assert application_module._profile_probe_api_key(
        external,
        SecretUpdate(),
        secret_store,
    ) == "must-only-reach-external"
    assert application_module._profile_probe_api_key(
        external,
        SecretUpdate(SecretUpdateKind.REPLACE, "replacement"),
        secret_store,
    ) == "replacement"
    assert len(secret_store.read_calls) == 1
