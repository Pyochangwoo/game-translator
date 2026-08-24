from __future__ import annotations

import sys
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from importlib.util import find_spec
from threading import Event, Lock, Thread
from time import monotonic_ns, perf_counter_ns
from uuid import uuid4

from PySide6.QtCore import (
    QCoreApplication,
    QEvent,
    QObject,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtWidgets import QApplication
from sqlalchemy import Engine

from game_translator.application.auto_translation import (
    DetectedRegionText,
)
from game_translator.application.context import DialogueContextBuffer
from game_translator.application.dashboard import LearningDashboardQuery
from game_translator.application.hotkeys import HotkeyConfiguration
from game_translator.application.learning_persistence import (
    FastPersistenceOutcome,
    FastTranslationPersistence,
    SerializedLearningWriter,
)
from game_translator.application.ports.context_settings import ContextSettingsRepository
from game_translator.application.ports.secrets import SecretStore
from game_translator.application.ports.translation import ChatGenerationOptions
from game_translator.application.progressive_enrichment import (
    ProgressiveEnrichmentScheduler,
)
from game_translator.application.structured_enrichment import (
    SafeStructuredRepairFactory,
    StructuredEnrichmentWorkFactory,
)
from game_translator.application.translation_cache import (
    FastCacheScope,
    TranslationCacheService,
)
from game_translator.application.translation_settings import (
    ManageProfileTranslationSettings,
    TranslationSettingsDefaults,
)
from game_translator.application.translation_settings_facade import (
    SecretUpdate,
    SecretUpdateKind,
    TranslationSettingsFacade,
)
from game_translator.application.translation_settings_runtime import (
    ActiveTranslationSettings,
)
from game_translator.application.use_cases import (
    AiConnectionProbeResult,
    CaptureGameRegion,
    DefaultRegionTranslationPreviewSink,
    DefaultRegionTranslationRequest,
    DefaultRegionTranslationResult,
    DefaultRegionTranslationStatus,
    ManageGameProfiles,
    ManageHotkeys,
    PreviewProfileRegion,
    ProbeAiConnection,
    ProfileRegionPreview,
    RecognizeText,
    TrackGameWindow,
    TranslateDefaultRegion,
    TranslatePlain,
)
from game_translator.application.use_cases.manage_overlay import ManageOverlaySettings
from game_translator.application.use_cases.translate_profile_regions import (
    EnrichmentQueue,
    ProfileTranslationProgressSink,
    ProfileTranslationRequest,
    ProfileTranslationResult,
    ProfileTranslationScope,
    ProfileTranslationStatus,
    TranslateProfileRegions,
)
from game_translator.application.use_cases.translate_structured import (
    TranslateStructured,
)
from game_translator.domain.context import (
    ContextRecordOutcome,
    ContextSelection,
    ContextSentence,
    ContextSettings,
)
from game_translator.domain.errors import CapabilityUnavailable
from game_translator.domain.models import GameWindow, NormalizedRect
from game_translator.domain.ocr import (
    OcrModelVariant,
    OcrPreprocessOptions,
    OcrRecognitionOptions,
)
from game_translator.domain.profile import GameProfile, OcrRegion
from game_translator.domain.text_source import MelonDsEndpoint, RegionTextSource
from game_translator.domain.translation import (
    RegionSentenceCorrelation,
    TranslationCorrelation,
    TranslationResult,
    TranslationStage,
)
from game_translator.domain.translation_settings import (
    AiProviderKind,
    AiProviderProfile,
    ProfileTranslationSettings,
)
from game_translator.infrastructure.ai import (
    BundledLocalAiRuntime,
    OpenAiCompatibleStreamClient,
    OpenAiTokenLimitField,
    PydanticStructuredOutputCodec,
    bundled_local_release_available,
)
from game_translator.infrastructure.ai.structured_enrichment_worker import (
    StructuredEnrichmentWorker,
    TransportCompatibleStructuredExecutor,
)
from game_translator.infrastructure.auto_translation import AutoTranslationMonitor
from game_translator.infrastructure.config import (
    AiProviderMode,
    AiSettings,
    AppPaths,
    JsonSettingsStore,
)
from game_translator.infrastructure.logging import LoggingRuntime, configure_logging
from game_translator.infrastructure.native import SystemNativeCapabilities
from game_translator.infrastructure.native.factory import (
    create_capture_provider,
    create_global_hotkey_registrar,
    create_window_catalog,
)
from game_translator.infrastructure.native.windows.overlay import (
    WindowsOverlayStyleAdapter,
)
from game_translator.infrastructure.native.windows.selector_input import (
    WindowsRegionSelectorInputSource,
)
from game_translator.infrastructure.ocr.capabilities import PaddleOcrCapabilities
from game_translator.infrastructure.ocr.factory import create_ocr_provider
from game_translator.infrastructure.ocr.preprocess import OpenCvOcrPreprocessor
from game_translator.infrastructure.overlay import SessionTextReplacementCleaner
from game_translator.infrastructure.packaging.manifest import (
    ReleaseTreeVerification,
    verify_release_tree,
)
from game_translator.infrastructure.packaging.resources import InstallResourceLocator
from game_translator.infrastructure.persistence import (
    FileProfilePreviewStore,
    SqlAlchemyContextSettingsRepository,
    SqlAlchemyDashboardRepository,
    SqlAlchemyHotkeyRepository,
    SqlAlchemyLearningRepository,
    SqlAlchemyOverlaySettingsRepository,
    SqlAlchemyProfileRepository,
    SqlAlchemyTranslationSettingsRepository,
    create_sqlite_engine,
    initialize_database,
)
from game_translator.infrastructure.secrets import WindowsCredentialStore
from game_translator.infrastructure.text_source import MelonDsTextSourceProvider
from game_translator.presentation.qt import MainWindow, TrayController
from game_translator.presentation.qt.dashboard_date import (
    build_dashboard_query_request,
)
from game_translator.presentation.qt.learning_dashboard_controller import (
    LearningDashboardController,
)
from game_translator.presentation.qt.main_presenter import MainPresenter

_FULL_CLIENT_FALLBACK_REGION = NormalizedRect(x=0, y=0, width=1, height=1)
_HOTKEY_WORKER_TIMEOUT_SECONDS = 6.0
_STRUCTURED_PROVIDER_TIMEOUT_SECONDS = 30.0


def _read_profile_api_key(
    profile: AiProviderProfile,
    secret_store: SecretStore | None,
) -> str | None:
    """Read credentials only for user-owned external Provider snapshots."""

    if not isinstance(profile, AiProviderProfile):
        raise TypeError("profile must be AiProviderProfile.")
    if profile.provider is AiProviderKind.LOCAL_BUNDLED:
        return None
    if secret_store is None or not secret_store.available:
        return None
    return secret_store.read(profile.credential_id)


def _profile_probe_api_key(
    profile: AiProviderProfile,
    secret_update: SecretUpdate,
    secret_store: SecretStore | None,
) -> str | None:
    """Resolve a probe secret while keeping bundled-local requests credential-free."""

    if not isinstance(profile, AiProviderProfile):
        raise TypeError("profile must be AiProviderProfile.")
    if not isinstance(secret_update, SecretUpdate):
        raise TypeError("secret_update must be SecretUpdate.")
    if profile.provider is AiProviderKind.LOCAL_BUNDLED:
        return None
    if secret_update.kind is SecretUpdateKind.REPLACE:
        return secret_update.secret
    if secret_update.kind is SecretUpdateKind.CLEAR:
        return None
    return _read_profile_api_key(profile, secret_store)


class _HotkeyBridge(QObject):
    """Marshal callbacks from the native message pump onto the Qt event queue."""

    triggered = Signal(object)


class _AutoTranslationBridge(QObject):
    detected = Signal(object)


class _EnrichmentBridge(QObject):
    """Queue low-priority worker events onto the Qt application thread."""

    committed = Signal(object, object)
    progressed = Signal(object)


def _run_hotkey_worker(
    operation: Callable[[], object],
    *,
    thread_name: str,
) -> object:
    """Run bounded hotkey DB/native work outside the Qt application thread."""

    completed = Event()
    results: list[object] = []
    errors: list[BaseException] = []

    def run() -> None:
        try:
            results.append(operation())
        except BaseException as error:
            errors.append(error)
        finally:
            completed.set()

    thread = Thread(target=run, name=thread_name, daemon=True)
    thread.start()
    if not completed.wait(_HOTKEY_WORKER_TIMEOUT_SECONDS):
        raise TimeoutError("The hotkey operation did not finish in time.")
    thread.join(timeout=0)
    if errors:
        raise errors[0]
    return results[0] if results else None


def _phase6_ocr_modules_available() -> tuple[bool, str]:
    """Check package presence without importing Paddle on the Qt startup thread."""

    try:
        missing = tuple(
            name for name in ("paddle", "paddleocr") if find_spec(name) is None
        )
    except (ImportError, ModuleNotFoundError, ValueError):
        return False, "OCR 설치 상태를 확인할 수 없습니다."
    if missing:
        return False, "OCR 실행 모듈이 설치되어 있지 않습니다."
    return True, ""


def _probe_external_ai(
    settings: AiSettings,
    is_cancelled: Callable[[], bool],
) -> AiConnectionProbeResult:
    """Probe one externally managed endpoint without owning its server process."""
    with OpenAiCompatibleStreamClient(
        chat_completions_url=settings.chat_completions_url,
        model=settings.model,
        timeout_seconds=settings.timeout_seconds,
    ) as provider:
        return ProbeAiConnection(provider).execute(is_cancelled=is_cancelled)


class _RuntimeDialogueContext:
    """Keep the active Profile/settings pair and memory history behind one lock."""

    def __init__(
        self,
        repository: ContextSettingsRepository,
        session_id: str,
        *,
        report_error: Callable[[str, Exception], None],
        clock_ns: Callable[[], int] = monotonic_ns,
        session_id_factory: Callable[[], str] = lambda: str(uuid4()),
        session_ended: Callable[[str], object] | None = None,
    ) -> None:
        for method_name in ("load", "save", "delete"):
            if not callable(getattr(repository, method_name, None)):
                raise TypeError(
                    "repository must implement the ContextSettingsRepository contract."
                )
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id must be non-empty text.")
        if not callable(report_error):
            raise TypeError("report_error must be callable.")
        if not callable(clock_ns) or not callable(session_id_factory):
            raise TypeError("clock_ns and session_id_factory must be callable.")
        if session_ended is not None and not callable(session_ended):
            raise TypeError("session_ended must be callable or None.")
        self._repository = repository
        self._session_id = session_id
        self._report_error = report_error
        self._clock_ns = clock_ns
        self._session_id_factory = session_id_factory
        self._session_ended = session_ended
        self._buffer = DialogueContextBuffer()
        self._lock = Lock()
        self._snapshot: tuple[str, ContextSettings] | None = None
        self._active_profile_id: str | None = None
        self._activated = False

    @property
    def session_id(self) -> str:
        with self._lock:
            return self._session_id

    def current_settings(self, profile_id: str) -> ContextSettings:
        with self._lock:
            snapshot = self._snapshot
            if snapshot is None or snapshot[0] != profile_id:
                raise ValueError("The Context settings Profile is not active.")
            return snapshot[1]

    def activate(self, profile: GameProfile | None) -> None:
        if profile is not None and not isinstance(profile, GameProfile):
            raise TypeError("profile must be GameProfile or None.")
        loaded_settings: ContextSettings | None = None
        load_error: Exception | None = None
        if profile is not None:
            try:
                loaded_settings = self._repository.load(profile.id)
                if not isinstance(loaded_settings, ContextSettings):
                    raise TypeError(
                        "Context settings repository must return ContextSettings."
                    )
            except Exception as error:
                load_error = error
                loaded_settings = ContextSettings(enabled=False)

        ended_session_id: str | None = None
        with self._lock:
            profile_id = None if profile is None else profile.id
            if self._activated and profile_id != self._active_profile_id:
                if self._active_profile_id is not None:
                    ended_session_id = self._session_id
                if profile_id is not None:
                    next_session_id = self._session_id_factory()
                    if not isinstance(next_session_id, str) or not next_session_id.strip():
                        raise ValueError(
                            "session_id_factory must return non-empty text."
                        )
                    self._session_id = next_session_id
            self._activated = True
            self._active_profile_id = profile_id
            self._buffer.activate(
                profile_id,
                self._session_id,
                now_ns=self._clock_ns(),
            )
            self._snapshot = (
                None
                if profile is None
                else (profile.id, loaded_settings or ContextSettings(enabled=False))
            )
        if ended_session_id is not None and self._session_ended is not None:
            try:
                self._session_ended(ended_session_id)
            except Exception as error:
                self._report("Failed to queue the previous learning session end", error)
        if load_error is not None:
            self._report(
                "Failed to load Context settings; Context was disabled for the Profile",
                load_error,
            )

    def select(
        self,
        profile: GameProfile,
        region: OcrRegion,
    ) -> ContextSelection | None:
        if not isinstance(profile, GameProfile):
            raise TypeError("profile must be GameProfile.")
        if not isinstance(region, OcrRegion):
            raise TypeError("region must be OcrRegion.")
        with self._lock:
            snapshot = self._snapshot
            current_region = profile.region(region.id)
            if (
                snapshot is None
                or snapshot[0] != profile.id
                or current_region != region
                or not region.enabled
            ):
                return None
            try:
                return self._buffer.select(
                    profile.id,
                    self._session_id,
                    current_region_type=region.region_type,
                    context_enabled=region.context_enabled,
                    settings=snapshot[1],
                    now_ns=self._clock_ns(),
                )
            except Exception as error:
                self._snapshot = (profile.id, ContextSettings(enabled=False))
                self._report(
                    "Failed to select Dialogue Context; Context was disabled",
                    error,
                )
                return None

    def record(
        self,
        profile: GameProfile,
        region: OcrRegion,
        result: DefaultRegionTranslationResult,
        selection: ContextSelection | None,
        *,
        is_current: Callable[[], bool] | None = None,
    ) -> ContextRecordOutcome | None:
        if is_current is not None and not callable(is_current):
            raise TypeError("is_current must be callable or None.")
        if result.status is not DefaultRegionTranslationStatus.SUCCEEDED:
            return None
        if selection is None or result.source_text is None or result.translation is None:
            return None
        correlated_regions = result.correlation.regions
        if (
            selection.profile_id != profile.id
            or selection.session_id != self._session_id
            or result.correlation.session_id != self._session_id
            or len(correlated_regions) != 1
            or correlated_regions[0].region_id != region.id
        ):
            return ContextRecordOutcome.STALE
        with self._lock:
            snapshot = self._snapshot
            if (
                snapshot is None
                or snapshot[0] != profile.id
                or not snapshot[1].enabled
                or profile.region(region.id) != region
            ):
                return ContextRecordOutcome.STALE
            try:
                return self._buffer.record(
                    ContextSentence(
                        profile_id=profile.id,
                        session_id=self._session_id,
                        capture_group_id=result.correlation.capture_group_id,
                        region_id=region.id,
                        sentence_id=correlated_regions[0].sentence_id,
                        region_type=region.region_type,
                        source_text=result.source_text,
                        translation=result.translation,
                        observed_at_ns=self._clock_ns(),
                        region_enabled=region.enabled,
                        context_enabled=region.context_enabled,
                    ),
                    expected_generation=selection.generation,
                    is_current=is_current,
                )
            except Exception as error:
                self._snapshot = (profile.id, ContextSettings(enabled=False))
                self._report(
                    "Failed to record Dialogue Context; Context was disabled",
                    error,
                )
                return None

    def reset(self, profile_id: str) -> int:
        with self._lock:
            snapshot = self._snapshot
            if snapshot is None or snapshot[0] != profile_id:
                raise ValueError("The Context reset Profile is not active.")
            return self._buffer.reset(
                profile_id,
                self._session_id,
                now_ns=self._clock_ns(),
            )

    def apply_settings(self, profile_id: str, settings: ContextSettings) -> None:
        if not isinstance(profile_id, str) or not profile_id:
            raise ValueError("profile_id must be non-empty text.")
        if not isinstance(settings, ContextSettings):
            raise TypeError("settings must be ContextSettings.")
        with self._lock:
            snapshot = self._snapshot
            if snapshot is None or snapshot[0] != profile_id:
                return
            self._snapshot = (profile_id, settings)
            self._buffer.reset(
                profile_id,
                self._session_id,
                now_ns=self._clock_ns(),
            )

    def _report(self, message: str, error: Exception) -> None:
        with suppress(Exception):
            self._report_error(message, error)


class _QueuedEnrichmentOverlaySink:
    def __init__(self, bridge: _EnrichmentBridge) -> None:
        if not isinstance(bridge, _EnrichmentBridge):
            raise TypeError("bridge must be _EnrichmentBridge.")
        self._bridge = bridge

    def commit(
        self,
        correlation: TranslationCorrelation,
        result: TranslationResult,
    ) -> None:
        self._bridge.committed.emit(correlation, result)


class _ProfileTranslationRuntime:
    """Create one fast provider per Profile action on the presenter worker thread."""

    def __init__(
        self,
        settings_provider: Callable[..., ProfileTranslationSettings | AiSettings],
        capture_game_region: CaptureGameRegion,
        recognize_text: Callable[[], RecognizeText],
        context_runtime: _RuntimeDialogueContext,
        enrichment_queue: EnrichmentQueue,
        *,
        text_source_provider: MelonDsTextSourceProvider | None = None,
        fast_persistence_sink: Callable[
            [FastTranslationPersistence],
            FastPersistenceOutcome,
        ]
        | None = None,
        translation_cache: TranslationCacheService | None = None,
        secret_store: SecretStore | None = None,
        ensure_ai_ready: Callable[
            [AiProviderKind, str, str, Callable[[], bool]],
            object,
        ]
        | None = None,
    ) -> None:
        if not callable(settings_provider) or not callable(recognize_text):
            raise TypeError("settings_provider and recognize_text must be callable.")
        if not isinstance(capture_game_region, CaptureGameRegion):
            raise TypeError("capture_game_region must be CaptureGameRegion.")
        if not isinstance(context_runtime, _RuntimeDialogueContext):
            raise TypeError("context_runtime must be _RuntimeDialogueContext.")
        if any(
            not callable(getattr(enrichment_queue, method_name, None))
            for method_name in (
                "begin_group",
                "enqueue",
                "seal_group",
                "abort_group",
            )
        ):
            raise TypeError("enrichment_queue must implement EnrichmentQueue.")
        self._settings_provider = settings_provider
        self._capture_game_region = capture_game_region
        self._recognize_text = recognize_text
        self._context_runtime = context_runtime
        self._enrichment_queue = enrichment_queue
        self._text_source_provider = text_source_provider
        if fast_persistence_sink is not None and not callable(fast_persistence_sink):
            raise TypeError("fast_persistence_sink must be callable or None.")
        self._fast_persistence_sink = fast_persistence_sink
        if translation_cache is not None and not isinstance(
            translation_cache,
            TranslationCacheService,
        ):
            raise TypeError("translation_cache must be TranslationCacheService or None.")
        self._translation_cache = translation_cache
        self._secret_store = secret_store
        if ensure_ai_ready is not None and not callable(ensure_ai_ready):
            raise TypeError("ensure_ai_ready must be callable or None.")
        self._ensure_ai_ready = ensure_ai_ready
        self._lock = Lock()
        self._active: TranslateProfileRegions | None = None

    def cancel_active(self) -> bool:
        with self._lock:
            coordinator = self._active
            self._active = None
        coordinator_cancelled = (
            coordinator is not None and coordinator.cancel_active()
        )
        source_cancelled = (
            self._text_source_provider.cancel_active()
            if self._text_source_provider is not None
            else False
        )
        return source_cancelled or coordinator_cancelled

    def execute(
        self,
        window: GameWindow,
        profile: GameProfile,
        scope: ProfileTranslationScope,
        selected_region_id: str | None,
        is_cancelled: Callable[[], bool],
        is_current: Callable[[str], bool],
        progress_sink: ProfileTranslationProgressSink,
    ) -> ProfileTranslationResult:
        settings = self._resolve_settings(profile.id)
        if isinstance(settings, ProfileTranslationSettings):
            fast_ai = settings.fast_ai
            if not fast_ai.enabled:
                raise ValueError("The Profile fast translation provider is disabled.")
            ai_url = fast_ai.base_url
            ai_model = fast_ai.model
            ai_timeout = fast_ai.timeout_ms / 1_000
            ai_provider = fast_ai.provider.value
            ai_temperature = fast_ai.temperature
            ai_tokens = fast_ai.max_new_tokens
            token_limit_field = OpenAiTokenLimitField(
                fast_ai.token_limit_field.value
            )
            api_key = self._read_secret(fast_ai)
            ai_provider_kind = fast_ai.provider
        else:
            if settings.provider_mode is AiProviderMode.DISABLED:
                raise ValueError("Profile translation requires an enabled AI provider.")
            ai_url = settings.chat_completions_url
            ai_model = settings.model
            ai_timeout = settings.timeout_seconds
            ai_provider = settings.provider_mode.value
            ai_temperature = 0.7
            ai_tokens = 64
            token_limit_field = OpenAiTokenLimitField.MAX_COMPLETION_TOKENS
            api_key = None
            ai_provider_kind = (
                AiProviderKind.LOCAL_BUNDLED
                if settings.provider_mode is AiProviderMode.LOCAL_BUNDLED
                else AiProviderKind.OPENAI_COMPATIBLE
            )
        if self._ensure_ai_ready is not None:
            self._ensure_ai_ready(
                ai_provider_kind,
                ai_url,
                ai_model,
                is_cancelled,
            )
        with OpenAiCompatibleStreamClient(
            chat_completions_url=ai_url,
            model=ai_model,
            api_key=api_key,
            timeout_seconds=ai_timeout,
            token_limit_field=token_limit_field,
        ) as provider:
            coordinator = TranslateProfileRegions(
                TranslateDefaultRegion(
                    self._capture_game_region,
                    self._recognize_text,
                    TranslatePlain(
                        provider,
                        generation_options=ChatGenerationOptions(
                            temperature=ai_temperature,
                            max_new_tokens=ai_tokens,
                        ),
                    ),
                    text_source_provider=self._text_source_provider,
                    translation_cache=self._translation_cache,
                    cache_scope_resolver=(
                        None
                        if self._translation_cache is None
                        else lambda region_id: FastCacheScope(
                            profile_id=profile.id,
                            region_type=profile.region(region_id).region_type,  # type: ignore[union-attr]
                            provider=ai_provider,
                            model=ai_model,
                            temperature=ai_temperature,
                            max_new_tokens=ai_tokens,
                        )
                    ),
                )
            )
            return self._execute_coordinator(
                coordinator,
                window,
                profile,
                scope,
                selected_region_id,
                is_cancelled,
                is_current,
                progress_sink,
                settings,
                detected_text=None,
            )

    def execute_detected(
        self,
        window: GameWindow,
        profile: GameProfile,
        detected_text: DetectedRegionText,
        is_cancelled: Callable[[], bool],
        is_current: Callable[[str], bool],
        progress_sink: ProfileTranslationProgressSink,
    ) -> ProfileTranslationResult:
        if not isinstance(detected_text, DetectedRegionText):
            raise TypeError("detected_text must be DetectedRegionText.")
        settings = self._resolve_settings(profile.id)
        if isinstance(settings, ProfileTranslationSettings):
            fast_ai = settings.fast_ai
            if not fast_ai.enabled:
                raise ValueError("The Profile fast translation provider is disabled.")
            ai_url = fast_ai.base_url
            ai_model = fast_ai.model
            ai_timeout = fast_ai.timeout_ms / 1_000
            ai_provider = fast_ai.provider.value
            ai_temperature = fast_ai.temperature
            ai_tokens = fast_ai.max_new_tokens
            token_limit_field = OpenAiTokenLimitField(
                fast_ai.token_limit_field.value
            )
            api_key = self._read_secret(fast_ai)
            ai_provider_kind = fast_ai.provider
        else:
            if settings.provider_mode is AiProviderMode.DISABLED:
                raise ValueError("Automatic translation requires an enabled AI provider.")
            ai_url = settings.chat_completions_url
            ai_model = settings.model
            ai_timeout = settings.timeout_seconds
            ai_provider = settings.provider_mode.value
            ai_temperature = 0.7
            ai_tokens = 64
            token_limit_field = OpenAiTokenLimitField.MAX_COMPLETION_TOKENS
            api_key = None
            ai_provider_kind = (
                AiProviderKind.LOCAL_BUNDLED
                if settings.provider_mode is AiProviderMode.LOCAL_BUNDLED
                else AiProviderKind.OPENAI_COMPATIBLE
            )
        if self._ensure_ai_ready is not None:
            self._ensure_ai_ready(
                ai_provider_kind,
                ai_url,
                ai_model,
                is_cancelled,
            )
        with OpenAiCompatibleStreamClient(
            chat_completions_url=ai_url,
            model=ai_model,
            api_key=api_key,
            timeout_seconds=ai_timeout,
            token_limit_field=token_limit_field,
        ) as provider:
            coordinator = TranslateProfileRegions(
                TranslateDefaultRegion(
                    self._capture_game_region,
                    self._recognize_text,
                    TranslatePlain(
                        provider,
                        generation_options=ChatGenerationOptions(
                            temperature=ai_temperature,
                            max_new_tokens=ai_tokens,
                        ),
                    ),
                    text_source_provider=self._text_source_provider,
                    translation_cache=self._translation_cache,
                    cache_scope_resolver=(
                        None
                        if self._translation_cache is None
                        else lambda region_id: FastCacheScope(
                            profile_id=profile.id,
                            region_type=profile.region(region_id).region_type,  # type: ignore[union-attr]
                            provider=ai_provider,
                            model=ai_model,
                            temperature=ai_temperature,
                            max_new_tokens=ai_tokens,
                        )
                    ),
                )
            )
            return self._execute_coordinator(
                coordinator,
                window,
                profile,
                ProfileTranslationScope.DEFAULT,
                None,
                is_cancelled,
                is_current,
                progress_sink,
                settings,
                detected_text=detected_text,
            )

    def _execute_coordinator(
        self,
        coordinator: TranslateProfileRegions,
        window: GameWindow,
        profile: GameProfile,
        scope: ProfileTranslationScope,
        selected_region_id: str | None,
        is_cancelled: Callable[[], bool],
        is_current: Callable[[str], bool],
        progress_sink: ProfileTranslationProgressSink,
        settings: ProfileTranslationSettings | AiSettings,
        *,
        detected_text: DetectedRegionText | None,
    ) -> ProfileTranslationResult:
        with self._lock:
            previous = self._active
            self._active = coordinator
        if previous is not None:
            previous.cancel_active()

        def record_context(
            region: OcrRegion,
            result: DefaultRegionTranslationResult,
            selection: ContextSelection | None,
        ) -> None:
            self._context_runtime.record(
                profile,
                region,
                result,
                selection,
                is_current=lambda: (
                    not is_cancelled()
                    and is_current(result.correlation.capture_group_id)
                ),
            )

        def record_fast(
            region: OcrRegion,
            result: DefaultRegionTranslationResult,
            selection: ContextSelection | None,
        ) -> bool:
            if self._fast_persistence_sink is None:
                return True
            outcome = self._fast_persistence_sink(
                FastTranslationPersistence(
                    profile_id=profile.id,
                    game_id=profile.game_id,
                    region_type=region.region_type,
                    requested_text_source=region.text_source.kind,
                    provider=(
                        settings.fast_ai.provider.value
                        if isinstance(settings, ProfileTranslationSettings)
                        else settings.provider_mode.value
                    ),
                    model=(
                        settings.fast_ai.model
                        if isinstance(settings, ProfileTranslationSettings)
                        else settings.model
                    ),
                    result=replace(result, visual_snapshot=None),
                    context_selection=selection,
                )
            )
            return outcome is FastPersistenceOutcome.ADDED

        try:
            result = coordinator.execute(
                ProfileTranslationRequest(
                    window=window,
                    profile=profile,
                    session_id=self._context_runtime.session_id,
                    scope=scope,
                    selected_region_id=selected_region_id,
                    glossary_snapshot=(
                        settings.glossary.snapshot()
                        if isinstance(settings, ProfileTranslationSettings)
                        else None
                    ),
                    detected_texts=(
                        ()
                        if detected_text is None
                        else ((profile.default_region.id, detected_text),)
                    ),
                ),
                is_cancelled=is_cancelled,
                is_current=is_current,
                progress_sink=progress_sink,
                enrichment_queue=self._enrichment_queue,
                context_selector=lambda region: self._context_runtime.select(
                    profile,
                    region,
                ),
                context_recorder=record_context,
                fast_persistence_recorder=(
                    None if self._fast_persistence_sink is None else record_fast
                ),
            )
            if result.status in {
                ProfileTranslationStatus.CANCELLED,
                ProfileTranslationStatus.STALE,
            }:
                with self._lock:
                    if self._active is coordinator:
                        self._active = None
            return result
        except Exception:
            coordinator.cancel_active()
            raise

    def _read_secret(self, profile: AiProviderProfile) -> str | None:
        return _read_profile_api_key(profile, self._secret_store)

    def _resolve_settings(
        self,
        profile_id: str,
    ) -> ProfileTranslationSettings | AiSettings:
        try:
            settings = self._settings_provider(profile_id)
        except TypeError as first_error:
            try:
                settings = self._settings_provider()
            except TypeError:
                raise first_error from None
        if not isinstance(settings, (ProfileTranslationSettings, AiSettings)):
            raise TypeError(
                "settings_provider must return ProfileTranslationSettings or AiSettings."
            )
        return settings


def _translate_default_profile_region(
    settings: AiSettings,
    capture_game_region: CaptureGameRegion,
    recognize_text: RecognizeText | Callable[[], RecognizeText],
    window: GameWindow,
    *,
    profile: GameProfile | None = None,
    target_region: OcrRegion | None = None,
    session_id: str,
    is_cancelled: Callable[[], bool],
    is_current: Callable[[], bool],
    preview_sink: DefaultRegionTranslationPreviewSink,
    context_runtime: _RuntimeDialogueContext | None = None,
    text_source_provider: MelonDsTextSourceProvider | None = None,
    fast_persistence_sink: Callable[
        [FastTranslationPersistence],
        FastPersistenceOutcome,
    ]
    | None = None,
    translation_cache: TranslationCacheService | None = None,
    profile_translation_settings: ProfileTranslationSettings | None = None,
    secret_store: SecretStore | None = None,
    ensure_ai_ready: Callable[
        [AiProviderKind, str, str, Callable[[], bool]],
        object,
    ]
    | None = None,
) -> DefaultRegionTranslationResult:
    """Run one saved default region, with the Phase 6 full-client fallback."""

    started_ns = perf_counter_ns()
    matching_profile = (
        profile
        if profile is not None and profile.matcher.matches_stable_identity(window)
        else None
    )
    phase15_settings = (
        profile_translation_settings
        if matching_profile is not None
        and profile_translation_settings is not None
        and profile_translation_settings.profile_id == matching_profile.id
        else None
    )
    if phase15_settings is None:
        if settings.provider_mode is AiProviderMode.DISABLED:
            raise ValueError("Phase 6 translation requires an enabled AI provider.")
    elif not phase15_settings.fast_ai.enabled:
        raise ValueError("The Profile fast translation provider is disabled.")
    if target_region is not None:
        if matching_profile is None:
            raise ValueError("A selected Region requires the matching active Profile.")
        current_region = matching_profile.region(target_region.id)
        if current_region != target_region or not current_region.enabled:
            raise ValueError("The selected Region is stale or disabled.")
        selected_region = current_region
    else:
        selected_region = (
            None if matching_profile is None else matching_profile.default_region
        )
    region_id = (
        "phase6-full-client" if selected_region is None else selected_region.id
    )
    region = (
        _FULL_CLIENT_FALLBACK_REGION
        if selected_region is None
        else selected_region.rect
    )
    ocr_options = (
        OcrRecognitionOptions(
            model=OcrModelVariant.TINY,
            confidence_threshold=0.2,
            preprocess=OcrPreprocessOptions(
                scale=1.5,
                grayscale=False,
            ),
        )
        if selected_region is None
        else selected_region.ocr_options
    )
    context_selection = (
        None
        if context_runtime is None
        or matching_profile is None
        or selected_region is None
        else context_runtime.select(matching_profile, selected_region)
    )
    correlation = TranslationCorrelation(
        request_id=str(uuid4()),
        capture_group_id=str(uuid4()),
        session_id=session_id,
        stage=TranslationStage.STAGE_1,
        regions=(
            RegionSentenceCorrelation(
                region_id=region_id,
                sentence_id=str(uuid4()),
            ),
        ),
    )
    request = DefaultRegionTranslationRequest(
        window=window,
        region=region,
        correlation=correlation,
        ocr_options=ocr_options,
        glossary_snapshot=(
            None
            if phase15_settings is None
            else phase15_settings.glossary.snapshot()
        ),
        context_selection=context_selection,
        text_source=(
            selected_region.text_source
            if selected_region is not None
            else RegionTextSource()
        ),
        melon_ds_endpoint=(
            matching_profile.melon_ds_endpoint
            if matching_profile is not None
            else None
        ),
    )
    ai_url = (
        settings.chat_completions_url
        if phase15_settings is None
        else phase15_settings.fast_ai.base_url
    )
    ai_model = settings.model if phase15_settings is None else phase15_settings.fast_ai.model
    ai_timeout = (
        settings.timeout_seconds
        if phase15_settings is None
        else phase15_settings.fast_ai.timeout_ms / 1_000
    )
    ai_provider = (
        settings.provider_mode.value
        if phase15_settings is None
        else phase15_settings.fast_ai.provider.value
    )
    ai_provider_kind = (
        (
            AiProviderKind.LOCAL_BUNDLED
            if settings.provider_mode is AiProviderMode.LOCAL_BUNDLED
            else AiProviderKind.OPENAI_COMPATIBLE
        )
        if phase15_settings is None
        else phase15_settings.fast_ai.provider
    )
    ai_generation = (
        None
        if phase15_settings is None
        else ChatGenerationOptions(
            temperature=phase15_settings.fast_ai.temperature,
            max_new_tokens=phase15_settings.fast_ai.max_new_tokens,
        )
    )
    api_key = (
        None
        if phase15_settings is None
        else _read_profile_api_key(phase15_settings.fast_ai, secret_store)
    )
    provider_options: dict[str, object] = {
        "chat_completions_url": ai_url,
        "model": ai_model,
        "timeout_seconds": ai_timeout,
    }
    if phase15_settings is not None:
        provider_options["api_key"] = api_key
        provider_options["token_limit_field"] = OpenAiTokenLimitField(
            phase15_settings.fast_ai.token_limit_field.value
        )
    if ensure_ai_ready is not None:
        if not callable(ensure_ai_ready):
            raise TypeError("ensure_ai_ready must be callable or None.")
        ensure_ai_ready(ai_provider_kind, ai_url, ai_model, is_cancelled)
    with OpenAiCompatibleStreamClient(**provider_options) as provider:
        result = TranslateDefaultRegion(
            capture_game_region,
            recognize_text,
            TranslatePlain(provider, generation_options=ai_generation),
            text_source_provider=text_source_provider,
            translation_cache=(
                translation_cache
                if matching_profile is not None and selected_region is not None
                else None
            ),
            cache_scope_resolver=(
                None
                if translation_cache is None
                or matching_profile is None
                or selected_region is None
                else lambda _region_id: FastCacheScope(
                    profile_id=matching_profile.id,
                    region_type=selected_region.region_type,
                    provider=ai_provider,
                    model=ai_model,
                    temperature=(
                        0.7
                        if phase15_settings is None
                        else phase15_settings.fast_ai.temperature
                    ),
                    max_new_tokens=(
                        64
                        if phase15_settings is None
                        else phase15_settings.fast_ai.max_new_tokens
                    ),
                )
            ),
        ).execute(
            request,
            is_cancelled=is_cancelled,
            is_current=lambda _correlation: is_current(),
            preview_sink=preview_sink,
        )
    completed = replace(
        result,
        timings=replace(
            result.timings,
            total_stage1_ms=(perf_counter_ns() - started_ns) / 1_000_000,
        ),
    )
    if (
        context_runtime is not None
        and matching_profile is not None
        and selected_region is not None
        and completed.status is DefaultRegionTranslationStatus.SUCCEEDED
        and not is_cancelled()
        and is_current()
    ):
        context_runtime.record(
            matching_profile,
            selected_region,
            completed,
            context_selection,
            is_current=lambda: not is_cancelled() and is_current(),
        )
    if (
        fast_persistence_sink is not None
        and matching_profile is not None
        and selected_region is not None
        and completed.status is DefaultRegionTranslationStatus.SUCCEEDED
        and not is_cancelled()
        and is_current()
    ):
        with suppress(Exception):
            fast_persistence_sink(
                FastTranslationPersistence(
                    profile_id=matching_profile.id,
                    game_id=matching_profile.game_id,
                    region_type=selected_region.region_type,
                    requested_text_source=selected_region.text_source.kind,
                    provider=ai_provider,
                    model=ai_model,
                    result=replace(completed, visual_snapshot=None),
                    context_selection=context_selection,
                )
            )
    return completed


@dataclass(slots=True)
class ApplicationRuntime:
    app: QApplication
    window: MainWindow
    tray: TrayController
    presenter: MainPresenter
    dashboard_controller: LearningDashboardController
    enrichment_worker: StructuredEnrichmentWorker | None
    learning_writer: SerializedLearningWriter
    session_id_provider: Callable[[], str]
    hotkeys: ManageHotkeys | None
    selector_input: WindowsRegionSelectorInputSource | None
    text_source_provider: MelonDsTextSourceProvider
    bundled_local_ai: BundledLocalAiRuntime
    engine: Engine
    logging: LoggingRuntime
    owns_application: bool
    auto_translation_monitor: AutoTranslationMonitor | None = None
    _closed: bool = field(default=False, init=False, repr=False)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        _release_resources(
            app=self.app,
            window=self.window,
            tray=self.tray,
            hotkeys=self.hotkeys,
            selector_input=self.selector_input,
            presenter=self.presenter,
            dashboard_controller=self.dashboard_controller,
            auto_translation_monitor=self.auto_translation_monitor,
            enrichment_worker=self.enrichment_worker,
            learning_writer=self.learning_writer,
            session_id_provider=self.session_id_provider,
            text_source_provider=self.text_source_provider,
            bundled_local_ai=self.bundled_local_ai,
            engine=self.engine,
            logging_runtime=self.logging,
            quit_application=self.owns_application,
        )


def _release_resources(
    *,
    app: QApplication | None,
    window: MainWindow | None,
    tray: TrayController | None,
    hotkeys: ManageHotkeys | None,
    selector_input: WindowsRegionSelectorInputSource | None,
    presenter: MainPresenter | None,
    engine: Engine | None,
    logging_runtime: LoggingRuntime | None,
    quit_application: bool,
    enrichment_worker: StructuredEnrichmentWorker | None = None,
    learning_writer: SerializedLearningWriter | None = None,
    session_id_provider: Callable[[], str] | None = None,
    text_source_provider: MelonDsTextSourceProvider | None = None,
    bundled_local_ai: BundledLocalAiRuntime | None = None,
    auto_translation_monitor: AutoTranslationMonitor | None = None,
    dashboard_controller: LearningDashboardController | None = None,
) -> None:
    cleanup_errors: list[tuple[str, Exception]] = []
    host_quit_policy: bool | None = None
    database_safe_to_dispose = True

    def attempt(label: str, operation: Callable[[], object]) -> None:
        try:
            operation()
        except Exception as error:  # cleanup must continue for every owned resource
            cleanup_errors.append((label, error))

    if presenter is not None:
        try:
            database_safe_to_dispose = presenter.close() is not False
        except Exception as error:  # cleanup must continue for every owned resource
            cleanup_errors.append(("presenter", error))
    if dashboard_controller is not None:
        try:
            if not dashboard_controller.close():
                database_safe_to_dispose = False
                cleanup_errors.append(
                    (
                        "learning dashboard",
                        RuntimeError(
                            "learning dashboard did not stop within its bounded join"
                        ),
                    )
                )
        except Exception as error:
            database_safe_to_dispose = False
            cleanup_errors.append(("learning dashboard", error))
    if auto_translation_monitor is not None:
        try:
            if not auto_translation_monitor.close():
                cleanup_errors.append(
                    (
                        "automatic translation monitor",
                        RuntimeError(
                            "automatic translation monitor did not stop within its "
                            "bounded join"
                        ),
                    )
                )
        except Exception as error:
            cleanup_errors.append(("automatic translation monitor", error))
    if text_source_provider is not None:
        attempt(
            "melonDS text source",
            lambda: _run_hotkey_worker(
                text_source_provider.close,
                thread_name="melonds-text-source-shutdown",
            ),
        )
    enrichment_stopped = enrichment_worker is None
    enrichment_close_errors: list[Exception] = []
    if enrichment_worker is not None:
        try:
            enrichment_stopped = enrichment_worker.close()
        except Exception as error:
            enrichment_close_errors.append(error)
    if bundled_local_ai is not None:
        local_ai_close_errors: list[Exception] = []
        for _attempt_number in range(2):
            try:
                bundled_local_ai.close()
            except Exception as error:
                local_ai_close_errors.append(error)
            else:
                local_ai_close_errors.clear()
                break
        cleanup_errors.extend(
            ("bundled local AI", error) for error in local_ai_close_errors
        )
    if enrichment_worker is not None and not enrichment_stopped:
        try:
            enrichment_stopped = enrichment_worker.close()
        except Exception as error:
            enrichment_close_errors.append(error)
    if not enrichment_stopped:
        database_safe_to_dispose = False
        cleanup_errors.extend(
            ("structured enrichment worker", error)
            for error in enrichment_close_errors
        )
        cleanup_errors.append(
            (
                "structured enrichment worker",
                RuntimeError(
                    "structured enrichment worker did not stop after its bounded "
                    "shutdown retries"
                ),
            )
        )
    if learning_writer is not None:
        if session_id_provider is not None:
            attempt(
                "learning session end",
                lambda: learning_writer.close_session(
                    session_id_provider(),
                    ended_at=datetime.now(UTC),
                ),
            )
        try:
            if not learning_writer.close():
                cleanup_errors.append(
                    (
                        "learning database writer",
                        RuntimeError(
                            "learning database writer did not stop within its bounded join"
                        ),
                    )
                )
        except Exception as error:
            cleanup_errors.append(("learning database writer", error))
    if selector_input is not None:
        selector_close = (
            presenter.close_region_selector_input
            if presenter is not None
            else selector_input.close
        )
        attempt(
            "region selector input",
            lambda: _run_hotkey_worker(
                selector_close,
                thread_name="region-selector-input-shutdown",
            ),
        )
    if hotkeys is not None:
        attempt(
            "global hotkeys",
            lambda: _run_hotkey_worker(
                hotkeys.close,
                thread_name="global-hotkey-shutdown",
            ),
        )
    if tray is not None:
        attempt("system tray", tray.stop)
    if app is not None and not quit_application:
        host_quit_policy = app.quitOnLastWindowClosed()
        attempt("host Qt close guard", lambda: app.setQuitOnLastWindowClosed(False))
    if window is not None:
        attempt(
            "window close policy",
            lambda: window.configure_close_policy(tray_available=False),
        )
        attempt("window close", window.close)
        attempt("window deletion", window.deleteLater)
        attempt(
            "window deferred deletion",
            lambda: QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete),
        )
    if quit_application and app is not None:
        attempt("Qt application", app.quit)
    elif app is not None and host_quit_policy is not None:
        attempt(
            "host Qt close policy restore",
            lambda: app.setQuitOnLastWindowClosed(host_quit_policy),
        )
    if engine is not None and database_safe_to_dispose:
        attempt("database engine", engine.dispose)
    elif engine is not None:
        cleanup_errors.append(
            (
                "database engine",
                RuntimeError(
                    "database disposal skipped while a database worker is still active"
                ),
            )
        )

    if cleanup_errors and logging_runtime is not None:
        for label, error in cleanup_errors:
            logging_runtime.logger.error(
                "Failed to release %s during application shutdown",
                label,
                exc_info=(type(error), error, error.__traceback__),
            )
    if logging_runtime is not None:
        with suppress(Exception):
            logging_runtime.close()


