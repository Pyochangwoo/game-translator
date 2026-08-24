from __future__ import annotations

from collections.abc import Callable
from threading import Lock, RLock
from typing import Protocol

from game_translator.infrastructure.ai.llama_server import (
    LlamaServer,
    LlamaServerConfig,
    LlamaServerConfigurationError,
    LlamaServerStartupError,
)
from game_translator.infrastructure.config import (
    BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
    BUNDLED_LOCAL_MODEL_ALIAS,
)
from game_translator.infrastructure.packaging.full_local_policy import (
    full_local_component_issues,
)
from game_translator.infrastructure.packaging.manifest import (
    ReleaseTreeVerification,
    verify_release_tree,
)
from game_translator.infrastructure.packaging.resources import InstallResourceLocator

FULL_LOCAL_COMPONENT_IDS = frozenset({"llama-runtime", "rosetta-model"})


class _OwnedServer(Protocol):
    def start(self, *, is_cancelled: Callable[[], bool]) -> str: ...

    def stop(self) -> None: ...

    def close(self) -> None: ...


ServerFactory = Callable[[LlamaServerConfig], _OwnedServer]
TreeVerifier = Callable[..., ReleaseTreeVerification]


def validate_bundled_local_release(
    resources: InstallResourceLocator,
    verification: ReleaseTreeVerification,
    *,
    require_release_eligible: bool = True,
) -> None:
    """Apply the exact manifest policy shared by UI capability and startup."""

    if not isinstance(resources, InstallResourceLocator):
        raise TypeError("resources must be InstallResourceLocator.")
    if not isinstance(verification, ReleaseTreeVerification):
        raise TypeError("verification must be ReleaseTreeVerification.")
    if not isinstance(require_release_eligible, bool):
        raise TypeError("require_release_eligible must be a boolean.")

    manifest = verification.manifest
    if manifest.sku != "FULL_LOCAL":
        raise LlamaServerConfigurationError(
            "The installed release manifest is not FULL_LOCAL."
        )
    if require_release_eligible and not manifest.release_eligible:
        raise LlamaServerConfigurationError(
            "The installed FULL_LOCAL manifest is not release eligible."
        )
    present_ids = set(verification.present_component_ids)
    missing_ids = sorted(FULL_LOCAL_COMPONENT_IDS - present_ids)
    if missing_ids:
        raise LlamaServerConfigurationError(
            "FULL_LOCAL components are missing: " + ", ".join(missing_ids)
        )
    component_issues = full_local_component_issues(manifest)
    if component_issues:
        raise LlamaServerConfigurationError("; ".join(component_issues))
    declared_paths = {
        release_file.path
        for component in manifest.components
        for release_file in component.files
    }
    try:
        required_paths = {
            resources.llama_server_executable.relative_to(
                resources.install_root
            ).as_posix(),
            resources.rosetta_model.relative_to(resources.install_root).as_posix(),
            resources.rosetta_template.relative_to(resources.install_root).as_posix(),
        }
    except ValueError:
        raise LlamaServerConfigurationError(
            "Bundled local resources must remain inside the install root."
        ) from None
    missing_paths = sorted(required_paths - declared_paths)
    if missing_paths:
        raise LlamaServerConfigurationError(
            "FULL_LOCAL manifest omits required files: " + ", ".join(missing_paths)
        )


def bundled_local_release_available(
    resources: InstallResourceLocator,
    verification: ReleaseTreeVerification | None,
) -> bool:
    """Return whether a verified release may expose the bundled-local UI."""

    if verification is None:
        return False
    try:
        validate_bundled_local_release(resources, verification)
    except LlamaServerConfigurationError:
        return False
    return True


