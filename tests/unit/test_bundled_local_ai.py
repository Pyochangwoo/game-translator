from __future__ import annotations

from pathlib import Path

import pytest

from game_translator.infrastructure.ai.bundled_local import (
    BundledLocalAiRuntime,
    bundled_local_release_available,
)
from game_translator.infrastructure.ai.llama_server import (
    LlamaServerConfigurationError,
    LlamaServerStartupError,
)
from game_translator.infrastructure.config import (
    BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
    BUNDLED_LOCAL_MODEL_ALIAS,
)
from game_translator.infrastructure.packaging.manifest import (
    BuildToolVersion,
    ReleaseComponent,
    ReleaseFile,
    ReleaseManifest,
    ReleaseTreeVerification,
)
from game_translator.infrastructure.packaging.resources import InstallResourceLocator


class FakeServer:
    def __init__(self, config) -> None:
        self.config = config
        self.starts = 0
        self.stops = 0
        self.close_calls = 0
        self.close_failures_remaining = 0
        self.closed = False

    def start(self, *, is_cancelled) -> str:
        if is_cancelled():
            raise LlamaServerStartupError("llama-server startup was cancelled.")
        self.starts += 1
        return self.config.base_url

    def stop(self) -> None:
        self.stops += 1

    def close(self) -> None:
        self.close_calls += 1
        if self.close_failures_remaining:
            self.close_failures_remaining -= 1
            raise RuntimeError("simulated close failure")
        self.closed = True


def _verification(
    root: Path,
    *,
    sku: str = "FULL_LOCAL",
    release_eligible: bool = True,
    include_model_component: bool = True,
    include_template: bool = True,
    flatten_full_local_paths: bool = False,
) -> ReleaseTreeVerification:
    def file(path: str) -> ReleaseFile:
        return ReleaseFile(path, 1, "0" * 64, "TEST")

    app_files = [file("GameTranslator.exe")]
    if include_template:
        app_files.append(file("resources/templates/rosetta_chat.jinja"))
    if flatten_full_local_paths:
        app_files.extend(
            (
                file("runtime/llama/llama-server.exe"),
                file("models/llm/rosetta.gguf"),
            )
        )
    components = [
        ReleaseComponent(
            "app",
            "APPLICATION",
            True,
            "test",
            "Proprietary",
            True,
            tuple(app_files),
        ),
        ReleaseComponent(
            "llama-runtime",
            "LOCAL_AI_RUNTIME",
            True,
            "test",
            "MIT",
            True,
            (
                (
                    file("runtime/llama/helper.dll")
                    if flatten_full_local_paths
                    else file("runtime/llama/llama-server.exe")
                ),
            ),
        ),
    ]
    if include_model_component:
        components.append(
            ReleaseComponent(
                "rosetta-model",
                "LOCAL_AI_MODEL",
                True,
                "test",
                "approved-model-license",
                True,
                (
                    (
                        file("models/llm/readme.txt")
                        if flatten_full_local_paths
                        else file("models/llm/rosetta.gguf")
                    ),
                ),
            )
        )
    manifest = ReleaseManifest(
        1,
        "0.1.0",
        "test-commit",
        "windows-x86_64",
        sku,
        (BuildToolVersion("python", "3.11"),),
        "NO_INSTALL_DOWNLOADS",
        "PRESERVE_USER_DATA_BY_DEFAULT",
        release_eligible,
        tuple(components),
    )
    return ReleaseTreeVerification(
        manifest,
        tuple(component.component_id for component in components),
        sum(len(component.files) for component in components),
    )


def _runtime(
    tmp_path: Path,
    verification: ReleaseTreeVerification,
    *,
    packaged: bool = True,
) -> tuple[BundledLocalAiRuntime, list[FakeServer], list[Path]]:
    resources = InstallResourceLocator.discover(
        install_root=tmp_path,
        packaged=packaged,
        frozen=False,
    )
    servers: list[FakeServer] = []
    verified_roots: list[Path] = []

    def server_factory(config) -> FakeServer:
        server = FakeServer(config)
        servers.append(server)
        return server

    def verifier(root: Path) -> ReleaseTreeVerification:
        verified_roots.append(root)
        return verification

    runtime = BundledLocalAiRuntime(
        resources,
        server_factory=server_factory,
        tree_verifier=verifier,
    )
    return runtime, servers, verified_roots


def test_full_local_tree_is_verified_once_then_server_is_reused(tmp_path: Path) -> None:
    runtime, servers, verified_roots = _runtime(tmp_path, _verification(tmp_path))

    assert runtime.ensure_ready(
        BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
        BUNDLED_LOCAL_MODEL_ALIAS,
    )
    assert runtime.ensure_ready(
        BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
        BUNDLED_LOCAL_MODEL_ALIAS,
    )

    server = servers[0]
    assert verified_roots == [tmp_path]
    assert server.starts == 2
    assert server.config.model_alias == BUNDLED_LOCAL_MODEL_ALIAS
    assert server.config.enable_jinja is True
    assert server.config.reasoning_mode == "off"
    assert server.config.disable_web_ui is True
    assert server.config.host == "127.0.0.1"
    runtime.close()
    runtime.close()
    assert server.closed