def build_runtime(
    paths: AppPaths | None = None,
    *,
    install_resources: InstallResourceLocator | None = None,
    bundled_local_ai: BundledLocalAiRuntime | None = None,
) -> ApplicationRuntime:
    resolved_paths = paths or AppPaths.default()
    resolved_resources = install_resources or InstallResourceLocator.discover()
    if not isinstance(resolved_resources, InstallResourceLocator):
        raise TypeError("install_resources must be InstallResourceLocator or None.")
    release_verification: ReleaseTreeVerification | None = None
    if resolved_resources.packaged:
        release_verification = verify_release_tree(resolved_resources.install_root)

    if bundled_local_ai is not None:
        local_ai_runtime = bundled_local_ai
    elif release_verification is None:
        local_ai_runtime = BundledLocalAiRuntime(resolved_resources)
    else:

        def use_startup_verification(
            *_args: object,
            **_kwargs: object,
        ) -> ReleaseTreeVerification:
            return release_verification

        local_ai_runtime = BundledLocalAiRuntime(
            resolved_resources,
            tree_verifier=use_startup_verification,
        )
    resolved_paths.ensure()
    settings_store = JsonSettingsStore(resolved_paths.config / "settings.json")
    settings = settings_store.load()
    if not settings_store.path.exists():
        settings_store.save(settings)

    logging_runtime: LoggingRuntime | None = None
    engine: Engine | None = None
    app: QApplication | None = None
    window: MainWindow | None = None
    presenter: MainPresenter | None = None
    dashboard_controller: LearningDashboardController | None = None
    enrichment_worker: StructuredEnrichmentWorker | None = None
    learning_writer: SerializedLearningWriter | None = None
    context_runtime: _RuntimeDialogueContext | None = None
    auto_translation_monitor: AutoTranslationMonitor | None = None
    hotkeys: ManageHotkeys | None = None
    selector_input: WindowsRegionSelectorInputSource | None = None
    text_source_provider: MelonDsTextSourceProvider | None = None
    tray: TrayController | None = None
    owns_application = False

    try:
        logging_runtime = configure_logging(resolved_paths.logs, settings.log_level.value)
        engine = create_sqlite_engine(resolved_paths.data / settings.database_filename)
        initialize_database(
            engine,
            migration_root=(
                resolved_resources.migrations_root
                if resolved_resources.packaged
                else None
            ),
        )
        profile_manager = ManageGameProfiles(SqlAlchemyProfileRepository(engine))
        active_profile = profile_manager.get_active()
        saved_profiles = profile_manager.list()
        profile_preview_store = FileProfilePreviewStore(
            resolved_paths.data / "profile-previews"
        )
        preview_cleanup = profile_preview_store.cleanup_orphans(
            profile.id for profile in saved_profiles
        )
        if preview_cleanup.failed_count or preview_cleanup.scan_failed:
            logging_runtime.logger.warning(
                "Profile preview orphan cleanup was incomplete "
                "(removed=%d, failed=%d, scan_failed=%s)",
                preview_cleanup.removed_count,
                preview_cleanup.failed_count,
                preview_cleanup.scan_failed,
            )
        profile_preview_paths = {
            profile.id: str(path)
            for profile in saved_profiles
            if (
                path := profile_preview_store.locate(
                    profile.id,
                    profile.updated_at,
                )
            )
            is not None
        }
        profile_translation_settings_manager = ManageProfileTranslationSettings(
            SqlAlchemyTranslationSettingsRepository(engine)
        )

        def initial_translation_defaults() -> TranslationSettingsDefaults:
            return TranslationSettingsDefaults(
                settings.ai.chat_completions_url
                or "http://127.0.0.1:18080/v1/chat/completions",
                settings.ai.model or "rosetta",
                round(settings.ai.timeout_seconds * 1_000),
                (
                    AiProviderKind.LOCAL_BUNDLED
                    if settings.ai.provider_mode is AiProviderMode.LOCAL_BUNDLED
                    else AiProviderKind.OPENAI_COMPATIBLE
                ),
            )

        active_translation_settings = ActiveTranslationSettings(
            None
            if active_profile is None
            else profile_translation_settings_manager.get_or_create(
                active_profile.id,
                initial_translation_defaults(),
            )
        )
        secret_store = WindowsCredentialStore()
        translation_session_id = str(uuid4())

        def report_learning_error(operation: str, error: BaseException) -> None:
            logging_runtime.logger.error(
                "Learning persistence operation failed: %s",
                operation,
                exc_info=(type(error), error, error.__traceback__),
            )

        learning_writer = SerializedLearningWriter(
            SqlAlchemyLearningRepository(engine),
            on_error=report_learning_error,
        )
        learning_writer.start()
        translation_cache = TranslationCacheService(learning_writer)

        def report_context_error(message: str, error: Exception) -> None:
            logging_runtime.logger.error(
                message,
                exc_info=(type(error), error, error.__traceback__),
            )

        context_settings_repository = SqlAlchemyContextSettingsRepository(engine)
        context_runtime = _RuntimeDialogueContext(
            context_settings_repository,
            translation_session_id,
            report_error=report_context_error,
            session_ended=lambda session_id: learning_writer.end_session(
                session_id,
                ended_at=datetime.now(UTC),
            ),
        )
        _run_hotkey_worker(
            lambda: context_runtime.activate(active_profile),
            thread_name="context-settings-startup",
        )
        translation_settings_facade = TranslationSettingsFacade(
            profile_translation_settings_manager,
            active_translation_settings,
            secret_store,
            initial_translation_defaults(),
            context_settings_repository,
            context_runtime.apply_settings,
        )
        initial_translation_settings_view = (
            None
            if active_profile is None
            else translation_settings_facade.view_for_snapshot(
                active_translation_settings.current(),
                context_runtime.current_settings(active_profile.id),
            )
        )
        overlay_manager = ManageOverlaySettings(
            SqlAlchemyOverlaySettingsRepository(engine)
        )
        initial_overlay_settings = None
        if active_profile is not None:
            try:
                initial_overlay_settings = overlay_manager.get_or_create(
                    active_profile.id
                )
            except Exception:
                logging_runtime.logger.exception(
                    "Failed to load the active Profile Overlay settings"
                )

        app = QApplication.instance()
        owns_application = app is None
        app = app or QApplication(sys.argv)
        if owns_application:
            app.setApplicationName("Game Translator")
            app.setQuitOnLastWindowClosed(True)

        capabilities = SystemNativeCapabilities().inspect()
        ocr_modules_available, ocr_unavailable_reason = _phase6_ocr_modules_available()
        if ocr_modules_available and resolved_resources.packaged:
            missing_ocr_resources = (
                resolved_resources.missing_paddle_model_directories()
            )
            if missing_ocr_resources:
                ocr_modules_available = False
                ocr_unavailable_reason = (
                    "번들 OCR 모델이 누락되었습니다: "
                    + ", ".join(missing_ocr_resources)
                )
        capture_game_region = CaptureGameRegion(
            create_capture_provider(capabilities)
        )
        translation_available = (
            capabilities.capture.available and ocr_modules_available
        )
        translation_unavailable_reason = (
            capabilities.capture.reason
            if not capabilities.capture.available
            else ocr_unavailable_reason
        )
        text_source_provider = MelonDsTextSourceProvider()
        text_replacement_cleaner = SessionTextReplacementCleaner()
        ocr_lock = Lock()
        recognize_text: RecognizeText | None = None

        def resolve_recognize_text() -> RecognizeText:
            nonlocal recognize_text
            with ocr_lock:
                if recognize_text is None:
                    allow_legacy_model_names = not resolved_resources.packaged
                    availability = PaddleOcrCapabilities(
                        resources=resolved_resources,
                        allow_legacy_model_names=allow_legacy_model_names,
                    ).inspect()
                    if not availability.available:
                        raise CapabilityUnavailable(
                            "ocr",
                            availability.reason
                            or "OCR 실행 환경을 초기화하지 못했습니다.",
                        )
                    recognize_text = RecognizeText(
                        OpenCvOcrPreprocessor(),
                        create_ocr_provider(
                            availability,
                            resources=resolved_resources,
                            allow_legacy_model_names=allow_legacy_model_names,
                        ),
                    )
                return recognize_text

        overlay_style_adapter = None
        if sys.platform == "win32":
            try:
                overlay_style_adapter = WindowsOverlayStyleAdapter()
            except Exception:
                logging_runtime.logger.exception(
                    "Failed to initialize Windows Overlay styles"
                )

        window = MainWindow(
            capabilities,
            minimize_to_tray=settings.minimize_to_tray,
            ai_settings=settings.ai,
            bundled_local_available=(
                bundled_local_ai is not None
                or bundled_local_release_available(
                    resolved_resources,
                    release_verification,
                )
            ),
            overlay_style_adapter=overlay_style_adapter,
        )
        dashboard_controller = LearningDashboardController(
            LearningDashboardQuery(SqlAlchemyDashboardRepository(engine)),
            window.learning_dashboard,
            learning_writer.record_sentence_difficult,
            build_dashboard_query_request,
            parent=window,
        )
        dashboard_controller.refresh()
        if sys.platform == "win32" and overlay_style_adapter is not None:
            candidate_selector_input = WindowsRegionSelectorInputSource()
            try:
                _run_hotkey_worker(
                    candidate_selector_input.start,
                    thread_name="region-selector-input-startup",
                )
            except Exception:
                with suppress(Exception):
                    _run_hotkey_worker(
                        candidate_selector_input.close,
                        thread_name="region-selector-input-startup-rollback",
                    )
                logging_runtime.logger.exception(
                    "Failed to start the Region selector input worker"
                )
            else:
                selector_input = candidate_selector_input

        def save_ai_settings(ai_settings: AiSettings) -> None:
            nonlocal settings
            updated_settings = settings.model_copy(update={"ai": ai_settings})
            settings_store.save(updated_settings)
            settings = updated_settings

        def ensure_ai_ready(
            provider_kind: AiProviderKind,
            chat_completions_url: str,
            model: str,
            is_cancelled: Callable[[], bool],
        ) -> bool:
            if provider_kind is not AiProviderKind.LOCAL_BUNDLED:
                return False
            ready = local_ai_runtime.ensure_ready(
                chat_completions_url,
                model,
                is_cancelled=is_cancelled,
            )
            if not ready:
                raise ValueError(
                    "The bundled Provider snapshot does not use its fixed endpoint."
                )
            return True

        def probe_configured_ai(
            ai_settings: AiSettings,
            is_cancelled: Callable[[], bool],
        ) -> AiConnectionProbeResult:
            if ai_settings.provider_mode is AiProviderMode.LOCAL_BUNDLED:
                ready = local_ai_runtime.ensure_ready(
                    ai_settings.chat_completions_url,
                    ai_settings.model,
                    is_cancelled=is_cancelled,
                )
                if not ready:
                    raise ValueError(
                        "The bundled Provider does not use its fixed endpoint."
                    )
            return _probe_external_ai(ai_settings, is_cancelled)

        enrichment_bridge = _EnrichmentBridge(window)
        structured_codec = PydanticStructuredOutputCodec()
        structured_scheduler = ProgressiveEnrichmentScheduler(
            StructuredEnrichmentWorkFactory(
                structured_codec,
                prompt_profile_provider=lambda _region: (
                    active_translation_settings.current().prompt
                ),
                generation_options_provider=lambda _region: ChatGenerationOptions(
                    temperature=(
                        active_translation_settings.current().detail_ai.temperature
                    ),
                    max_new_tokens=(
                        active_translation_settings.current().detail_ai.max_new_tokens
                    ),
                ),
            ),
            database_sink=learning_writer,
            overlay_sink=_QueuedEnrichmentOverlaySink(enrichment_bridge),
            result_cache=translation_cache,
        )

        def create_structured_executor(
            is_cancelled: Callable[[], bool],
        ) -> TransportCompatibleStructuredExecutor:
            ai_settings = active_translation_settings.current().detail_ai
            if not ai_settings.enabled:
                raise ValueError("The Profile detail AI provider is disabled.")
            ensure_ai_ready(
                ai_settings.provider,
                ai_settings.base_url,
                ai_settings.model,
                is_cancelled,
            )
            provider = OpenAiCompatibleStreamClient(
                chat_completions_url=ai_settings.base_url,
                model=ai_settings.model,
                api_key=_read_profile_api_key(ai_settings, secret_store),
                timeout_seconds=min(
                    ai_settings.timeout_ms / 1_000,
                    _STRUCTURED_PROVIDER_TIMEOUT_SECONDS,
                ),
                token_limit_field=OpenAiTokenLimitField(
                    ai_settings.token_limit_field.value
                ),
            )
            try:
                executor = TranslateStructured(
                    provider,
                    structured_codec,
                    SafeStructuredRepairFactory(),
                    commit_sink=structured_scheduler,
                    guard=structured_scheduler,
                )
                return TransportCompatibleStructuredExecutor(
                    executor,
                    close=provider.close,
                    cancel=structured_scheduler.cancel,
                    stage_timeout_seconds=min(
                        ai_settings.timeout_ms / 1_000,
                        _STRUCTURED_PROVIDER_TIMEOUT_SECONDS,
                    ),
                )
            except Exception:
                provider.close()
                raise

        enrichment_worker = StructuredEnrichmentWorker(
            structured_scheduler,
            create_structured_executor,
            on_result=enrichment_bridge.progressed.emit,
        )
        enrichment_worker.start()
        profile_translation_runtime = _ProfileTranslationRuntime(
            active_translation_settings.for_profile,
            capture_game_region,
            resolve_recognize_text,
            context_runtime,
            enrichment_worker,
            text_source_provider=text_source_provider,
            fast_persistence_sink=learning_writer.record_fast,
            translation_cache=translation_cache,
            secret_store=secret_store,
            ensure_ai_ready=ensure_ai_ready,
        )
        auto_translation_bridge = _AutoTranslationBridge(window)
        if translation_available:
            auto_translation_monitor = AutoTranslationMonitor(
                capture_game_region,
                resolve_recognize_text,
                text_source_provider,
                auto_translation_bridge.detected.emit,
                text_replacement_cleaner=text_replacement_cleaner,
            )

        def run_default_translation(
            game_window: GameWindow,
            is_cancelled: Callable[[], bool],
            is_current: Callable[[], bool],
            preview_sink: DefaultRegionTranslationPreviewSink,
        ) -> DefaultRegionTranslationResult:
            return _translate_default_profile_region(
                settings.ai,
                capture_game_region,
                resolve_recognize_text,
                game_window,
                profile=active_profile,
                session_id=context_runtime.session_id,
                is_cancelled=is_cancelled,
                is_current=is_current,
                preview_sink=preview_sink,
                context_runtime=context_runtime,
                text_source_provider=text_source_provider,
                fast_persistence_sink=learning_writer.record_fast,
                translation_cache=translation_cache,
                profile_translation_settings=(
                    None
                    if active_profile is None
                    else active_translation_settings.for_profile(active_profile.id)
                ),
                secret_store=secret_store,
                ensure_ai_ready=ensure_ai_ready,
            )

        def run_region_translation(
            game_window: GameWindow,
            region: OcrRegion,
            is_cancelled: Callable[[], bool],
            is_current: Callable[[], bool],
            preview_sink: DefaultRegionTranslationPreviewSink,
        ) -> DefaultRegionTranslationResult:
            return _translate_default_profile_region(
                settings.ai,
                capture_game_region,
                resolve_recognize_text,
                game_window,
                profile=active_profile,
                target_region=region,
                session_id=context_runtime.session_id,
                is_cancelled=is_cancelled,
                is_current=is_current,
                preview_sink=preview_sink,
                context_runtime=context_runtime,
                text_source_provider=text_source_provider,
                fast_persistence_sink=learning_writer.record_fast,
                translation_cache=translation_cache,
                profile_translation_settings=(
                    None
                    if active_profile is None
                    else active_translation_settings.for_profile(active_profile.id)
                ),
                secret_store=secret_store,
                ensure_ai_ready=ensure_ai_ready,
            )

        def run_profile_translation(
            game_window: GameWindow,
            profile: GameProfile,
            scope: ProfileTranslationScope,
            selected_region_id: str | None,
            is_cancelled: Callable[[], bool],
            is_current: Callable[[str], bool],
            progress_sink: ProfileTranslationProgressSink,
        ) -> ProfileTranslationResult:
            return profile_translation_runtime.execute(
                game_window,
                profile,
                scope,
                selected_region_id,
                is_cancelled,
                is_current,
                progress_sink,
            )

        def run_auto_translation(
            game_window: GameWindow,
            profile: GameProfile,
            detected_text: DetectedRegionText,
            is_cancelled: Callable[[], bool],
            is_current: Callable[[str], bool],
            progress_sink: ProfileTranslationProgressSink,
        ) -> ProfileTranslationResult:
            return profile_translation_runtime.execute_detected(
                game_window,
                profile,
                detected_text,
                is_cancelled,
                is_current,
                progress_sink,
            )

        class LazyProfileRegionPreview:
            def execute(
                self,
                game_window: GameWindow,
                region: OcrRegion,
                *,
                melon_ds_endpoint: MelonDsEndpoint | None = None,
                is_cancelled: Callable[[], bool] | None = None,
            ) -> ProfileRegionPreview:
                return PreviewProfileRegion(
                    capture_game_region,
                    resolve_recognize_text,
                    text_source_provider=text_source_provider,
                    melon_ds_endpoint=melon_ds_endpoint,
                ).execute(
                    game_window,
                    region,
                    is_cancelled=is_cancelled,
                )

        def update_active_profile(
            profile: GameProfile | None,
        ) -> HotkeyConfiguration | None:
            nonlocal active_profile
            context_runtime.activate(profile)
            active_translation_settings.activate(
                None
                if profile is None
                else profile_translation_settings_manager.get_or_create(
                    profile.id,
                    initial_translation_defaults(),
                )
            )
            active_profile = profile
            if hotkeys is not None:
                return hotkeys.activate(profile)
            return None

        def probe_profile_ai_connection(
            ai_profile: AiProviderProfile,
            secret_update: SecretUpdate,
            is_cancelled: Callable[[], bool],
        ) -> AiConnectionProbeResult:
            if not isinstance(ai_profile, AiProviderProfile):
                raise TypeError("ai_profile must be AiProviderProfile.")
            if not isinstance(secret_update, SecretUpdate):
                raise TypeError("secret_update must be SecretUpdate.")
            api_key = _profile_probe_api_key(
                ai_profile,
                secret_update,
                secret_store,
            )
            ensure_ai_ready(
                ai_profile.provider,
                ai_profile.base_url,
                ai_profile.model,
                is_cancelled,
            )
            with OpenAiCompatibleStreamClient(
                chat_completions_url=ai_profile.base_url,
                model=ai_profile.model,
                api_key=api_key,
                timeout_seconds=ai_profile.timeout_ms / 1_000,
                token_limit_field=OpenAiTokenLimitField(
                    ai_profile.token_limit_field.value
                ),
            ) as provider:
                return ProbeAiConnection(provider).execute(
                    is_cancelled=is_cancelled
                )

        presenter = MainPresenter(
            window,
            TrackGameWindow(create_window_catalog(capabilities)),
            capture_game_region,
            ai_settings=settings.ai,
            save_ai_settings=save_ai_settings,
            probe_ai_connection=probe_configured_ai,
            translation_settings=translation_settings_facade,
            initial_translation_settings_view=initial_translation_settings_view,
            probe_profile_ai_connection=probe_profile_ai_connection,
            run_default_translation=(
                run_default_translation if translation_available else None
            ),
            run_region_translation=(
                run_region_translation if translation_available else None
            ),
            run_profile_translation=(
                run_profile_translation if translation_available else None
            ),
            run_auto_translation=(
                run_auto_translation if translation_available else None
            ),
            cancel_profile_translation=profile_translation_runtime.cancel_active,
            configure_auto_translation=(
                None
                if auto_translation_monitor is None
                else auto_translation_monitor.configure
            ),
            suspend_auto_translation=(
                None
                if auto_translation_monitor is None
                else auto_translation_monitor.set_suspended
            ),
            set_inplace_translation_enabled=(
                text_replacement_cleaner.set_enabled
                if auto_translation_monitor is not None
                and overlay_style_adapter is not None
                else None
            ),
            reset_context=context_runtime.reset,
            record_learning_item_selection=lambda item_id, checked: (
                learning_writer.append_item_selection(item_id, checked=checked)
            ),
            region_selector_input=selector_input,
            auxiliary_overlays_available=overlay_style_adapter is not None,
            profile_manager=profile_manager,
            preview_profile_region=LazyProfileRegionPreview(),
            active_profile=active_profile,
            saved_profiles=saved_profiles,
            profile_preview_paths=profile_preview_paths,
            save_profile_preview=profile_preview_store.save,
            delete_profile_preview=profile_preview_store.delete,
            on_active_profile_changed=update_active_profile,
            initial_overlay_settings=(
                initial_overlay_settings
                if overlay_style_adapter is not None
                else None
            ),
            load_overlay_settings=(
                overlay_manager.get_or_create
                if overlay_style_adapter is not None
                else None
            ),
            save_overlay_settings=(
                overlay_manager.save
                if overlay_style_adapter is not None
                else None
            ),
            translation_unavailable_reason=translation_unavailable_reason,
        )
        enrichment_bridge.committed.connect(
            presenter.accept_enrichment_commit,
            Qt.ConnectionType.QueuedConnection,
        )
        enrichment_bridge.progressed.connect(
            presenter.accept_enrichment_progress,
            Qt.ConnectionType.QueuedConnection,
        )
        if auto_translation_monitor is not None:
            auto_translation_bridge.detected.connect(
                presenter.accept_auto_dialogue,
                Qt.ConnectionType.QueuedConnection,
            )
        presenter.bind()
        if auto_translation_monitor is not None:
            auto_translation_monitor.start()

        if capabilities.global_hotkeys.available:
            candidate_hotkeys = ManageHotkeys(
                SqlAlchemyHotkeyRepository(engine),
                create_global_hotkey_registrar(capabilities),
            )
            hotkey_bridge = _HotkeyBridge(window)
            hotkey_bridge.triggered.connect(
                presenter.dispatch_hotkey,
                Qt.ConnectionType.QueuedConnection,
            )
            try:
                _run_hotkey_worker(
                    lambda: candidate_hotkeys.start(
                        active_profile,
                        hotkey_bridge.triggered.emit,
                    ),
                    thread_name="global-hotkey-startup",
                )
            except Exception:
                with suppress(Exception):
                    _run_hotkey_worker(
                        candidate_hotkeys.close,
                        thread_name="global-hotkey-startup-rollback",
                    )
                window.show_profile_status(
                    "전역 단축키를 등록하지 못했습니다. 다른 앱의 단축키 설정을 확인해 주세요."
                )
            else:
                hotkeys = candidate_hotkeys
                presenter.configure_hotkeys(
                    candidate_hotkeys.configuration,
                    candidate_hotkeys.replace_scope,
                )

        def guard_embedded_window_close() -> None:
            if owns_application:
                return
            host_quit_policy = app.quitOnLastWindowClosed()
            app.setQuitOnLastWindowClosed(False)
            QTimer.singleShot(
                0,
                lambda: app.setQuitOnLastWindowClosed(host_quit_policy),
            )

        def exit_application() -> None:
            window.configure_close_policy(
                tray_available=False,
                on_close=guard_embedded_window_close,
            )
            window.close()
            if owns_application:
                app.quit()

        tray = TrayController(app, window, exit_application)
        tray_available = tray.start()
        keep_running_in_tray = tray_available and settings.minimize_to_tray
        if owns_application:
            app.setQuitOnLastWindowClosed(not keep_running_in_tray)
        window.configure_close_policy(
            tray_available=tray_available,
            on_close=guard_embedded_window_close,
        )
        return ApplicationRuntime(
            app=app,
            window=window,
            tray=tray,
            presenter=presenter,
            dashboard_controller=dashboard_controller,
            auto_translation_monitor=auto_translation_monitor,
            enrichment_worker=enrichment_worker,
            learning_writer=learning_writer,
            session_id_provider=lambda: context_runtime.session_id,
            hotkeys=hotkeys,
            selector_input=selector_input,
            text_source_provider=text_source_provider,
            bundled_local_ai=local_ai_runtime,
            engine=engine,
            logging=logging_runtime,
            owns_application=owns_application,
        )
    except BaseException:
        _release_resources(
            app=app,
            window=window,
            tray=tray,
            hotkeys=hotkeys,
            selector_input=selector_input,
            presenter=presenter,
            dashboard_controller=dashboard_controller,
            auto_translation_monitor=auto_translation_monitor,
            enrichment_worker=enrichment_worker,
            learning_writer=learning_writer,
            session_id_provider=(
                None
                if context_runtime is None
                else lambda: context_runtime.session_id
            ),
            text_source_provider=text_source_provider,
            bundled_local_ai=local_ai_runtime,
            engine=engine,
            logging_runtime=logging_runtime,
            quit_application=owns_application,
        )
        raise


def main() -> int:
    runtime = build_runtime()
    runtime.window.show()
    try:
        return runtime.app.exec()
    finally:
        runtime.close()
