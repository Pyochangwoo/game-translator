import json

import pytest
from pydantic import ValidationError

from game_translator.infrastructure.config import (
    BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
    BUNDLED_LOCAL_MODEL_ALIAS,
    AiProviderMode,
    AiSettings,
    AppPaths,
    AppSettings,
    JsonSettingsStore,
)


def test_settings_round_trip_is_atomic_and_utf8(tmp_path) -> None:
    store = JsonSettingsStore(tmp_path / "config" / "settings.json")
    settings = AppSettings(log_ocr_text=True, database_filename="learning.db")
    store.save(settings)
    assert store.load() == settings
    assert not store.path.with_suffix(".json.tmp").exists()


def test_settings_loads_legacy_json_without_nested_ai_settings(tmp_path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps({"schema_version": 1, "database_filename": "legacy.db"}),
        encoding="utf-8",
    )

    settings = JsonSettingsStore(path).load()

    assert settings.database_filename == "legacy.db"
    assert settings.ai == AiSettings()


def test_external_ai_settings_round_trip_without_secret_fields(tmp_path) -> None:
    store = JsonSettingsStore(tmp_path / "settings.json")
    ai = AiSettings(
        provider_mode=AiProviderMode.OPENAI_COMPATIBLE_EXTERNAL,
        chat_completions_url="http://127.0.0.1:8080/v1/chat/completions",
        model="eeve-local",
        timeout_seconds=12.5,
    )

    store.save(AppSettings(ai=ai))

    assert store.load().ai == ai
    serialized = store.path.read_text(encoding="utf-8")
    assert "api_key" not in serialized
    assert "authorization" not in serialized.casefold()


def test_bundled_local_ai_requires_the_fixed_loopback_endpoint_and_alias() -> None:
    settings = AiSettings(
        provider_mode=AiProviderMode.LOCAL_BUNDLED,
        chat_completions_url=BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
        model=BUNDLED_LOCAL_MODEL_ALIAS,
        timeout_seconds=120.0,
    )

    assert settings.provider_mode is AiProviderMode.LOCAL_BUNDLED

    with pytest.raises(ValidationError, match="fixed local endpoint"):
        AiSettings(
            provider_mode=AiProviderMode.LOCAL_BUNDLED,
            chat_completions_url="http://127.0.0.1:18081/v1/chat/completions",
            model=BUNDLED_LOCAL_MODEL_ALIAS,
        )


def test_settings_reject_unknown_or_secret_fields(tmp_path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"api_key": "must-not-be-stored"}), encoding="utf-8")
    with pytest.raises(ValidationError):
        JsonSettingsStore(path).load()


@pytest.mark.parametrize("secret_field", ("api_key", "authorization", "headers"))
def test_nested_ai_settings_reject_secret_or_header_fields(
    tmp_path,
    secret_field,
) -> None:
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps(
            {
                "ai": {
                    "provider_mode": "DISABLED",
                    secret_field: "must-not-be-stored",
                }
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValidationError):
        JsonSettingsStore(path).load()


@pytest.mark.parametrize(
    "url",
    (
        "http://localhost:8080/v1/chat/completions",
        "http://127.42.3.9:8080/v1/chat/completions",
        "http://[::1]:8080/v1/chat/completions",
        "https://provider.example/v1/chat/completions",
    ),
)
def test_ai_settings_accept_safe_external_urls(url) -> None:
    settings = AiSettings(
        provider_mode=AiProviderMode.OPENAI_COMPATIBLE_EXTERNAL,
        chat_completions_url=url,
        model="safe-model",
    )

    assert settings.chat_completions_url == url


@pytest.mark.parametrize(
    "url",
    (
        "http://provider.example/v1/chat/completions",
        "http://0.0.0.0:8080/v1/chat/completions",
        "http://user:password@127.0.0.1:8080/v1/chat/completions",
        "http://127.0.0.1:8080/v1/chat/completions?token=secret",
        "http://127.0.0.1:8080/v1/chat/completions#secret",
        "http://127.0.0.1:8080/v1/chat/completions?",
        "http://127.0.0.1:8080/v1/chat/completions#",
        "http://127.0.0.1:8080/",
        "ftp://127.0.0.1/v1/chat/completions",
        "http://127.0.0.1:invalid/v1/chat/completions",
        " http://127.0.0.1:8080/v1/chat/completions",
        "http://127.0.0.1:8080\\v1\\chat\\completions",
    ),
)
def test_ai_settings_reject_unsafe_or_incomplete_urls(url) -> None:
    with pytest.raises(ValidationError, match="chat_completions_url"):
        AiSettings(
            provider_mode=AiProviderMode.OPENAI_COMPATIBLE_EXTERNAL,
            chat_completions_url=url,
            model="safe-model",
        )


@pytest.mark.parametrize(
    "values",
    (
        {"chat_completions_url": "", "model": "safe-model"},
        {
            "chat_completions_url": "http://127.0.0.1:8080/v1/chat/completions",
            "model": "",
        },
    ),
)
def test_external_ai_settings_require_url_and_model(values) -> None:
    with pytest.raises(ValidationError):
        AiSettings(
            provider_mode=AiProviderMode.OPENAI_COMPATIBLE_EXTERNAL,
            **values,
        )


@pytest.mark.parametrize("timeout_seconds", (True, 0.0, -1.0, float("inf")))
def test_ai_settings_reject_invalid_timeout(timeout_seconds) -> None:
    with pytest.raises(ValidationError, match="timeout_seconds"):
        AiSettings(timeout_seconds=timeout_seconds)


@pytest.mark.parametrize(
    "database_filename",
    (
        "../outside.db",
        "..\\outside.db",
        "nested/learning.db",
        "nested\\learning.db",
        "/absolute.db",
        "C:\\absolute.db",
        "C:drive-relative.db",
        "\\\\server\\share\\learning.db",
        "query?.db",
        "wildcard*.db",
        'quoted".db',
        "trailing-dot.db.",
        "control\x1f.db",
        "..",
    ),
)
def test_settings_reject_database_paths(database_filename) -> None:
    with pytest.raises(ValidationError, match="database_filename"):
        AppSettings(database_filename=database_filename)


def test_app_paths_only_create_directories_when_requested(tmp_path) -> None:
    paths = AppPaths.from_root(tmp_path / "app-data")
    assert not paths.root.exists()
    paths.ensure()
    assert paths.config.is_dir()
    assert paths.data.is_dir()
    assert paths.logs.is_dir()