class BundledLocalAiRuntime:
    """Lazily verify and own the FULL_LOCAL llama-server component."""

    def __init__(
        self,
        resources: InstallResourceLocator,
        *,
        server_factory: ServerFactory = LlamaServer,
        tree_verifier: TreeVerifier = verify_release_tree,
        require_release_eligible: bool = True,
        gpu_layers: int = 99,
    ) -> None:
        if not isinstance(resources, InstallResourceLocator):
            raise TypeError("resources must be InstallResourceLocator.")
        if not callable(server_factory) or not callable(tree_verifier):
            raise TypeError("server_factory and tree_verifier must be callable.")
        if not isinstance(require_release_eligible, bool):
            raise TypeError("require_release_eligible must be a boolean.")
        if isinstance(gpu_layers, bool) or not isinstance(gpu_layers, int):
            raise TypeError("gpu_layers must be an integer.")
        if gpu_layers < 0:
            raise ValueError("gpu_layers must be non-negative.")
        self._resources = resources
        self._tree_verifier = tree_verifier
        self._require_release_eligible = require_release_eligible
        self._server_factory = server_factory
        self._server_config = LlamaServerConfig(
            executable_path=resources.llama_server_executable,
            model_path=resources.rosetta_model,
            model_alias=BUNDLED_LOCAL_MODEL_ALIAS,
            chat_template_path=resources.rosetta_template,
            enable_jinja=True,
            reasoning_mode="off",
            disable_web_ui=True,
            flash_attention="on",
            host="127.0.0.1",
            port=18080,
            context_size=2048,
            gpu_layers=gpu_layers,
            parallel_slots=1,
        )
        self._server: _OwnedServer | None = None
        self._verified = False
        self._close_requested = False
        self._closed = False
        self._lock = RLock()
        self._close_lock = Lock()

    def ensure_ready(
        self,
        chat_completions_url: str,
        model: str,
        *,
        is_cancelled: Callable[[], bool] = lambda: False,
    ) -> bool:
        """Start the owned endpoint only when the request targets its fixed identity."""

        if not isinstance(chat_completions_url, str) or not isinstance(model, str):
            raise TypeError("chat_completions_url and model must be strings.")
        if not callable(is_cancelled):
            raise TypeError("is_cancelled must be callable.")
        with self._lock:
            if self._close_requested:
                raise LlamaServerConfigurationError(
                    "The bundled local AI lifecycle is closed."
                )
        if chat_completions_url != BUNDLED_LOCAL_CHAT_COMPLETIONS_URL:
            return False
        if model != BUNDLED_LOCAL_MODEL_ALIAS:
            raise LlamaServerConfigurationError(
                "The bundled endpoint requires its fixed model alias."
            )
        if is_cancelled():
            raise LlamaServerStartupError("llama-server startup was cancelled.")

        with self._lock:
            if self._close_requested:
                raise LlamaServerConfigurationError(
                    "The bundled local AI lifecycle is closed."
                )
            if not self._resources.packaged:
                raise LlamaServerConfigurationError(
                    "Bundled local AI is available only from a packaged install."
                )
            if not self._verified:
                verification = self._tree_verifier(self._resources.install_root)
                self._validate_verification(verification)
                self._verified = True
            if self._server is None:
                self._server = self._server_factory(self._server_config)
            server = self._server
        server.start(is_cancelled=is_cancelled)
        if is_cancelled():
            server.stop()
            raise LlamaServerStartupError("llama-server startup was cancelled.")
        with self._lock:
            if self._close_requested:
                server.stop()
                raise LlamaServerStartupError("llama-server startup was cancelled.")
        return True

    def _validate_verification(self, verification: ReleaseTreeVerification) -> None:
        validate_bundled_local_release(
            self._resources,
            verification,
            require_release_eligible=self._require_release_eligible,
        )

    def close(self) -> None:
        with self._close_lock:
            with self._lock:
                if self._closed:
                    return
                self._close_requested = True
                server = self._server
            if server is not None:
                server.close()
            with self._lock:
                self._closed = True


__all__ = [
    "FULL_LOCAL_COMPONENT_IDS",
    "BundledLocalAiRuntime",
    "bundled_local_release_available",
    "validate_bundled_local_release",
]