def test_failed_close_is_retryable_but_ensure_ready_stays_forbidden(
    tmp_path: Path,
) -> None:
    runtime, servers, _ = _runtime(tmp_path, _verification(tmp_path))
    assert runtime.ensure_ready(
        BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
        BUNDLED_LOCAL_MODEL_ALIAS,
    )
    server = servers[0]
    server.close_failures_remaining = 1

    with pytest.raises(RuntimeError, match="simulated close failure"):
        runtime.close()

    with pytest.raises(LlamaServerConfigurationError, match="lifecycle is closed"):
        runtime.ensure_ready(
            BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
            BUNDLED_LOCAL_MODEL_ALIAS,
        )
    with pytest.raises(LlamaServerConfigurationError, match="lifecycle is closed"):
        runtime.ensure_ready(
            "https://provider.example/v1/chat/completions",
            BUNDLED_LOCAL_MODEL_ALIAS,
        )

    runtime.close()
    runtime.close()

    assert server.close_calls == 2
    assert server.closed


def test_external_endpoint_does_not_verify_or_start_owned_server(tmp_path: Path) -> None:
    runtime, servers, verified_roots = _runtime(tmp_path, _verification(tmp_path))

    assert not runtime.ensure_ready(
        "https://provider.example/v1/chat/completions",
        BUNDLED_LOCAL_MODEL_ALIAS,
    )

    assert verified_roots == []
    assert servers == []
    runtime.close()


@pytest.mark.parametrize(
    ("verification", "message"),
    [
        (_verification(Path("."), sku="BASE"), "not FULL_LOCAL"),
        (
            _verification(Path("."), release_eligible=False),
            "not release eligible",
        ),
        (
            _verification(Path("."), include_model_component=False),
            "components are missing",
        ),
        (
            _verification(Path("."), include_template=False),
            "omits required files",
        ),
    ],
)
def test_ineligible_or_incomplete_full_local_manifest_fails_before_start(
    tmp_path: Path,
    verification: ReleaseTreeVerification,
    message: str,
) -> None:
    runtime, servers, _ = _runtime(tmp_path, verification)

    with pytest.raises(LlamaServerConfigurationError, match=message):
        runtime.ensure_ready(
            BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
            BUNDLED_LOCAL_MODEL_ALIAS,
        )

    assert servers == []
    runtime.close()


def test_full_local_paths_must_belong_to_their_exact_components(
    tmp_path: Path,
) -> None:
    verification = _verification(tmp_path, flatten_full_local_paths=True)
    runtime, servers, _ = _runtime(tmp_path, verification)

    with pytest.raises(
        LlamaServerConfigurationError,
        match=r"omits its required path|wrong component",
    ):
        runtime.ensure_ready(
            BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
            BUNDLED_LOCAL_MODEL_ALIAS,
        )

    assert servers == []
    runtime.close()


def test_ui_availability_uses_the_same_exact_full_local_release_policy(
    tmp_path: Path,
) -> None:
    resources = InstallResourceLocator.discover(
        install_root=tmp_path,
        packaged=True,
        frozen=False,
    )

    assert bundled_local_release_available(resources, _verification(tmp_path))
    assert not bundled_local_release_available(resources, None)
    assert not bundled_local_release_available(
        resources,
        _verification(tmp_path, sku="BASE"),
    )
    assert not bundled_local_release_available(
        resources,
        _verification(tmp_path, include_model_component=False),
    )
    assert not bundled_local_release_available(
        resources,
        _verification(tmp_path, include_template=False),
    )
    assert not bundled_local_release_available(
        resources,
        _verification(tmp_path, flatten_full_local_paths=True),
    )


def test_development_tree_wrong_alias_and_cancellation_fail_closed(tmp_path: Path) -> None:
    verification = _verification(tmp_path)
    runtime, servers, _ = _runtime(tmp_path, verification, packaged=False)
    with pytest.raises(LlamaServerConfigurationError, match="packaged install"):
        runtime.ensure_ready(
            BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
            BUNDLED_LOCAL_MODEL_ALIAS,
        )
    assert servers == []
    runtime.close()

    runtime, servers, _ = _runtime(tmp_path, verification)
    with pytest.raises(LlamaServerConfigurationError, match="fixed model alias"):
        runtime.ensure_ready(BUNDLED_LOCAL_CHAT_COMPLETIONS_URL, "other")
    with pytest.raises(LlamaServerStartupError, match="cancelled"):
        runtime.ensure_ready(
            BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
            BUNDLED_LOCAL_MODEL_ALIAS,
            is_cancelled=lambda: True,
        )
    assert servers == []
    runtime.close()
