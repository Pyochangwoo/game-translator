from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import datetime
from math import ceil, floor
from pathlib import Path
from threading import Event, Lock, Thread
from time import monotonic

from PySide6.QtCore import QObject, QTimer, Signal, Slot
from PySide6.QtWidgets import QWidget

from game_translator.application.auto_translation import (
    AutoDialogueDecision,
    AutoDialogueEvent,
    DetectedRegionText,
)
from game_translator.application.english_ocr import (
    EnglishOcrDecision,
    EnglishOcrReason,
    assess_automatic_english_ocr,
)
from game_translator.application.hotkeys import HotkeyConfiguration
from game_translator.application.overlay import (
    OverlayTarget,
    OverlayTranslationCard,
    OverlayView,
    next_interaction_mode,
    next_overlay_mode,
)
from game_translator.application.progressive_enrichment import EnrichmentRunResult
from game_translator.application.region_selector import (
    RegionSelectorAction,
    RegionSelectorSnapshot,
    build_region_selector_snapshot,
    build_shortcut_help_entries,
)
from game_translator.application.selector_input import RegionSelectorInputSource
from game_translator.application.translation_settings import (
    export_glossary_csv,
    parse_glossary_csv,
)
from game_translator.application.translation_settings_facade import (
    SecretUpdate,
    TranslationSettingsFacade,
    TranslationSettingsView,
)
from game_translator.application.use_cases import (
    AcquireRegionTextStatus,
    AiConnectionProbeResult,
    AiConnectionProbeStatus,
    CaptureGameRegion,
    CaptureResult,
    DefaultRegionTranslationPreview,
    DefaultRegionTranslationPreviewSink,
    DefaultRegionTranslationResult,
    DefaultRegionTranslationStatus,
    ManageGameProfiles,
    PreviewProfileRegion,
    ProfileRegionPreview,
)
from game_translator.application.use_cases.track_game_window import (
    TrackGameWindow,
    WindowTrackingResult,
    WindowTrackingState,
)
from game_translator.application.use_cases.translate_profile_regions import (
    ProfileTranslationProgressSink,
    ProfileTranslationResult,
    ProfileTranslationScope,
    ProfileTranslationStatus,
)
from game_translator.domain.errors import (
    CapabilityUnavailable,
    CaptureError,
    WindowMinimizedError,
)
from game_translator.domain.hotkey import HotkeyAction, HotkeyBinding, HotkeyInvocation
from game_translator.domain.models import (
    CapturedFrame,
    GameWindow,
    NormalizedRect,
    PixelRect,
    RegionType,
)
from game_translator.domain.ocr import OcrStatus
from game_translator.domain.overlay import OverlayMode, OverlaySettings
from game_translator.domain.profile import GameProfile, OcrRegion
from game_translator.domain.text_source import TextSourceKind
from game_translator.domain.translation import (
    Stage1Result,
    Stage2Result,
    TranslationCorrelation,
    TranslationStage,
)
from game_translator.domain.translation_settings import AiProviderProfile
from game_translator.infrastructure.config import AiProviderMode, AiSettings
from game_translator.presentation.qt.hotkey_settings_dialog import (
    HotkeySettingsSaveRequest,
)
from game_translator.presentation.qt.main_window import MainWindow
from game_translator.presentation.qt.profile_editor_dialog import (
    ProfileRegionTestRequest,
    ProfileScreenRegionEditRequest,
)
from game_translator.presentation.qt.region_selector_overlay import (
    RegionSelectorInputController,
)

_TRANSLATION_HOTKEY_ACTIONS = frozenset(
    {
        HotkeyAction.TRANSLATE_DEFAULT,
        HotkeyAction.TRANSLATE_DEFAULT_AND_ADDITIONAL,
        HotkeyAction.TRANSLATE_ALL_ENABLED,
        HotkeyAction.TRANSLATE_REGION,
    }
)
_PREVIEW_UPDATE_INTERVAL_SECONDS = 0.05


def _persisted_overlay_snapshot(settings: OverlaySettings) -> OverlaySettings:
    """Keep EDITING as a transient live mode while persisting safe geometry."""

    if settings.mode is OverlayMode.EDITING:
        return replace(settings, mode=OverlayMode.VISIBLE, locked=True)
    return settings


def _automatic_ocr_preview_status(
    decision: EnglishOcrDecision,
    reason: EnglishOcrReason,
) -> str:
    if decision is EnglishOcrDecision.ACCEPTED:
        return "자동 번역 영어 판정 통과"
    if decision is EnglishOcrDecision.WEAK:
        return "자동 번역 판정 보류: A/I는 같은 결과를 두 번 확인"
    if reason is EnglishOcrReason.LOW_CONFIDENCE:
        return "자동 번역 제외: 유효 신뢰도 50% 미만"
    if reason is EnglishOcrReason.UNSUPPORTED_SCRIPT:
        return "자동 번역 제외: 비 Latin 문자 포함"
    return "자동 번역 제외: 영어 문자 근거 부족"


class _TaskSignals(QObject):
    succeeded = Signal(object)
    failed = Signal(object)
    cancelled = Signal()
    progressed = Signal(object)


@dataclass(frozen=True, slots=True)
class _CaptureCompletion:
    result: CaptureResult
    target: GameWindow
    tracking: WindowTrackingResult


@dataclass(frozen=True, slots=True)
class _TranslationCompletion:
    result: DefaultRegionTranslationResult
    target: GameWindow
    tracking: WindowTrackingResult
    selection_guard: _RegionSelectorSession | None = None
    selected_region_id: str | None = None


@dataclass(frozen=True, slots=True)
class _TranslationSettingsExported:
    path: str


@dataclass(frozen=True, slots=True)
class _ProfileTranslationCompletion:
    result: ProfileTranslationResult
    target: OverlayTarget
    tracking: WindowTrackingResult


@dataclass(frozen=True, slots=True)
class _ProfileTranslationStarted:
    capture_group_id: str


@dataclass(frozen=True, slots=True)
class _ProfileRegionPreview:
    region: OcrRegion
    preview: DefaultRegionTranslationPreview


@dataclass(frozen=True, slots=True)
class _ProfileRegionCommitted:
    region: OcrRegion
    result: DefaultRegionTranslationResult


@dataclass(frozen=True, slots=True)
class _ProfileRegionFailed:
    capture_group_id: str
    region: OcrRegion
    status: DefaultRegionTranslationStatus


@dataclass(frozen=True, slots=True)
class _PendingEnrichmentCommit:
    correlation: TranslationCorrelation
    result: Stage1Result | Stage2Result


@dataclass(frozen=True, slots=True)
class _TranslationPreviewCleared:
    correlation: TranslationCorrelation


@dataclass(frozen=True, slots=True)
class _ProfileEditorLoaded:
    profile: GameProfile
    profiles: tuple[GameProfile, ...]
    persisted: bool
    frame: CapturedFrame
    target: GameWindow
    tracking: WindowTrackingResult


@dataclass(frozen=True, slots=True)
class _ProfileCaptureRefreshed:
    frame: CapturedFrame
    target: GameWindow
    tracking: WindowTrackingResult


@dataclass(frozen=True, slots=True)
class _ProfileSaved:
    profile: GameProfile
    target: GameWindow
    tracking: WindowTrackingResult | None
    preview_path: str | None = None
    preview_error: Exception | None = None


@dataclass(frozen=True, slots=True)
class _ProfileDeleted:
    profile_id: str
    preview_error: Exception | None = None


@dataclass(frozen=True, slots=True)
class _ProfileOcrCompleted:
    preview: ProfileRegionPreview
    region: OcrRegion
    profile_id: str
    target: GameWindow
    tracking: WindowTrackingResult


@dataclass(frozen=True, slots=True)
class _ProfileHotkeysActivated:
    profile_id: str | None
    profile_updated_at: datetime | None
    configuration: HotkeyConfiguration | None
    hotkey_error: Exception | None
    overlay_settings: OverlaySettings | None
    overlay_error: Exception | None
    translation_settings_view: TranslationSettingsView | None
    translation_settings_error: Exception | None


@dataclass(frozen=True, slots=True)
class _HotkeySettingsSaved:
    configuration: HotkeyConfiguration


@dataclass(frozen=True, slots=True)
class _OverlaySettingsSaved:
    settings: OverlaySettings


@dataclass(frozen=True, slots=True)
class _RegionSelectorSession:
    snapshot: RegionSelectorSnapshot
    target: OverlayTarget


@dataclass(frozen=True, slots=True)
class _ScreenRegionEditSession:
    request: ProfileScreenRegionEditRequest
    target: GameWindow


@dataclass(frozen=True, slots=True)
class _QueuedRegionTranslation:
    region_id: str
    guard: _RegionSelectorSession


class _TaskTranslationPreviewSink(DefaultRegionTranslationPreviewSink):
    def __init__(
        self,
        emit_progress: Callable[[object], None],
        *,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        if not callable(emit_progress) or not callable(clock):
            raise TypeError("emit_progress and clock must be callable.")
        self._emit_progress = emit_progress
        self._clock = clock
        self._last_preview_at: float | None = None

    def update(self, preview: DefaultRegionTranslationPreview) -> None:
        now = self._clock()
        last_preview_at = self._last_preview_at
        if (
            last_preview_at is not None
            and now - last_preview_at < _PREVIEW_UPDATE_INTERVAL_SECONDS
        ):
            return
        self._last_preview_at = now
        self._emit_progress(preview)

    def clear(self, correlation: TranslationCorrelation) -> None:
        self._last_preview_at = None
        self._emit_progress(_TranslationPreviewCleared(correlation))


class _TaskProfileTranslationProgressSink(ProfileTranslationProgressSink):
    def __init__(
        self,
        emit_progress: Callable[[object], None],
        *,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        if not callable(emit_progress) or not callable(clock):
            raise TypeError("emit_progress and clock must be callable.")
        self._emit_progress = emit_progress
        self._clock = clock
        self._capture_group_id: str | None = None
        self._last_preview_at: dict[str, float] = {}

    def started(self, capture_group_id: str) -> None:
        self._capture_group_id = capture_group_id
        self._emit_progress(_ProfileTranslationStarted(capture_group_id))

    def preview(
        self,
        region: OcrRegion,
        preview: DefaultRegionTranslationPreview,
    ) -> None:
        now = self._clock()
        last_preview_at = self._last_preview_at.get(region.id)
        if (
            last_preview_at is not None
            and now - last_preview_at < _PREVIEW_UPDATE_INTERVAL_SECONDS
        ):
            return
        self._last_preview_at[region.id] = now
        self._emit_progress(_ProfileRegionPreview(region, preview))

    def clear(self, correlation: TranslationCorrelation) -> None:
        if len(correlation.regions) == 1:
            self._last_preview_at.pop(correlation.regions[0].region_id, None)
        self._emit_progress(_TranslationPreviewCleared(correlation))

    def commit(
        self,
        region: OcrRegion,
        result: DefaultRegionTranslationResult,
    ) -> None:
        self._emit_progress(_ProfileRegionCommitted(region, result))

    def failed(
        self,
        region: OcrRegion,
        status: DefaultRegionTranslationStatus,
    ) -> None:
        group_id = self._capture_group_id
        if group_id is not None:
            self._emit_progress(_ProfileRegionFailed(group_id, region, status))


BackgroundOperation = Callable[
    [Callable[[], bool], Callable[[object], None]],
    object,
]
DefaultTranslationRunner = Callable[
    [
        GameWindow,
        Callable[[], bool],
        Callable[[], bool],
        DefaultRegionTranslationPreviewSink,
    ],
    DefaultRegionTranslationResult,
]
RegionTranslationRunner = Callable[
    [
        GameWindow,
        OcrRegion,
        Callable[[], bool],
        Callable[[], bool],
        DefaultRegionTranslationPreviewSink,
    ],
    DefaultRegionTranslationResult,
]
ProfileTranslationRunner = Callable[
    [
        GameWindow,
        GameProfile,
        ProfileTranslationScope,
        str | None,
        Callable[[], bool],
        Callable[[str], bool],
        ProfileTranslationProgressSink,
    ],
    ProfileTranslationResult,
]
AutoProfileTranslationRunner = Callable[
    [
        GameWindow,
        GameProfile,
        DetectedRegionText,
        Callable[[], bool],
        Callable[[str], bool],
        ProfileTranslationProgressSink,
    ],
    ProfileTranslationResult,
]
ContextResetter = Callable[[str], int]


class _BackgroundTask:
    def __init__(
        self,
        operation: BackgroundOperation,
        *,
        thread_name: str,
    ) -> None:
        self.signals = _TaskSignals()
        self._operation = operation
        self._cancelled = Event()
        self._thread = Thread(target=self._run, name=thread_name, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def cancel(self) -> None:
        self._cancelled.set()

    def wait(self, timeout: float) -> bool:
        self._thread.join(timeout)
        return not self._thread.is_alive()

    @property
    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def _run(self) -> None:
        try:
            result = self._operation(
                self._cancelled.is_set,
                self.signals.progressed.emit,
            )
        except Exception as error:  # transported to the UI thread for presentation
            if self._cancelled.is_set():
                self.signals.cancelled.emit()
            else:
                self.signals.failed.emit(error)
            return
        if self._cancelled.is_set():
            self.signals.cancelled.emit()
        else:
            self.signals.succeeded.emit(result)


class MainPresenter(QObject):
    def __init__(
        self,
        window: MainWindow,
        tracker: TrackGameWindow,
        capture_game_region: CaptureGameRegion,
        *,
        ai_settings: AiSettings | None = None,
        save_ai_settings: Callable[[AiSettings], None] | None = None,
        probe_ai_connection: (
            Callable[
                [AiSettings, Callable[[], bool]],
                AiConnectionProbeResult,
            ]
            | None
        ) = None,
        translation_settings: TranslationSettingsFacade | None = None,
        initial_translation_settings_view: TranslationSettingsView | None = None,
        probe_profile_ai_connection: (
            Callable[
                [AiProviderProfile, SecretUpdate, Callable[[], bool]],
                AiConnectionProbeResult,
            ]
            | None
        ) = None,
        run_default_translation: DefaultTranslationRunner | None = None,
        run_region_translation: RegionTranslationRunner | None = None,
        run_profile_translation: ProfileTranslationRunner | None = None,
        run_auto_translation: AutoProfileTranslationRunner | None = None,
        cancel_profile_translation: Callable[[], object] | None = None,
        configure_auto_translation: (
            Callable[[GameProfile | None, GameWindow | None], object] | None
        ) = None,
        suspend_auto_translation: Callable[[bool], None] | None = None,
        set_inplace_translation_enabled: Callable[[bool], None] | None = None,
        reset_context: ContextResetter | None = None,
        record_learning_item_selection: Callable[[str, bool], bool] | None = None,
        region_selector_input: RegionSelectorInputSource | None = None,
        auxiliary_overlays_available: bool = True,
        profile_manager: ManageGameProfiles | None = None,
        preview_profile_region: PreviewProfileRegion | None = None,
        active_profile: GameProfile | None = None,
        saved_profiles: tuple[GameProfile, ...] = (),
        profile_preview_paths: Mapping[str, str] | None = None,
        save_profile_preview: (
            Callable[[str, datetime, CapturedFrame], str | Path] | None
        ) = None,
        delete_profile_preview: Callable[[str], bool] | None = None,
        on_active_profile_changed: (
            Callable[[GameProfile | None], HotkeyConfiguration | None] | None
        ) = None,
        initial_overlay_settings: OverlaySettings | None = None,
        load_overlay_settings: Callable[[str], OverlaySettings] | None = None,
        save_overlay_settings: (
            Callable[[OverlaySettings], OverlaySettings] | None
        ) = None,
        translation_unavailable_reason: str = "OCR 기능을 사용할 수 없습니다.",
        poll_interval_ms: int = 1_000,
        shutdown_wait_seconds: float = 1.0,
    ) -> None:
        super().__init__(window)
        self._window = window
        self._tracker = tracker
        self._capture_game_region = capture_game_region
        self._ai_settings = ai_settings or AiSettings()
        self._save_ai_settings_callback = save_ai_settings
        self._probe_ai_connection = probe_ai_connection
        if translation_settings is not None and not isinstance(
            translation_settings,
            TranslationSettingsFacade,
        ):
            raise TypeError(
                "translation_settings must be TranslationSettingsFacade or None."
            )
        if initial_translation_settings_view is not None and not isinstance(
            initial_translation_settings_view,
            TranslationSettingsView,
        ):
            raise TypeError(
                "initial_translation_settings_view must be TranslationSettingsView or None."
            )
        self._translation_settings = translation_settings
        self._translation_settings_view = initial_translation_settings_view
        if probe_profile_ai_connection is not None and not callable(
            probe_profile_ai_connection
        ):
            raise TypeError("probe_profile_ai_connection must be callable or None.")
        self._probe_profile_ai_connection = probe_profile_ai_connection
        self._run_default_translation = run_default_translation
        if run_region_translation is not None and not callable(run_region_translation):
            raise TypeError("run_region_translation must be callable or None.")
        self._run_region_translation = run_region_translation
        if run_profile_translation is not None and not callable(
            run_profile_translation
        ):
            raise TypeError("run_profile_translation must be callable or None.")
        if cancel_profile_translation is not None and not callable(
            cancel_profile_translation
        ):
            raise TypeError("cancel_profile_translation must be callable or None.")
        self._run_profile_translation = run_profile_translation
        if run_auto_translation is not None and not callable(run_auto_translation):
            raise TypeError("run_auto_translation must be callable or None.")
        self._run_auto_translation = run_auto_translation
        if configure_auto_translation is not None and not callable(
            configure_auto_translation
        ):
            raise TypeError("configure_auto_translation must be callable or None.")
        self._configure_auto_translation = configure_auto_translation
        if suspend_auto_translation is not None and not callable(
            suspend_auto_translation
        ):
            raise TypeError("suspend_auto_translation must be callable or None.")
        self._suspend_auto_translation = suspend_auto_translation
        if set_inplace_translation_enabled is not None and not callable(
            set_inplace_translation_enabled
        ):
            raise TypeError("set_inplace_translation_enabled must be callable or None.")
        self._set_inplace_translation_enabled = set_inplace_translation_enabled
        self._inplace_translation_enabled = False
        self._inplace_visible_region_id: str | None = None
        self._inplace_visible_target: OverlayTarget | None = None
        self._inplace_visible_correlation: TranslationCorrelation | None = None
        self._inplace_visible_generation: int | None = None
        self._inplace_visible_epoch: int | None = None
        self._invalidated_auto_visual: tuple[int, int] | None = None
        self._auto_generation_target_key: tuple[object, ...] | None = None
        self._expected_auto_epoch: int | None = None
        self._latest_auto_generation: int | None = None
        self._last_ready_auto_generation: int | None = None
        self._cancel_profile_translation = cancel_profile_translation
        if reset_context is not None and not callable(reset_context):
            raise TypeError("reset_context must be callable or None.")
        self._reset_context = reset_context
        if record_learning_item_selection is not None and not callable(
            record_learning_item_selection
        ):
            raise TypeError(
                "record_learning_item_selection must be callable or None."
            )
        self._record_learning_item_selection = record_learning_item_selection
        if not isinstance(auxiliary_overlays_available, bool):
            raise TypeError("auxiliary_overlays_available must be a boolean.")
        self._auxiliary_overlays_available = auxiliary_overlays_available
        self._region_selector_controller = (
            None
            if region_selector_input is None
            else RegionSelectorInputController(
                window.region_selector_overlay,
                region_selector_input,
                window,
            )
        )
        self._region_selector_session: _RegionSelectorSession | None = None
        self._pending_hotkey_guard: _RegionSelectorSession | None = None
        self._translation_batch: tuple[_QueuedRegionTranslation, ...] = ()
        self._profile_manager = profile_manager
        self._preview_profile_region = preview_profile_region
        self._active_profile = active_profile
        if not isinstance(saved_profiles, tuple) or not all(
            isinstance(profile, GameProfile) for profile in saved_profiles
        ):
            raise TypeError("saved_profiles must be a tuple of GameProfile values.")
        if len({profile.id for profile in saved_profiles}) != len(saved_profiles):
            raise ValueError("saved_profiles must have unique Profile IDs.")
        if active_profile is not None and all(
            profile.id != active_profile.id for profile in saved_profiles
        ):
            saved_profiles = (*saved_profiles, active_profile)
        self._saved_profiles = saved_profiles
        if profile_preview_paths is not None and (
            not isinstance(profile_preview_paths, Mapping)
            or not all(
                isinstance(profile_id, str) and isinstance(path, str)
                for profile_id, path in profile_preview_paths.items()
            )
        ):
            raise TypeError("profile_preview_paths must map Profile IDs to paths.")
        if save_profile_preview is not None and not callable(save_profile_preview):
            raise TypeError("save_profile_preview must be callable or None.")
        if delete_profile_preview is not None and not callable(
            delete_profile_preview
        ):
            raise TypeError("delete_profile_preview must be callable or None.")
        saved_profile_ids = {profile.id for profile in saved_profiles}
        self._profile_preview_paths = {
            profile_id: path
            for profile_id, path in dict(profile_preview_paths or {}).items()
            if profile_id in saved_profile_ids
        }
        self._save_profile_preview = save_profile_preview
        self._delete_profile_preview = delete_profile_preview
        self._pending_profile_save: GameProfile | None = None
        self._pending_auto_dialogue: AutoDialogueEvent | None = None
        self._active_auto_generation: int | None = None
        self._active_auto_epoch: int | None = None
        self._active_task_suspended_auto = False
        self._auto_drain_timer = QTimer(window)
        self._auto_drain_timer.setSingleShot(True)
        self._auto_drain_timer.setInterval(50)
        self._auto_drain_timer.timeout.connect(self._drain_auto_dialogue)
        self._on_active_profile_changed = on_active_profile_changed
        if initial_overlay_settings is not None and not isinstance(
            initial_overlay_settings,
            OverlaySettings,
        ):
            raise TypeError("initial_overlay_settings must be OverlaySettings or None.")
        if initial_overlay_settings is not None and (
            active_profile is None
            or initial_overlay_settings.profile_id != active_profile.id
        ):
            raise ValueError("initial Overlay settings must belong to the active Profile.")
        if load_overlay_settings is not None and not callable(load_overlay_settings):
            raise TypeError("load_overlay_settings must be callable or None.")
        if save_overlay_settings is not None and not callable(save_overlay_settings):
            raise TypeError("save_overlay_settings must be callable or None.")
        self._load_overlay_settings = load_overlay_settings
        self._save_overlay_settings = save_overlay_settings
        self._overlay_settings = (
            None
            if initial_overlay_settings is None
            else _persisted_overlay_snapshot(initial_overlay_settings)
        )
        self._overlay_confirmed_cards: dict[str, OverlayTranslationCard] = {}
        self._overlay_preview_cards: dict[str, OverlayTranslationCard] = {}
        self._overlay_live_identity: tuple[object, ...] | None = None
        self._translation_overlay_target: OverlayTarget | None = None
        self._profile_translation_target: OverlayTarget | None = None
        self._active_translation_capture_group_id: str | None = None
        self._profile_fast_correlations: dict[str, TranslationCorrelation] = {}
        self._pending_enrichment_commits: dict[
            str,
            list[_PendingEnrichmentCommit],
        ] = {}
        self._overlay_runtime_failed = False
        self._overlay_save_task: _BackgroundTask | None = None
        self._overlay_saving: OverlaySettings | None = None
        self._pending_overlay_saves: dict[tuple[str, str], OverlaySettings] = {}
        self._overlay_last_saved: dict[tuple[str, str], OverlaySettings] = {}
        if self._overlay_settings is not None:
            self._overlay_last_saved[
                self._overlay_save_key(self._overlay_settings)
            ] = self._overlay_settings
        self._overlay_save_lock = Lock()
        self._hotkey_configuration: HotkeyConfiguration | None = None
        self._replace_hotkey_scope: (
            Callable[[str | None, tuple[HotkeyBinding, ...]], HotkeyConfiguration]
            | None
        ) = None
        self._profile_editor_frame: CapturedFrame | None = None
        self._screen_region_session: _ScreenRegionEditSession | None = None
        self._translation_unavailable_reason = translation_unavailable_reason
        self._shutdown_wait_seconds = shutdown_wait_seconds
        self._poll_timer = QTimer(window)
        self._poll_timer.setInterval(poll_interval_ms)
        self._poll_timer.timeout.connect(self.refresh_connection)
        self._active_task: _BackgroundTask | None = None
        self._active_operation: str | None = None
        self._translation_preview_correlation: TranslationCorrelation | None = None
        self._pending_hotkey: HotkeyInvocation | None = None
        self._hotkey_drain_scheduled = False
        self._bound = False
        self._closed = False

    def bind(self) -> None:
        if self._bound:
            return
        self._window.bind_find_game(self.refresh_game_windows)
        self._window.bind_connect_game(self.connect_selected_game)
        self._window.bind_capture_test(self.capture_connected_game)
        self._window.bind_translate_test(self.translate_connected_game)
        self._window.bind_open_profile_editor(self.open_profile_editor)
        self._window.bind_delete_saved_profile(self.delete_game_profile)
        self._window.bind_cancel_translation(self.cancel_translation)
        self._window.bind_open_settings(self.open_ai_settings)
        self._window.bind_open_hotkey_settings(self.open_hotkey_settings)
        self._window.bind_open_profile_translation_settings(
            self.open_profile_translation_settings
        )
        self._window.bind_toggle_overlay(self.toggle_overlay_visibility)
        self._window.bind_edit_overlay(self.toggle_overlay_editing)
        self._window.bind_toggle_inplace_translation(self.toggle_inplace_translation)
        self._window.bind_open_region_selector(self.open_region_selector)
        self._window.bind_show_shortcut_help(self.show_shortcut_help)
        dialog = self._window.ai_settings_dialog
        dialog.save_requested.connect(self.save_ai_server_settings)
        dialog.test_requested.connect(self.test_ai_connection)
        dialog.cancel_test_requested.connect(self.cancel_ai_connection_test)
        translation_dialog = self._window.translation_settings_dialog
        translation_dialog.save_requested.connect(
            self.save_profile_translation_settings
        )
        translation_dialog.context_save_requested.connect(
            self.save_profile_context_settings
        )
        translation_dialog.glossary_save_requested.connect(
            self.save_profile_glossary_entry
        )
        translation_dialog.glossary_delete_requested.connect(
            self.delete_profile_glossary_entry
        )
        translation_dialog.glossary_import_requested.connect(
            self.import_profile_glossary
        )
        translation_dialog.glossary_export_requested.connect(
            self.export_profile_glossary
        )
        translation_dialog.ai_test_requested.connect(
            self.test_profile_ai_connection
        )
        self._window.hotkey_settings_dialog.save_requested.connect(
            self.save_hotkey_settings
        )
        self._window.translation_overlay.settings_edited.connect(
            self.persist_edited_overlay_settings
        )
        self._window.translation_overlay.learning_item_toggled.connect(
            self.set_learning_item_unknown
        )
        selector_overlay = self._window.region_selector_overlay
        selector_overlay.region_selected.connect(self._selector_region_selected)
        selector_overlay.action_requested.connect(self._selector_action_requested)
        selector_overlay.dismissed.connect(self._selector_dismissed)
        profile_dialog = self._window.profile_editor_dialog
        profile_dialog.save_requested.connect(self.save_game_profile)
        profile_dialog.delete_requested.connect(self.delete_game_profile)
        profile_dialog.ocr_test_requested.connect(self.test_profile_region_ocr)
        profile_dialog.refresh_capture_requested.connect(self.refresh_profile_capture)
        profile_dialog.screen_region_requested.connect(self.open_screen_region_editor)
        self._window.screen_region_editor.confirmed.connect(
            self._screen_region_confirmed
        )
        self._window.screen_region_editor.cancelled.connect(
            self._screen_region_cancelled
        )
        self._window.set_active_profile(self._active_profile)
        self._publish_saved_profiles()
        self._window.set_overlay_available(
            self._overlay_settings is not None,
            reason="저장된 Profile의 번역 화면 설정을 불러오지 못했습니다.",
        )
        self._window.set_overlay_mode(
            None if self._overlay_settings is None else self._overlay_settings.mode
        )
        self._window.set_region_selector_available(
            self._auxiliary_overlays_available
            and self._region_selector_controller is not None
            and (
                self._run_profile_translation is not None
                or self._run_region_translation is not None
            ),
            reason="Windows 영역 선택 입력 또는 저장 영역 번역 기능을 시작하지 못했습니다.",
        )
        self._window.set_shortcut_help_available(
            self._auxiliary_overlays_available
            and self._hotkey_configuration is not None,
            reason="활성 단축키 구성을 불러오지 못했습니다.",
        )
        self._refresh_translation_availability()
        self._bound = True
        if self._active_profile is not None:
            QTimer.singleShot(0, self.restore_active_profile)

    def configure_hotkeys(
        self,
        configuration: HotkeyConfiguration,
        replace_scope: Callable[
            [str | None, tuple[HotkeyBinding, ...]],
            HotkeyConfiguration,
        ],
    ) -> None:
        if not isinstance(configuration, HotkeyConfiguration):
            raise TypeError("configuration must be HotkeyConfiguration.")
        if not callable(replace_scope):
            raise TypeError("replace_scope must be callable.")
        self._accept_hotkey_configuration(configuration)
        self._replace_hotkey_scope = replace_scope

    def _accept_hotkey_configuration(
        self,
        configuration: HotkeyConfiguration,
    ) -> None:
        self._hotkey_configuration = configuration
        self._window.set_shortcut_help_available(
            self._auxiliary_overlays_available,
            reason="안전한 Windows 도움말 화면 스타일을 시작하지 못했습니다.",
        )
        if not self._auxiliary_overlays_available:
            return
        if self._window.shortcut_help_overlay.isVisible():
            self._window.shortcut_help_overlay.hide()
            self.show_shortcut_help()
        if self._window.region_selector_overlay.isVisible():
            self.open_region_selector()

    def open_hotkey_settings(self) -> None:
        if self._closed:
            return
        configuration = self._hotkey_configuration
        if configuration is None or self._replace_hotkey_scope is None:
            self._window.show_profile_status(
                "전역 단축키를 사용할 수 없습니다. 다른 앱의 단축키 충돌을 확인해 주세요."
            )
            return
        dialog = self._window.hotkey_settings_dialog
        dialog.load_configuration(configuration, self._active_profile)
        self._window.show_hotkey_settings()

    def open_region_selector(self) -> None:
        if self._closed:
            return
        controller = self._region_selector_controller
        profile = self._active_profile
        window = self._tracker.current
        if (
            not self._auxiliary_overlays_available
            or controller is None
            or self._run_region_translation is None
        ):
            self._window.show_selector_status(
                "Windows 영역 선택 입력 또는 저장 영역 번역 기능을 사용할 수 없습니다."
            )
            return
        if (
            profile is None
            or window is None
            or window.minimized
            or not profile.matcher.matches_stable_identity(window)
        ):
            self._window.show_selector_status(
                "저장된 Profile과 번역 대상 창을 먼저 연결해 주세요."
            )
            return
        snapshot = build_region_selector_snapshot(profile)
        session = _RegionSelectorSession(
            snapshot=snapshot,
            target=OverlayTarget.from_live(profile, window),
        )
        configuration = self._hotkey_configuration
        shortcut_entries = (
            ()
            if configuration is None
            or configuration.effective.profile_id not in (None, profile.id)
            else build_shortcut_help_entries(configuration.effective)
        )
        self._region_selector_session = session
        try:
            controller.show(snapshot, shortcut_entries)
        except Exception:
            self._region_selector_session = None
            self._window.show_selector_status(
                "영역 선택 입력을 시작하지 못했습니다. 다시 시도해 주세요."
            )
            return
        overlay = self._window.region_selector_overlay
        self._position_auxiliary_overlay(overlay, window)
        self._window.show_selector_status(
            "1~9로 한 영역을 고르거나 Shift/Ctrl 빠른 동작을 선택하세요."
        )

    def show_shortcut_help(self) -> None:
        if self._closed:
            return
        if not self._auxiliary_overlays_available:
            self._window.show_selector_status(
                "안전한 Windows 단축키 도움말 화면을 사용할 수 없습니다."
            )
            return
        overlay = self._window.shortcut_help_overlay
        if overlay.isVisible():
            overlay.hide()
            return
        configuration = self._hotkey_configuration
        profile_id = None if self._active_profile is None else self._active_profile.id
        if (
            configuration is None
            or configuration.effective.profile_id != profile_id
        ):
            self._window.show_selector_status(
                "현재 창에 적용된 단축키 구성을 확인하고 있습니다."
            )
            return
        entries = build_shortcut_help_entries(configuration.effective)
        try:
            overlay.show_entries(entries)
        except Exception:
            overlay.hide()
            self._window.show_selector_status(
                "단축키 도움말 화면을 표시하지 못했습니다."
            )
            return
        window = self._tracker.current
        if window is not None and not window.minimized:
            self._position_auxiliary_overlay(overlay, window)
        self._window.show_selector_status(
            f"현재 적용 중인 단축키 {len(entries)}개를 표시했습니다."
        )

    @Slot(str)
    def _selector_region_selected(self, region_id: str) -> None:
        session = self._take_region_selector_session()
        region = self._validated_selector_region(session, region_id)
        if session is None or region is None:
            self._window.show_selector_status(
                "번역 대상 창, Profile 또는 영역이 바뀌어 이전 선택을 취소했습니다."
            )
            return
        self._queue_translation_hotkey(
            HotkeyInvocation(HotkeyAction.TRANSLATE_REGION, region.id),
            guard=session,
        )

    @Slot(str)
    def _selector_action_requested(self, action_value: str) -> None:
        session = self._take_region_selector_session()
        if session is None or not self._selector_session_is_current(session):
            self._window.show_selector_status(
                "번역 대상 창이나 Profile이 바뀌어 빠른 동작을 취소했습니다."
            )
            return
        try:
            action = RegionSelectorAction(action_value)
        except ValueError:
            self._window.show_selector_status("알 수 없는 영역 선택 동작을 무시했습니다.")
            return
        hotkey_action = HotkeyAction(action.value)
        self._queue_translation_hotkey(
            HotkeyInvocation(hotkey_action),
            guard=session,
        )

    @Slot()
    def _selector_dismissed(self) -> None:
        QTimer.singleShot(0, self._clear_dismissed_selector_session)

    def _clear_dismissed_selector_session(self) -> None:
        if self._window.region_selector_overlay.snapshot is None:
            self._region_selector_session = None

    def _take_region_selector_session(self) -> _RegionSelectorSession | None:
        session = self._region_selector_session
        self._region_selector_session = None
        return session

    def toggle_overlay_visibility(self) -> None:
        settings = self._overlay_settings
        if self._closed or settings is None or self._overlay_runtime_failed:
            return
        mode = next_overlay_mode(settings.mode)
        if mode is OverlayMode.HIDDEN:
            self._clear_overlay_display_state()
        self._accept_overlay_settings(
            replace(
                settings,
                mode=mode,
                locked=True if mode is not OverlayMode.EDITING else settings.locked,
            ),
            persist=True,
        )
        if self._overlay_runtime_failed:
            return
        self._window.show_overlay_status(
            "번역 화면을 숨겼습니다."
            if mode is OverlayMode.HIDDEN
            else "번역 화면을 켰습니다. 다음 번역 결과부터 게임 위에 표시됩니다."
        )

    def toggle_overlay_interaction(self) -> None:
        settings = self._overlay_settings
        if self._closed or settings is None or self._overlay_runtime_failed:
            return
        mode = next_interaction_mode(settings.mode)
        self._accept_overlay_settings(
            replace(
                settings,
                mode=mode,
                locked=True if mode is not OverlayMode.EDITING else settings.locked,
            ),
            persist=True,
        )
        if self._overlay_runtime_failed:
            return
        self._window.show_overlay_status(
            "번역 화면에서 학습 항목을 선택할 수 있습니다."
            if mode is OverlayMode.INTERACTIVE
            else "번역 화면을 게임 입력 통과 모드로 전환했습니다."
        )

    def toggle_overlay_editing(self) -> None:
        settings = self._overlay_settings
        if self._closed or settings is None or self._overlay_runtime_failed:
            return
        editing = settings.mode is not OverlayMode.EDITING
        updated = replace(
            settings,
            mode=OverlayMode.EDITING if editing else OverlayMode.VISIBLE,
            locked=not editing,
        )
        if editing:
            self._apply_overlay_settings_live(updated)
        else:
            self._accept_overlay_settings(updated, persist=True)
        if self._overlay_runtime_failed:
            return
        self._window.show_overlay_status(
            "카드형 번역창 조절 중: 가운데를 드래그해 이동하고 "
            "테두리·모서리를 드래그해 크기를 바꾸세요. "
            "조절 중 포인터는 게임으로 전달되지 않습니다. "
            "Ctrl+Alt+Shift+M을 다시 누르면 끝납니다."
            if editing
            else "카드형 번역창 위치·크기 조절을 마쳤습니다."
        )

    @Slot(object)
    def persist_edited_overlay_settings(self, value: object) -> None:
        if self._closed or not isinstance(value, OverlaySettings):
            return
        current = self._overlay_settings
        profile = self._active_profile
        window = self._tracker.current
        view = self._window.translation_overlay.view
        if (
            current is None
            or profile is None
            or value.id != current.id
            or value.profile_id != current.profile_id
            or value.overlay_type is not current.overlay_type
            or view is None
            or not view.target.is_current(profile, window)
        ):
            self._window.translation_overlay.clear()
            return
        live_settings = replace(
            value,
            mode=OverlayMode.EDITING,
            locked=False,
        )
        if not self._apply_overlay_settings_live(live_settings):
            return
        self._queue_overlay_save(_persisted_overlay_snapshot(live_settings))

    def _apply_overlay_settings_live(self, settings: OverlaySettings) -> bool:
        """Apply a validated setting without claiming that it is persisted."""

        profile = self._active_profile
        if (
            profile is None
            or settings.profile_id != profile.id
            or self._overlay_runtime_failed
        ):
            self._window.translation_overlay.clear()
            return False
        self._overlay_settings = settings
        self._window.set_overlay_available(True)
        self._window.set_overlay_mode(settings.mode)
        self._render_overlay_surface()
        return True

    def _accept_overlay_settings(
        self,
        settings: OverlaySettings,
        *,
        persist: bool,
    ) -> None:
        if not self._apply_overlay_settings_live(settings):
            return
        if not persist:
            with self._overlay_save_lock:
                self._overlay_last_saved[self._overlay_save_key(settings)] = settings
        if persist:
            self._queue_overlay_save(_persisted_overlay_snapshot(settings))

    def _queue_overlay_save(self, settings: OverlaySettings) -> None:
        if self._save_overlay_settings is None or self._closed:
            return
        with self._overlay_save_lock:
            key = self._overlay_save_key(settings)
            self._pending_overlay_saves.pop(key, None)
            self._pending_overlay_saves[key] = settings
        if self._overlay_save_task is None:
            self._start_next_overlay_save()

    def _resolve_reloaded_overlay_settings(
        self,
        loaded: OverlaySettings,
    ) -> tuple[OverlaySettings, bool]:
        """Prefer this process's latest desired snapshot over a stale DB read.

        The boolean tells the caller whether ``loaded`` came directly from the
        repository and can therefore be recorded as already persisted. A save
        worker deliberately keeps its in-flight value in the pending map, so a
        Profile reload cannot race ahead of that write and restore older
        geometry in the live Presenter.
        """

        key = self._overlay_save_key(loaded)
        with self._overlay_save_lock:
            pending = self._pending_overlay_saves.get(key)
            if pending is not None:
                return pending, False
            saving = self._overlay_saving
            if saving is not None and self._overlay_save_key(saving) == key:
                return saving, False
            last_saved = self._overlay_last_saved.get(key)
            if last_saved is not None:
                return last_saved, False
        return loaded, True

    def _start_next_overlay_save(self) -> None:
        save = self._save_overlay_settings
        if self._closed or save is None or self._overlay_save_task is not None:
            return
        with self._overlay_save_lock:
            if not self._pending_overlay_saves:
                return
        task = self._new_overlay_save_task(
            save,
            thread_name="overlay-settings-save",
        )
        task.signals.succeeded.connect(self._overlay_save_succeeded)
        task.signals.failed.connect(self._overlay_save_failed)
        task.signals.cancelled.connect(self._overlay_save_cancelled)
        self._overlay_save_task = task
        task.start()

    @Slot(object)
    def _overlay_save_succeeded(self, result: object) -> None:
        self._overlay_save_task = None
        with self._overlay_save_lock:
            self._overlay_saving = None
        if self._closed:
            return
        if not isinstance(result, _OverlaySettingsSaved):
            self._window.show_overlay_status(
                "번역 화면 저장 응답이 올바르지 않아 다음 실행에서 복원되지 않을 수 있습니다."
            )
        self._start_next_overlay_save()

    @Slot(object)
    def _overlay_save_failed(self, _error: object) -> None:
        self._overlay_save_task = None
        with self._overlay_save_lock:
            failed = self._overlay_saving
            if failed is not None:
                key = self._overlay_save_key(failed)
                if self._pending_overlay_saves.get(key) == failed:
                    del self._pending_overlay_saves[key]
            self._overlay_saving = None
        if self._closed:
            return
        self._window.show_overlay_status(
            "번역 화면 변경은 이번 실행에 적용했지만 저장하지 못했습니다."
        )
        self._start_next_overlay_save()

    @Slot()
    def _overlay_save_cancelled(self) -> None:
        self._overlay_save_task = None
        with self._overlay_save_lock:
            self._overlay_saving = None
        if not self._closed:
            self._start_next_overlay_save()

    @Slot(object)
    def save_hotkey_settings(self, request: object) -> None:
        dialog = self._window.hotkey_settings_dialog
        if self._closed:
            return
        if not isinstance(request, HotkeySettingsSaveRequest):
            dialog.show_save_error("저장할 단축키 설정이 올바르지 않습니다.")
            return
        replace_scope = self._replace_hotkey_scope
        if replace_scope is None:
            dialog.show_save_error("단축키 저장 기능을 사용할 수 없습니다.")
            return
        if self._active_task is not None:
            dialog.show_save_error("진행 중인 작업이 끝난 뒤 다시 저장해 주세요.")
            return
        dialog.setEnabled(False)

        def save_scope(
            _is_cancelled: Callable[[], bool],
            _emit_progress: Callable[[object], None],
        ) -> _HotkeySettingsSaved:
            return _HotkeySettingsSaved(
                replace_scope(request.scope_id, request.bindings)
            )

        self._start_task(
            save_scope,
            task_kind="hotkey-save",
            thread_name="hotkey-settings-save",
        )

    def open_ai_settings(self) -> None:
        if self._closed:
            return
        self._window.ai_settings_dialog.load_settings(self._ai_settings)
        self._window.show_ai_settings()

    def open_profile_translation_settings(self) -> None:
        if self._closed:
            return
        dialog = self._window.translation_settings_dialog
        profile = self._active_profile
        facade = self._translation_settings
        self._window.show_profile_translation_settings()
        if profile is None:
            dialog.show_error("현재 창 Profile을 먼저 선택해 주세요.")
            return
        if facade is None:
            dialog.show_error("Profile별 번역 설정 기능을 시작하지 못했습니다.")
            return
        if self._active_task is not None:
            dialog.show_error("다른 작업이 끝난 뒤 다시 열어 주세요.")
            return
        dialog.set_busy(True)
        self._start_task(
            lambda _is_cancelled, _emit_progress: facade.load(profile.id),
            task_kind="translation-settings-load",
            thread_name="translation-settings-load",
        )

    def save_profile_translation_settings(self) -> None:
        if self._closed or self._active_task is not None:
            return
        dialog = self._window.translation_settings_dialog
        profile = self._active_profile
        facade = self._translation_settings
        if profile is None or facade is None or dialog.profile_id != profile.id:
            dialog.show_error("활성 Profile 설정을 다시 불러와 주세요.")
            return
        try:
            fast_ai, detail_ai, prompt, fast_secret, detail_secret = (
                dialog.ai_prompt_value()
            )
        except (TypeError, ValueError) as error:
            dialog.show_error(f"입력한 AI · Prompt 설정을 확인해 주세요: {error}")
            return
        dialog.set_busy(True)
        self._cancel_active_profile_translation()
        self._clear_profile_enrichment_state()
        self._start_task(
            lambda _is_cancelled, _emit_progress: facade.save_ai_prompt(
                profile.id,
                fast_ai,
                detail_ai,
                prompt,
                fast_secret,
                detail_secret,
            ),
            task_kind="translation-settings-save",
            thread_name="translation-settings-save",
        )

    def save_profile_context_settings(self) -> None:
        if self._closed or self._active_task is not None:
            return
        dialog = self._window.translation_settings_dialog
        profile = self._active_profile
        facade = self._translation_settings
        if profile is None or facade is None or dialog.profile_id != profile.id:
            dialog.show_error("활성 Profile 문맥 설정을 다시 불러와 주세요.")
            return
        try:
            context_settings = dialog.context_value()
        except (TypeError, ValueError) as error:
            dialog.show_error(f"문맥 설정을 확인해 주세요: {error}")
            return
        dialog.set_busy(True)
        self._cancel_active_profile_translation()
        self._clear_profile_enrichment_state()
        self._start_task(
            lambda _is_cancelled, _emit_progress: facade.save_context(
                profile.id,
                context_settings,
            ),
            task_kind="translation-settings-context-save",
            thread_name="translation-settings-context-save",
        )

    def test_profile_ai_connection(self, stage: str) -> None:
        if self._closed or self._active_task is not None:
            return
        dialog = self._window.translation_settings_dialog
        probe = self._probe_profile_ai_connection
        if probe is None:
            dialog.show_error("Profile별 AI 연결 테스트를 시작하지 못했습니다.")
            return
        try:
            ai_profile, secret_update = dialog.ai_test_value(stage)
        except (TypeError, ValueError) as error:
            dialog.show_error(f"테스트할 AI 설정을 확인해 주세요: {error}")
            return
        if not ai_profile.enabled:
            dialog.show_error("연결 테스트할 AI Profile을 먼저 활성화해 주세요.")
            return
        dialog.set_busy(True)
        self._start_task(
            lambda is_cancelled, _emit_progress: probe(
                ai_profile,
                secret_update,
                is_cancelled,
            ),
            task_kind=f"translation-settings-ai-test-{stage}",
            thread_name=f"translation-settings-ai-test-{stage}",
        )

    def save_profile_glossary_entry(self) -> None:
        if self._closed or self._active_task is not None:
            return
        dialog = self._window.translation_settings_dialog
        profile = self._active_profile
        facade = self._translation_settings
        if profile is None or facade is None or dialog.profile_id != profile.id:
            dialog.show_error("활성 Profile 용어집을 다시 불러와 주세요.")
            return
        try:
            entry = dialog.glossary_entry_value()
        except (TypeError, ValueError) as error:
            dialog.show_error(f"용어집 항목을 확인해 주세요: {error}")
            return
        dialog.set_busy(True)
        self._cancel_active_profile_translation()
        self._clear_profile_enrichment_state()
        self._start_task(
            lambda _is_cancelled, _emit_progress: facade.save_glossary_entry(
                profile.id,
                entry,
            ),
            task_kind="translation-settings-glossary-save",
            thread_name="translation-settings-glossary-save",
        )

    def delete_profile_glossary_entry(self, entry_id: str) -> None:
        if self._closed or self._active_task is not None:
            return
        dialog = self._window.translation_settings_dialog
        profile = self._active_profile
        facade = self._translation_settings
        if (
            profile is None
            or facade is None
            or dialog.profile_id != profile.id
            or not isinstance(entry_id, str)
        ):
            dialog.show_error("삭제할 활성 Profile 용어집 항목을 다시 선택해 주세요.")
            return
        dialog.set_busy(True)
        self._cancel_active_profile_translation()
        self._clear_profile_enrichment_state()
        self._start_task(
            lambda _is_cancelled, _emit_progress: facade.delete_glossary_entry(
                profile.id,
                entry_id,
            ),
            task_kind="translation-settings-glossary-delete",
            thread_name="translation-settings-glossary-delete",
        )

    def import_profile_glossary(self, path: str) -> None:
        if self._closed or self._active_task is not None:
            return
        dialog = self._window.translation_settings_dialog
        profile = self._active_profile
        facade = self._translation_settings
        if profile is None or facade is None or dialog.profile_id != profile.id:
            dialog.show_error("활성 Profile 용어집을 다시 불러와 주세요.")
            return
        if not isinstance(path, str) or not path:
            dialog.show_error("가져올 CSV 경로가 올바르지 않습니다.")
            return
        dialog.set_busy(True)
        self._cancel_active_profile_translation()
        self._clear_profile_enrichment_state()

        def import_csv(
            _is_cancelled: Callable[[], bool],
            _emit_progress: Callable[[object], None],
        ) -> TranslationSettingsView:
            csv_text = Path(path).read_text(encoding="utf-8-sig")
            return facade.apply_import(profile.id, parse_glossary_csv(csv_text))

        self._start_task(
            import_csv,
            task_kind="translation-settings-glossary-import",
            thread_name="translation-settings-glossary-import",
        )

    def export_profile_glossary(self, path: str) -> None:
        if self._closed or self._active_task is not None:
            return
        dialog = self._window.translation_settings_dialog
        profile = self._active_profile
        view = self._translation_settings_view
        if (
            profile is None
            or view is None
            or view.settings.profile_id != profile.id
            or dialog.profile_id != profile.id
        ):
            dialog.show_error("내보낼 활성 Profile 용어집을 다시 불러와 주세요.")
            return
        if not isinstance(path, str) or not path:
            dialog.show_error("내보낼 CSV 경로가 올바르지 않습니다.")
            return
        dialog.set_busy(True)

        def export_csv(
            _is_cancelled: Callable[[], bool],
            _emit_progress: Callable[[object], None],
        ) -> _TranslationSettingsExported:
            Path(path).write_text(
                export_glossary_csv(view.settings),
                encoding="utf-8",
                newline="",
            )
            return _TranslationSettingsExported(path)

        self._start_task(
            export_csv,
            task_kind="translation-settings-glossary-export",
            thread_name="translation-settings-glossary-export",
        )

    def save_ai_server_settings(self) -> None:
        if self._closed:
            return
        if self._active_task is not None:
            self._window.ai_settings_dialog.show_other_task_busy()
            return
        settings = self._read_ai_settings()
        if settings is None:
            return
        if not self._persist_ai_settings(settings):
            return
        self._window.ai_settings_dialog.show_saved()

    def test_ai_connection(self) -> None:
        if self._closed:
            return
        if self._active_task is not None:
            self._window.ai_settings_dialog.show_other_task_busy()
            return
        settings = self._read_ai_settings()
        if settings is None:
            return
        if settings.provider_mode is AiProviderMode.DISABLED:
            self._window.ai_settings_dialog.show_invalid_settings()
            return
        if not self._persist_ai_settings(settings):
            return
        if self._probe_ai_connection is None:
            self._window.ai_settings_dialog.show_unexpected_error()
            return
        self._window.set_ai_probe_busy(True)
        self._start_task(
            lambda is_cancelled, _emit_progress: self._probe_ai_connection(
                settings,
                is_cancelled,
            ),
            task_kind="ai",
            thread_name="ai-connection-probe",
        )

    def cancel_ai_connection_test(self) -> None:
        if self._closed or self._active_operation != "ai":
            return
        task = self._active_task
        if task is None:
            return
        self._window.ai_settings_dialog.show_cancelling()
        task.cancel()

    def refresh_game_windows(self) -> None:
        self._submit_window_refresh(self._tracker.discover, announce=True)

    def connect_selected_game(self) -> None:
        if self._closed or self._active_task is not None:
            return
        selected = self._window.selected_game_window()
        if selected is None:
            self._window.show_game_window_error(
                "연결할 번역 대상 창을 선택해 주세요."
            )
            return
        try:
            matcher = (
                self._active_profile.matcher
                if self._active_profile is not None
                and self._active_profile.matcher.matches_stable_identity(selected)
                else None
            )
            result = self._tracker.select(selected, matcher)
        except ValueError as error:
            self._window.show_game_selection_error(str(error))
            return
        if (
            self._active_profile is not None
            and not self._active_profile.matcher.matches_stable_identity(selected)
        ):
            self._set_active_profile(None)
        self._render(result)

    def restore_active_profile(self) -> None:
        if self._closed or self._active_task is not None:
            return
        profile = self._active_profile
        if profile is None:
            return
        self._window.set_window_scan_busy(True, announce=False)
        self._start_task(
            lambda _is_cancelled, _emit_progress: self._tracker.restore(
                profile.matcher
            ),
            task_kind="window",
            thread_name="profile-window-restore",
        )

    def open_profile_editor(self) -> None:
        if self._closed or self._active_task is not None:
            return
        manager = self._profile_manager
        if manager is None:
            self._window.show_profile_error("창 설정 저장 기능을 사용할 수 없습니다.")
            return
        target = self._tracker.current
        if target is None or target.minimized:
            self._window.show_profile_error(
                "번역 대상 창을 연결하고 최소화를 해제한 뒤 영역을 설정해 주세요."
            )
            return
        self._window.set_profile_busy(
            True,
            message="번역 대상 화면과 저장된 영역을 불러오고 있습니다…",
        )

        def load_editor(
            _is_cancelled: Callable[[], bool],
            _emit_progress: Callable[[object], None],
        ) -> _ProfileEditorLoaded:
            profiles = manager.list()
            exact_matching = tuple(
                profile for profile in profiles if profile.matcher.matches(target)
            )
            stable_matching = tuple(
                profile
                for profile in profiles
                if profile.matcher.matches_stable_identity(target)
            )
            matching = exact_matching if exact_matching else stable_matching
            active = self._active_profile
            if active is not None and any(
                profile.id == active.id for profile in matching
            ):
                profile = active
                persisted = True
            elif len(matching) == 1:
                profile = matching[0]
                persisted = True
            elif len(matching) > 1:
                raise ValueError(
                    "현재 창과 일치하는 저장 설정이 여러 개입니다. "
                    "마지막 사용 설정을 다시 선택해 주세요."
                )
            else:
                profile = manager.new_from_window(target)
                persisted = False
            capture = self._capture_game_region.execute(target)
            tracking = self._tracker.refresh()
            if (
                persisted
                and (active is None or active.id != profile.id)
                and self._completion_matches_target(tracking, target)
            ):
                manager.set_active(profile.id)
            return _ProfileEditorLoaded(
                profile=profile,
                profiles=profiles,
                persisted=persisted,
                frame=capture.frame,
                target=target,
                tracking=tracking,
            )

        self._start_task(
            load_editor,
            task_kind="profile-load",
            thread_name="profile-editor-load",
        )

    def refresh_profile_capture(self) -> None:
        if self._closed or self._active_task is not None:
            return
        target = self._tracker.current
        if target is None or target.minimized:
            self._window.show_profile_error(
                "번역 대상 창을 복원한 뒤 화면을 다시 가져와 주세요."
            )
            return
        self._window.set_profile_busy(
            True,
            message="번역 대상 화면을 새로 가져오고 있습니다…",
        )
        self._start_task(
            lambda _is_cancelled, _emit_progress: _ProfileCaptureRefreshed(
                frame=self._capture_game_region.execute(target).frame,
                target=target,
                tracking=self._tracker.refresh(),
            ),
            task_kind="profile-capture",
            thread_name="profile-capture-refresh",
        )

    @Slot(object)
    def open_screen_region_editor(self, request: object) -> None:
        if self._closed or self._active_task is not None:
            return
        if not isinstance(request, ProfileScreenRegionEditRequest):
            self._window.show_profile_error("화면에서 조정할 영역 정보가 올바르지 않습니다.")
            return
        dialog_profile = self._window.profile_editor_dialog.profile
        target = self._tracker.current
        if (
            dialog_profile is None
            or dialog_profile.id != request.profile_id
            or dialog_profile.updated_at != request.profile_updated_at
            or target is None
            or target.minimized
            or not dialog_profile.matcher.matches_stable_identity(target)
        ):
            self._window.show_profile_error(
                "번역 대상 창이나 설정이 바뀌어 화면 영역 편집을 시작하지 않았습니다."
            )
            return
        self._screen_region_session = _ScreenRegionEditSession(request, target)
        self._update_auto_translation_target(None)
        self._window.profile_editor_dialog.hide()
        try:
            self._window.screen_region_editor.open_for(target, request.rect)
        except Exception:
            self._screen_region_session = None
            self._update_auto_translation_target(target)
            self._window.profile_editor_dialog.show()
            self._window.show_profile_error(
                "번역 대상 화면 위에 영역 편집기를 표시하지 못했습니다."
            )

    @Slot(object)
    def _screen_region_confirmed(self, rect: object) -> None:
        session = self._screen_region_session
        self._screen_region_session = None
        dialog = self._window.profile_editor_dialog
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        profile = dialog.profile
        if (
            session is None
            or not isinstance(rect, NormalizedRect)
            or profile is None
            or profile.id != session.request.profile_id
            or profile.updated_at != session.request.profile_updated_at
            or not self._same_window_geometry(session.target, self._tracker.current)
        ):
            dialog.show_error(
                "번역 대상 창 상태가 바뀌어 화면에서 조정한 영역을 적용하지 않았습니다."
            )
            self._update_auto_translation_target(self._tracker.current)
            return
        try:
            dialog.apply_screen_region_rect(session.request.region_id, rect)
        except (TypeError, ValueError) as error:
            dialog.show_error(str(error))
        self._update_auto_translation_target(self._tracker.current)

    @Slot()
    def _screen_region_cancelled(self) -> None:
        had_session = self._screen_region_session is not None
        self._screen_region_session = None
        if not had_session or self._closed:
            return
        dialog = self._window.profile_editor_dialog
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        dialog.show_error("번역 대상 화면 영역 편집을 취소했습니다.")
        self._update_auto_translation_target(self._tracker.current)

    @Slot(object)
    def save_game_profile(self, profile: object) -> None:
        if self._closed:
            return
        manager = self._profile_manager
        if manager is None or not isinstance(profile, GameProfile):
            self._window.show_profile_error("저장할 창 설정이 올바르지 않습니다.")
            return
        if self._active_task is not None:
            if self._active_operation == "window":
                self._pending_profile_save = profile
                self._window.set_profile_busy(
                    True,
                    message="번역 대상 창 상태를 확인한 뒤 설정을 저장합니다…",
                )
            else:
                self._window.show_profile_error(
                    "진행 중인 작업이 끝난 뒤 창 설정을 다시 저장해 주세요."
                )
            return
        target = self._tracker.current
        if (
            target is None
            or target.minimized
            or not profile.matcher.matches_stable_identity(target)
        ):
            self._window.show_profile_error(
                "연결된 번역 대상 창이 바뀌어 설정을 저장하지 않았습니다."
            )
            return
        preview_frame = self._profile_editor_frame
        self._window.set_profile_busy(True, message="창 설정을 저장하고 있습니다…")

        def save_profile(
            _is_cancelled: Callable[[], bool],
            _emit_progress: Callable[[object], None],
        ) -> _ProfileSaved:
            saved = manager.save(profile)
            preview_path: str | None = None
            preview_error: Exception | None = None
            preview_saver = self._save_profile_preview
            if preview_saver is not None and preview_frame is not None:
                try:
                    saved_preview = preview_saver(
                        saved.id,
                        saved.updated_at,
                        preview_frame,
                    )
                    if not isinstance(saved_preview, (str, Path)):
                        raise TypeError(
                            "save_profile_preview must return a path."
                        )
                    preview_path = str(saved_preview)
                    if not preview_path:
                        raise ValueError(
                            "save_profile_preview must return a non-empty path."
                        )
                except Exception as error:
                    preview_error = error
            tracking: WindowTrackingResult | None = None
            try:
                self._tracker.select(target, saved.matcher)
                tracking = self._tracker.refresh()
            except Exception:
                # The durable save is already complete. Window discovery is a
                # separate best-effort refresh and must not leave runtime state
                # using a different Profile from the database.
                pass
            return _ProfileSaved(
                profile=saved,
                target=target,
                tracking=tracking,
                preview_path=preview_path,
                preview_error=preview_error,
            )

        self._start_task(
            save_profile,
            task_kind="profile-save",
            thread_name="profile-save",
        )

    @Slot(str)
    def delete_game_profile(self, profile_id: str) -> None:
        if self._closed or self._active_task is not None:
            return
        manager = self._profile_manager
        if manager is None:
            self._window.show_profile_error("창 설정 삭제 기능을 사용할 수 없습니다.")
            return
        self._window.set_profile_busy(True, message="창 설정을 삭제하고 있습니다…")

        def delete_profile(
            _is_cancelled: Callable[[], bool],
            _emit_progress: Callable[[object], None],
        ) -> _ProfileDeleted:
            deleted_profile_id = profile_id if manager.delete(profile_id) else ""
            preview_error: Exception | None = None
            preview_deleter = self._delete_profile_preview
            if deleted_profile_id and preview_deleter is not None:
                try:
                    preview_deleter(deleted_profile_id)
                except Exception as error:
                    preview_error = error
            return _ProfileDeleted(deleted_profile_id, preview_error)

        self._start_task(
            delete_profile,
            task_kind="profile-delete",
            thread_name="profile-delete",
        )

    @Slot(object)
    def test_profile_region_ocr(self, region: object) -> None:
        if self._closed or self._active_task is not None:
            return
        previewer = self._preview_profile_region
        if isinstance(region, ProfileRegionTestRequest):
            test_profile = region.profile
            test_region = region.region
        elif isinstance(region, OcrRegion) and self._active_profile is not None:
            test_profile = self._active_profile
            test_region = region
        else:
            test_profile = None
            test_region = None
        if previewer is None or test_profile is None or test_region is None:
            self._window.profile_editor_dialog.show_ocr_error(
                "대사 읽기 시험 기능을 사용할 수 없습니다."
            )
            return
        target = self._tracker.current
        if (
            target is None
            or target.minimized
            or not test_profile.matcher.matches_stable_identity(target)
        ):
            self._window.profile_editor_dialog.show_ocr_error(
                "번역 대상 창을 복원한 뒤 다시 시험해 주세요."
            )
            return
        self._window.profile_editor_dialog.show_ocr_busy(True)
        self._window.set_profile_busy(True)
        self._start_task(
            lambda is_cancelled, _emit_progress: _ProfileOcrCompleted(
                preview=previewer.execute(
                    target,
                    test_region,
                    melon_ds_endpoint=test_profile.melon_ds_endpoint,
                    is_cancelled=is_cancelled,
                ),
                region=test_region,
                profile_id=test_profile.id,
                target=target,
                tracking=self._tracker.refresh(),
            ),
            task_kind="profile-ocr",
            thread_name="profile-region-ocr",
        )

    def capture_connected_game(self) -> None:
        if self._closed or self._active_task is not None:
            return
        if self._screen_region_session is not None:
            self._window.show_capture_error(
                "번역 대상 화면 영역 편집을 먼저 적용하거나 취소해 주세요."
            )
            return
        window = self._tracker.current
        if window is None:
            self._window.show_capture_error("연결된 번역 대상 창이 없습니다.")
            return
        if window.minimized:
            self._window.show_capture_error(
                "번역 대상 창이 최소화되어 있습니다. 창을 복원한 뒤 다시 시도해 주세요."
            )
            return
        self._window.set_capture_busy(True)
        self._start_task(
            lambda _is_cancelled, _emit_progress: _CaptureCompletion(
                result=self._capture_game_region.execute(window),
                target=window,
                tracking=self._tracker.refresh(),
            ),
            task_kind="capture",
            thread_name="game-client-capture",
        )

    def translate_connected_game(self) -> None:
        if self._closed or self._active_task is not None:
            return
        if self._screen_region_session is not None:
            self._window.show_translation_error(
                "번역 대상 화면 영역 편집을 먼저 적용하거나 취소해 주세요."
            )
            return
        profile = self._active_profile
        window = self._tracker.current
        if (
            self._run_profile_translation is not None
            and profile is not None
            and window is not None
            and profile.matcher.matches_stable_identity(window)
        ):
            self._start_profile_translation(
                ProfileTranslationScope.DEFAULT,
                guard=self._current_region_guard(),
            )
            return
        runner = self._run_default_translation
        if runner is None:
            self._window.show_translation_error(self._translation_unavailable_reason)
            return
        if self._ai_settings.provider_mode is AiProviderMode.DISABLED:
            self._window.show_translation_error(
                "설정에서 내장 로컬 또는 외부 AI 서버를 먼저 지정해 주세요."
            )
            return
        window = self._tracker.current
        if window is None:
            self._window.show_translation_error("연결된 번역 대상 창이 없습니다.")
            return
        if window.minimized:
            self._window.show_translation_error(
                "번역 대상 창이 최소화되어 있습니다. 창을 복원한 뒤 다시 시도해 주세요."
            )
            return

        self._translation_preview_correlation = None
        self._translation_overlay_target = self._overlay_target_for(window)
        self._overlay_preview_cards.clear()
        self._window.set_translation_busy(True)

        def run_translation(
            is_cancelled: Callable[[], bool],
            emit_progress: Callable[[object], None],
        ) -> _TranslationCompletion:
            preview_sink = _TaskTranslationPreviewSink(emit_progress)
            result = runner(
                window,
                is_cancelled,
                lambda: self._is_same_live_target(window),
                preview_sink,
            )
            return _TranslationCompletion(
                result=result,
                target=window,
                tracking=self._tracker.refresh(),
            )

        self._start_task(
            run_translation,
            task_kind="translation",
            thread_name="default-region-translation",
        )

    def _start_profile_translation(
        self,
        scope: ProfileTranslationScope,
        *,
        selected_region_id: str | None = None,
        guard: _RegionSelectorSession | None,
        auto_event: AutoDialogueEvent | None = None,
    ) -> None:
        if self._closed or self._active_task is not None:
            return
        if self._screen_region_session is not None:
            self._window.show_translation_error(
                "번역 대상 화면 영역 편집을 먼저 적용하거나 취소해 주세요."
            )
            return
        runner = self._run_profile_translation
        auto_runner = self._run_auto_translation
        profile = self._active_profile
        window = self._tracker.current
        if (runner is None and auto_event is None) or profile is None:
            self._window.show_translation_error(
                "저장된 Profile의 다중 영역 번역 기능을 사용할 수 없습니다."
            )
            return
        if auto_event is not None and auto_runner is None:
            self._window.show_auto_translation_status(
                "자동 번역 실행 기능을 사용할 수 없습니다."
            )
            return
        if self._ai_settings.provider_mode is AiProviderMode.DISABLED:
            self._window.show_translation_error(
                "설정에서 내장 로컬 또는 외부 AI 서버를 먼저 지정해 주세요."
            )
            return
        if (
            window is None
            or window.minimized
            or not profile.matcher.matches_stable_identity(window)
        ):
            self._window.show_translation_error(
                "번역 대상 창과 현재 Profile을 다시 확인해 주세요."
            )
            return
        if auto_event is not None and not self._auto_event_is_current(auto_event):
            return
        if guard is not None and not self._selector_session_is_current(guard):
            self._window.show_translation_error(
                "번역 대상 창이나 Profile이 바뀌어 영역 번역 요청을 취소했습니다."
            )
            return
        if scope is ProfileTranslationScope.SELECTED:
            selected_region = (
                None
                if selected_region_id is None
                else profile.region(selected_region_id)
            )
            if selected_region is None or not selected_region.enabled:
                self._window.show_translation_error(
                    "현재 사용할 수 있는 저장 번역 영역이 없습니다."
                )
                return
        elif selected_region_id is not None:
            raise ValueError("selected_region_id is only valid for SELECTED scope.")

        action_target = OverlayTarget.from_live(profile, window)
        self._cancel_active_profile_translation()
        self._clear_inplace_overlay()
        self._active_auto_generation = (
            None if auto_event is None else auto_event.generation
        )
        self._active_auto_epoch = None if auto_event is None else auto_event.epoch
        self._profile_translation_target = action_target
        self._active_translation_capture_group_id = None
        self._clear_profile_enrichment_state()
        self._translation_preview_correlation = None
        self._translation_overlay_target = self._overlay_target_for(window)
        if auto_event is None:
            self._overlay_confirmed_cards.clear()
        self._overlay_preview_cards.clear()
        scope_region = (
            profile.region(selected_region_id)
            if scope is ProfileTranslationScope.SELECTED
            else profile.default_region
        )
        self._window.set_translation_busy(
            True,
            scope_name=None if scope_region is None else scope_region.name,
        )

        def run_translation(
            is_cancelled: Callable[[], bool],
            emit_progress: Callable[[object], None],
        ) -> _ProfileTranslationCompletion:
            progress_sink = _TaskProfileTranslationProgressSink(emit_progress)
            if auto_event is None:
                if runner is None:
                    raise RuntimeError("profile translation runner is unavailable")
                result = runner(
                    window,
                    profile,
                    scope,
                    selected_region_id,
                    is_cancelled,
                    lambda _group_id: action_target.is_current(
                        self._active_profile,
                        self._tracker.current,
                    ),
                    progress_sink,
                )
            else:
                detected = auto_event.detected
                if detected is None or auto_runner is None:
                    raise RuntimeError("automatic detected text is unavailable")
                result = auto_runner(
                    window,
                    profile,
                    detected,
                    is_cancelled,
                    lambda _group_id: action_target.is_current(
                        self._active_profile,
                        self._tracker.current,
                    ),
                    progress_sink,
                )
            return _ProfileTranslationCompletion(
                result=result,
                target=action_target,
                tracking=self._tracker.refresh(),
            )

        self._start_task(
            run_translation,
            task_kind="profile-translation",
            thread_name="profile-region-translation",
        )

    @Slot(object)
    def accept_auto_dialogue(self, event: object) -> None:
        if self._closed or not isinstance(event, AutoDialogueEvent):
            return
        if not self._auto_event_is_current(event):
            return
        target_key = self._auto_target_key(event)
        if target_key != self._auto_generation_target_key:
            self._auto_generation_target_key = target_key
            self._latest_auto_generation = None
            self._last_ready_auto_generation = None
            self._invalidated_auto_visual = None
        latest = self._latest_auto_generation
        if latest is not None and event.generation < latest:
            return
        if latest is None or event.generation > latest:
            self._latest_auto_generation = event.generation
        if event.decision is AutoDialogueDecision.VISUAL_INVALIDATED:
            self._invalidated_auto_visual = (event.epoch, event.generation)
            self._clear_inplace_overlay()
            self._render_overlay_surface()
            return
        if event.decision is AutoDialogueDecision.CLEARED:
            keep_edit_shell = (
                self._overlay_settings is not None
                and self._overlay_settings.mode is OverlayMode.EDITING
            )
            self._pending_auto_dialogue = None
            if self._active_auto_generation is not None:
                self._cancel_active_profile_translation()
            self._clear_overlay_state(clear_settings=False)
            if keep_edit_shell:
                # CLEARED removes every dialogue lineage, but the empty edit
                # chrome remains useful while the current live target is still
                # valid. _render_overlay_surface performs that target check.
                self._render_overlay_surface()
            self._window.show_auto_translation_status("자동 번역: 다음 대사 대기 중")
            return
        if event.decision is AutoDialogueDecision.CHANGING:
            self._pending_auto_dialogue = None
            if self._active_auto_generation is not None:
                self._cancel_active_profile_translation()
            self._preserve_confirmed_overlay_for_auto_transition()
            self._window.show_auto_translation_status("자동 번역: 새 대사 읽는 중…")
            return
        if event.decision is not AutoDialogueDecision.READY:
            return
        if self._last_ready_auto_generation == event.generation:
            return
        self._last_ready_auto_generation = event.generation
        self._invalidated_auto_visual = None
        self._preserve_confirmed_overlay_for_auto_transition()
        self._pending_auto_dialogue = event
        if self._active_auto_generation is not None:
            self._cancel_active_profile_translation()
        self._schedule_auto_dialogue_drain()

    def _schedule_auto_dialogue_drain(self) -> None:
        if not self._closed and not self._auto_drain_timer.isActive():
            self._auto_drain_timer.start()

    def _preserve_confirmed_overlay_for_auto_transition(self) -> None:
        """Drop provisional auto state without blanking the last confirmed card."""

        self._translation_preview_correlation = None
        self._profile_translation_target = None
        self._active_translation_capture_group_id = None
        self._clear_profile_enrichment_state()
        self._overlay_preview_cards.clear()
        self._clear_inplace_overlay()
        self._render_overlay_surface()

    @Slot()
    def _drain_auto_dialogue(self) -> None:
        event = self._pending_auto_dialogue
        if self._closed or event is None:
            return
        if not self._auto_event_is_current(event):
            self._pending_auto_dialogue = None
            return
        if (
            self._active_task is not None
            or self._pending_hotkey is not None
            or self._translation_batch
        ):
            self._schedule_auto_dialogue_drain()
            return
        self._pending_auto_dialogue = None
        self._window.show_auto_translation_status("자동 번역: 번역 중…")
        self._start_profile_translation(
            ProfileTranslationScope.DEFAULT,
            guard=None,
            auto_event=event,
        )

    def _auto_event_is_current(self, event: AutoDialogueEvent) -> bool:
        profile = self._active_profile
        window = self._tracker.current
        target = event.target
        return (
            profile is not None
            and profile.auto_translation.enabled
            and profile.id == target.profile.id
            and profile.updated_at == target.profile.updated_at
            and profile.default_region == target.region
            and self._same_window_geometry(target.window, window)
            and (
                self._expected_auto_epoch is None
                or event.epoch == self._expected_auto_epoch
            )
        )

    @staticmethod
    def _auto_target_key(event: AutoDialogueEvent) -> tuple[object, ...]:
        target = event.target
        window = target.window
        return (
            target.profile.id,
            target.profile.updated_at,
            target.region.id,
            window.window_id,
            window.process_id,
            window.client_x,
            window.client_y,
            window.client_width,
            window.client_height,
            window.dpi,
            event.epoch,
        )

    @Slot(bool)
    def toggle_inplace_translation(self, enabled: bool) -> None:
        if self._closed or not isinstance(enabled, bool):
            return
        callback = self._set_inplace_translation_enabled
        if callback is None:
            self._window.set_inplace_translation_checked(False)
            self._window.show_overlay_status(
                "원문 교체 실험을 사용할 수 없는 실행 환경입니다."
            )
            return
        try:
            callback(enabled)
        except Exception:
            self._window.set_inplace_translation_checked(False)
            self._window.show_overlay_status(
                "원문 교체 실험 상태를 변경하지 못했습니다."
            )
            return
        self._inplace_translation_enabled = enabled
        self._clear_inplace_overlay()
        self._render_overlay_surface()
        self._window.show_overlay_status(
            "원문 교체 실험: 자동 대사의 최종 번역을 대사칸에 표시합니다."
            if enabled
            else "원문 교체 실험을 껐습니다. 기존 카드 번역 화면을 사용합니다."
        )

    def _translate_queued_region(self, command: _QueuedRegionTranslation) -> None:
        if self._closed or self._active_task is not None:
            return
        if self._screen_region_session is not None:
            self._translation_batch = ()
            self._window.show_translation_error(
                "번역 대상 화면 영역 편집을 먼저 적용하거나 취소해 주세요."
            )
            return
        runner = self._run_region_translation
        if runner is None:
            self._translation_batch = ()
            self._window.show_translation_error(
                "저장 영역 번역 실행 기능을 사용할 수 없습니다."
            )
            return
        if self._ai_settings.provider_mode is AiProviderMode.DISABLED:
            self._translation_batch = ()
            self._window.show_translation_error(
                "설정에서 내장 로컬 또는 외부 AI 서버를 먼저 지정해 주세요."
            )
            return
        region = self._validated_guard_region(command.guard, command.region_id)
        window = self._tracker.current
        if region is None or window is None:
            self._translation_batch = ()
            self._window.show_translation_error(
                "번역 대상 창, Profile 또는 번역 영역이 바뀌어 요청을 취소했습니다."
            )
            return

        self._translation_preview_correlation = None
        self._translation_overlay_target = self._overlay_target_for(window)
        self._overlay_preview_cards.clear()
        self._window.set_translation_busy(True, scope_name=region.name)

        def run_translation(
            is_cancelled: Callable[[], bool],
            emit_progress: Callable[[object], None],
        ) -> _TranslationCompletion:
            preview_sink = _TaskTranslationPreviewSink(emit_progress)
            result = runner(
                window,
                region,
                is_cancelled,
                lambda: command.guard.target.is_current(
                    self._active_profile,
                    self._tracker.current,
                ),
                preview_sink,
            )
            return _TranslationCompletion(
                result=result,
                target=window,
                tracking=self._tracker.refresh(),
                selection_guard=command.guard,
                selected_region_id=region.id,
            )

        self._start_task(
            run_translation,
            task_kind="translation",
            thread_name="selected-region-translation",
        )

    @Slot(object)
    def dispatch_hotkey(self, invocation: object) -> None:
        """Coalesce native invocations and execute them only on the Qt thread."""

        if self._closed or not isinstance(invocation, HotkeyInvocation):
            return
        if invocation.action is HotkeyAction.TOGGLE_OVERLAY:
            self.toggle_overlay_visibility()
            return
        if invocation.action is HotkeyAction.TOGGLE_OVERLAY_EDITING:
            self.toggle_overlay_editing()
            return
        if invocation.action is HotkeyAction.TOGGLE_OVERLAY_INTERACTION:
            self.toggle_overlay_interaction()
            return
        if invocation.action is HotkeyAction.OPEN_REGION_SELECTOR:
            self.open_region_selector()
            return
        if invocation.action is HotkeyAction.SHOW_SHORTCUT_HELP:
            self.show_shortcut_help()
            return
        if invocation.action is HotkeyAction.RESET_CONTEXT:
            self.reset_dialogue_context()
            return
        if invocation.action in _TRANSLATION_HOTKEY_ACTIONS:
            guard: _RegionSelectorSession | None = None
            if invocation.action is HotkeyAction.TRANSLATE_REGION:
                guard = self._guard_for_direct_region_hotkey(invocation)
                if guard is None:
                    self._window.show_selector_status(
                        "현재 Profile에서 사용할 수 없는 영역 단축키를 무시했습니다."
                    )
                    return
            elif invocation.action in {
                HotkeyAction.TRANSLATE_DEFAULT_AND_ADDITIONAL,
                HotkeyAction.TRANSLATE_ALL_ENABLED,
            }:
                guard = self._current_region_guard()
                if guard is None:
                    self._window.show_selector_status(
                        "저장된 Profile과 번역 대상 창을 먼저 연결해 주세요."
                    )
                    return
            self._queue_translation_hotkey(invocation, guard=guard)
            return
        self._pending_hotkey = invocation
        self._schedule_hotkey_drain()

    def reset_dialogue_context(self) -> None:
        """Reset memory-only context immediately so hotkey coalescing cannot lose it."""

        if self._closed:
            return
        profile = self._active_profile
        if profile is None:
            self._window.show_profile_status(
                "대화 문맥을 초기화하려면 현재 창 Profile을 먼저 선택해 주세요."
            )
            return
        callback = self._reset_context
        if callback is None:
            self._window.show_profile_status(
                "대화 문맥 초기화 기능을 사용할 수 없습니다."
            )
            return
        try:
            generation = callback(profile.id)
            if isinstance(generation, bool) or not isinstance(generation, int):
                raise TypeError("reset_context must return an integer generation.")
            if generation < 0:
                raise ValueError("reset_context generation must be non-negative.")
        except Exception:
            self._window.show_profile_status(
                "대화 문맥을 초기화하지 못했습니다. 다시 시도해 주세요."
            )
            return
        self._window.show_profile_status("이전 대화 문맥을 초기화했습니다.")

    def _queue_translation_hotkey(
        self,
        invocation: HotkeyInvocation,
        *,
        guard: _RegionSelectorSession | None,
    ) -> None:
        self._pending_hotkey = invocation
        self._pending_hotkey_guard = guard
        self._translation_batch = ()
        if (
            self._active_operation in {"translation", "profile-translation"}
            and self._active_task is not None
        ):
            self._window.show_translation_cancelling()
        self._cancel_active_profile_translation()
        self._schedule_hotkey_drain()

    def cancel_translation(self) -> None:
        if self._closed or self._active_operation not in {
            "translation",
            "profile-translation",
        }:
            return
        task = self._active_task
        if task is None:
            return
        self._window.show_translation_cancelling()
        self._cancel_active_profile_translation()

    def _cancel_active_profile_translation(self) -> None:
        task = self._active_task
        if (
            task is not None
            and self._active_operation in {"translation", "profile-translation"}
        ):
            # Set the task's cancellation Event before aborting a blocking GDB
            # read.  Once recv() wakes, the acquisition lane must observe
            # cancellation instead of racing into its OCR fallback.
            task.cancel()
        callback = self._cancel_profile_translation
        if callback is not None:
            with suppress(Exception):
                callback()

    def close(self) -> bool:
        if self._closed:
            task = self._overlay_save_task
            return task is None or not task.is_alive
        self._closed = True
        self._poll_timer.stop()
        self._auto_drain_timer.stop()
        self._pending_auto_dialogue = None
        self._active_auto_generation = None
        self._active_auto_epoch = None
        self._update_auto_translation_target(None)
        self._window.screen_region_editor.cancel()
        active_task = self._active_task
        if active_task is not None:
            active_task.cancel()
        self._cancel_active_profile_translation()
        self._pending_hotkey = None
        self._pending_hotkey_guard = None
        self._pending_profile_save = None
        self._translation_batch = ()
        self._hotkey_drain_scheduled = False
        fast_task_drained = True
        if active_task is not None:
            fast_task_drained = active_task.wait(
                self._shutdown_wait_seconds
            )
        self._active_task = None
        self._active_operation = None
        self._translation_overlay_target = None
        self._profile_translation_target = None
        self._active_translation_capture_group_id = None
        self._clear_profile_enrichment_state()
        self._overlay_confirmed_cards.clear()
        self._overlay_preview_cards.clear()
        self._overlay_live_identity = None
        overlay_saves_drained = self._drain_overlay_saves_for_shutdown()
        self._clear_inplace_overlay()
        callback = self._set_inplace_translation_enabled
        if callback is not None:
            with suppress(Exception):
                callback(False)
        self._window.translation_overlay.clear()
        self._window.translation_overlay.close()
        self._window.inplace_translation_overlay.close()
        self._region_selector_session = None
        controller = self._region_selector_controller
        if controller is not None:
            controller.detach()
        self._window.shortcut_help_overlay.close()
        return fast_task_drained and overlay_saves_drained

    def close_region_selector_input(self) -> None:
        controller = self._region_selector_controller
        if controller is not None:
            controller.close_input_source()

    def _drain_overlay_saves_for_shutdown(self) -> bool:
        save = self._save_overlay_settings
        desired = (
            None
            if self._overlay_settings is None
            else _persisted_overlay_snapshot(self._overlay_settings)
        )
        if save is None:
            task = self._overlay_save_task
            return task is None or not task.is_alive
        with self._overlay_save_lock:
            if (
                self._overlay_save_task is None
                and not self._pending_overlay_saves
                and (
                    desired is None
                    or self._overlay_last_saved.get(self._overlay_save_key(desired))
                    == desired
                )
            ):
                return True
        deadline = monotonic() + self._shutdown_wait_seconds
        task = self._overlay_save_task
        if task is None:
            task = self._new_overlay_save_task(
                save,
                thread_name="overlay-settings-shutdown-save",
            )
            self._overlay_save_task = task
            task.start()
        if not task.wait(max(0.0, deadline - monotonic())):
            return False
        with self._overlay_save_lock:
            self._overlay_save_task = None
            failed = self._overlay_saving
            if failed is not None:
                failed_key = self._overlay_save_key(failed)
                if self._pending_overlay_saves.get(failed_key) == failed:
                    del self._pending_overlay_saves[failed_key]
                self._overlay_saving = None
            if desired is not None:
                key = self._overlay_save_key(desired)
                if self._overlay_last_saved.get(key) != desired:
                    self._pending_overlay_saves[key] = desired
            if not self._pending_overlay_saves:
                return True
        retry = self._new_overlay_save_task(
            save,
            thread_name="overlay-settings-shutdown-retry",
        )
        self._overlay_save_task = retry
        retry.start()
        drained = retry.wait(max(0.0, deadline - monotonic()))
        if drained:
            self._overlay_save_task = None
        with self._overlay_save_lock:
            return drained and not self._pending_overlay_saves

    def _new_overlay_save_task(
        self,
        save: Callable[[OverlaySettings], OverlaySettings],
        *,
        thread_name: str,
    ) -> _BackgroundTask:
        def persist(
            _is_cancelled: Callable[[], bool],
            _emit_progress: Callable[[object], None],
        ) -> _OverlaySettingsSaved:
            last_saved: OverlaySettings | None = None
            while True:
                with self._overlay_save_lock:
                    if not self._pending_overlay_saves:
                        if last_saved is None:
                            raise RuntimeError(
                                "Overlay save worker started without work."
                            )
                        return _OverlaySettingsSaved(last_saved)
                    key = next(iter(self._pending_overlay_saves))
                    settings = self._pending_overlay_saves[key]
                    self._overlay_saving = settings
                saved = save(settings)
                if not isinstance(saved, OverlaySettings) or saved != settings:
                    raise ValueError(
                        "save_overlay_settings must return the saved OverlaySettings."
                    )
                with self._overlay_save_lock:
                    if self._pending_overlay_saves.get(key) == settings:
                        del self._pending_overlay_saves[key]
                    self._overlay_last_saved[key] = saved
                    self._overlay_saving = None
                last_saved = saved

        return _BackgroundTask(persist, thread_name=thread_name)

    @staticmethod
    def _overlay_save_key(settings: OverlaySettings) -> tuple[str, str]:
        return settings.profile_id, settings.overlay_type.value

    def _schedule_hotkey_drain(self) -> None:
        if (
            self._closed
            or (self._pending_hotkey is None and not self._translation_batch)
            or self._hotkey_drain_scheduled
        ):
            return
        self._hotkey_drain_scheduled = True
        QTimer.singleShot(0, self._drain_pending_hotkey)

    @Slot()
    def _drain_pending_hotkey(self) -> None:
        self._hotkey_drain_scheduled = False
        if self._closed or (
            self._pending_hotkey is None and not self._translation_batch
        ):
            return
        if self._active_task is not None:
            self._hotkey_drain_scheduled = True
            QTimer.singleShot(25, self._drain_pending_hotkey)
            return
        invocation = self._pending_hotkey
        if invocation is None:
            command, *remaining = self._translation_batch
            self._translation_batch = tuple(remaining)
            self._translate_queued_region(command)
            return
        guard = self._pending_hotkey_guard
        self._pending_hotkey = None
        self._pending_hotkey_guard = None
        if invocation.action is HotkeyAction.TRANSLATE_DEFAULT and guard is None:
            self.translate_connected_game()
            return
        if self._run_profile_translation is not None:
            scope_by_action = {
                HotkeyAction.TRANSLATE_DEFAULT: ProfileTranslationScope.DEFAULT,
                HotkeyAction.TRANSLATE_DEFAULT_AND_ADDITIONAL: (
                    ProfileTranslationScope.DEFAULT_AND_ADDITIONAL
                ),
                HotkeyAction.TRANSLATE_ALL_ENABLED: ProfileTranslationScope.ALL_ENABLED,
                HotkeyAction.TRANSLATE_REGION: ProfileTranslationScope.SELECTED,
            }
            scope = scope_by_action.get(invocation.action)
            if scope is None:
                self._window.show_profile_status(
                    "이 단축키 동작은 다음 사용자 흐름 단계에서 사용할 수 있습니다."
                )
                return
            if guard is None or not self._selector_session_is_current(guard):
                self._window.show_translation_error(
                    "번역 대상 창이나 Profile이 바뀌어 영역 번역 요청을 취소했습니다."
                )
                return
            self._start_profile_translation(
                scope,
                selected_region_id=(
                    invocation.region_id
                    if scope is ProfileTranslationScope.SELECTED
                    else None
                ),
                guard=guard,
            )
            return
        if invocation.action is HotkeyAction.TRANSLATE_DEFAULT:
            profile = self._active_profile
            regions = () if profile is None else (profile.default_region,)
        elif invocation.action is HotkeyAction.TRANSLATE_DEFAULT_AND_ADDITIONAL:
            profile = self._active_profile
            regions = () if profile is None else profile.automatic_regions
        elif invocation.action is HotkeyAction.TRANSLATE_ALL_ENABLED:
            profile = self._active_profile
            regions = (
                ()
                if profile is None
                else (
                    profile.default_region,
                    *(
                        region
                        for region in profile.regions
                        if region.id != profile.default_region_id and region.enabled
                    ),
                )
            )
        elif invocation.action is HotkeyAction.TRANSLATE_REGION:
            profile = self._active_profile
            region = (
                None
                if profile is None or invocation.region_id is None
                else profile.region(invocation.region_id)
            )
            regions = () if region is None else (region,)
        else:
            self._window.show_profile_status(
                "이 단축키 동작은 다음 사용자 흐름 단계에서 사용할 수 있습니다."
            )
            return
        if guard is None or not self._selector_session_is_current(guard):
            self._window.show_translation_error(
                "번역 대상 창이나 Profile이 바뀌어 영역 번역 요청을 취소했습니다."
            )
            return
        commands = tuple(
            _QueuedRegionTranslation(region.id, guard)
            for region in regions
            if region.enabled
        )
        if not commands:
            self._window.show_translation_error(
                "현재 사용할 수 있는 저장 번역 영역이 없습니다."
            )
            return
        self._translation_batch = commands
        self._schedule_hotkey_drain()

    def refresh_connection(self) -> None:
        self._submit_window_refresh(self._tracker.refresh, announce=False)

    def _submit_window_refresh(
        self,
        operation: Callable[[], WindowTrackingResult],
        *,
        announce: bool,
    ) -> None:
        if self._closed or self._active_task is not None:
            return
        self._window.set_window_scan_busy(True, announce=announce)
        self._start_task(
            lambda _is_cancelled, _emit_progress: operation(),
            task_kind="window",
            thread_name="game-window-scan",
        )

    def _start_task(
        self,
        operation: BackgroundOperation,
        *,
        task_kind: str,
        thread_name: str,
    ) -> None:
        suspend_monitor = task_kind in {
            "capture",
            "profile-capture",
            "profile-ocr",
            "translation",
            "profile-translation",
        } and not (
            task_kind == "profile-translation"
            and self._active_auto_generation is not None
        )
        if suspend_monitor:
            self._set_auto_translation_suspended(True)
        task = _BackgroundTask(operation, thread_name=thread_name)
        task.signals.succeeded.connect(self._task_succeeded)
        task.signals.failed.connect(self._task_failed)
        task.signals.cancelled.connect(self._task_cancelled)
        task.signals.progressed.connect(self._task_progressed)
        self._active_task = task
        self._active_operation = task_kind
        self._active_task_suspended_auto = suspend_monitor
        task.start()

    def _task_signal_is_current(self) -> bool:
        sender = self.sender()
        if sender is None:
            return True
        task = self._active_task
        return task is not None and sender is task.signals

    @Slot(object)
    def _task_succeeded(self, result: object) -> None:
        if not self._task_signal_is_current():
            return
        operation = self._active_operation
        resume_auto_monitor = self._active_task_suspended_auto
        completed_automatic = (
            operation == "profile-translation"
            and self._active_auto_generation is not None
        )
        preview_correlation = self._translation_preview_correlation
        overlay_target = self._translation_overlay_target
        self._active_task = None
        self._active_operation = None
        self._active_task_suspended_auto = False
        if operation == "profile-translation":
            self._active_auto_generation = None
            self._active_auto_epoch = None
        self._translation_preview_correlation = None
        if operation == "translation":
            self._translation_overlay_target = None
        self._schedule_hotkey_drain()
        self._schedule_auto_dialogue_drain()
        if resume_auto_monitor:
            self._set_auto_translation_suspended(False)
        if self._closed:
            return
        if operation is not None and operation.startswith(
            "translation-settings-ai-test-"
        ):
            dialog = self._window.translation_settings_dialog
            if not isinstance(result, AiConnectionProbeResult):
                dialog.show_error("AI 연결 테스트 응답이 올바르지 않습니다.")
                return
            if result.status is AiConnectionProbeStatus.SUCCESS:
                dialog.show_message(
                    "연결 성공 · "
                    f"첫 응답 {result.first_delta_ms or 0:.0f}ms · "
                    f"전체 {result.stream_ms:.0f}ms"
                )
            elif result.status is AiConnectionProbeStatus.CANCELLED:
                dialog.show_message("AI 연결 테스트를 취소했습니다.")
            elif result.status is AiConnectionProbeStatus.PLAIN_VALIDATION_ERROR:
                dialog.show_error("서버 응답을 받았지만 한국어 plain 번역 검증에 실패했습니다.")
            else:
                dialog.show_error("AI endpoint에 연결하지 못했습니다.")
            return
        if operation == "translation-settings-glossary-export":
            dialog = self._window.translation_settings_dialog
            if not isinstance(result, _TranslationSettingsExported):
                dialog.show_error("용어집 CSV 내보내기 응답이 올바르지 않습니다.")
                return
            dialog.show_message(f"용어집 CSV를 저장했습니다: {result.path}")
            return
        if operation is not None and operation.startswith("translation-settings"):
            dialog = self._window.translation_settings_dialog
            if not isinstance(result, TranslationSettingsView):
                dialog.show_error("Profile별 번역 설정 응답이 올바르지 않습니다.")
                return
            profile = self._active_profile
            if profile is None or result.settings.profile_id != profile.id:
                dialog.show_error("활성 Profile이 바뀌어 이전 설정 결과를 적용하지 않았습니다.")
                return
            self._translation_settings_view = result
            self._refresh_translation_availability()
            if operation == "translation-settings-load":
                dialog.load_view(result, profile.name)
            elif operation == "translation-settings-save":
                dialog.show_saved(result, profile.name)
            elif operation == "translation-settings-context-save":
                dialog.show_updated(
                    result,
                    profile.name,
                    "문맥 설정을 저장했습니다. 기존 메모리 문맥은 초기화했습니다.",
                )
            elif operation == "translation-settings-glossary-import":
                dialog.show_updated(
                    result,
                    profile.name,
                    "CSV 항목을 검토 대기·비활성 상태로 가져왔습니다.",
                )
            else:
                dialog.show_updated(
                    result,
                    profile.name,
                    "용어집 변경을 저장하고 새 번역 요청에 반영했습니다.",
                )
            return
        if operation == "profile-hotkeys":
            if not isinstance(result, _ProfileHotkeysActivated):
                self._window.show_profile_status(
                    "창별 실행 설정 응답을 확인하지 못했습니다."
                )
                self._disable_overlay_runtime(
                    "번역 화면 설정을 확인하지 못해 화면 표시를 중지했습니다."
                )
                return
            profile = self._active_profile
            current_profile_id = None if profile is None else profile.id
            current_revision = None if profile is None else profile.updated_at
            if (
                result.profile_id != current_profile_id
                or result.profile_updated_at != current_revision
            ):
                return
            if result.hotkey_error is not None:
                self._window.show_profile_status(
                    "창별 단축키를 적용하지 못해 이전 단축키를 유지합니다."
                )
            elif result.configuration is not None:
                self._accept_hotkey_configuration(result.configuration)
                dialog = self._window.hotkey_settings_dialog
                if dialog.isVisible():
                    dialog.load_configuration(
                        result.configuration,
                        self._active_profile,
                    )
            if result.overlay_error is not None:
                self._disable_overlay_runtime(
                    "번역 화면 설정을 불러오지 못해 화면 표시를 중지했습니다."
                )
            elif result.overlay_settings is None:
                self._clear_overlay_state(clear_settings=True)
            else:
                self._overlay_runtime_failed = False
                loaded_settings = _persisted_overlay_snapshot(
                    result.overlay_settings
                )
                resolved_settings, repository_is_authoritative = (
                    self._resolve_reloaded_overlay_settings(loaded_settings)
                )
                if repository_is_authoritative:
                    self._accept_overlay_settings(
                        resolved_settings,
                        persist=False,
                    )
                else:
                    self._apply_overlay_settings_live(resolved_settings)
            if result.translation_settings_error is not None:
                self._translation_settings_view = None
            elif result.translation_settings_view is not None:
                self._translation_settings_view = result.translation_settings_view
                dialog = self._window.translation_settings_dialog
                if dialog.isVisible() and profile is not None:
                    dialog.load_view(result.translation_settings_view, profile.name)
            self._refresh_translation_availability()
            return
        if operation == "hotkey-save":
            dialog = self._window.hotkey_settings_dialog
            dialog.setEnabled(True)
            if not isinstance(result, _HotkeySettingsSaved):
                dialog.show_save_error(
                    "저장된 단축키 설정 응답을 확인하지 못했습니다."
                )
                return
            self._accept_hotkey_configuration(result.configuration)
            dialog.show_saved(result.configuration)
            return
        if operation == "ai":
            self._window.set_ai_probe_busy(False)
            if not isinstance(result, AiConnectionProbeResult):
                self._window.ai_settings_dialog.show_unexpected_error()
                return
            self._render_ai_probe(result)
            return
        if operation == "window":
            self._window.set_window_scan_busy(False, announce=False)
            if not isinstance(result, WindowTrackingResult):
                self._window.show_game_window_error(
                    "번역 대상 창 상태 응답이 올바르지 않습니다."
                )
                return
            self._render(result)
            self._drain_pending_profile_save()
            return
        if operation == "capture":
            self._window.set_capture_busy(False)
            if not isinstance(result, _CaptureCompletion):
                self._window.show_capture_error("캡처 응답이 올바르지 않습니다.")
                return
            self._render(result.tracking)
            live_window = result.tracking.window
            target = result.target
            same_target = (
                live_window is not None
                and live_window.window_id == target.window_id
                and live_window.process_id == target.process_id
            )
            if (
                result.tracking.state is not WindowTrackingState.CONNECTED
                or not same_target
                or live_window is None
                or live_window.minimized
            ):
                self._window.show_capture_error(
                    "번역 대상 창 상태가 바뀌어 이전 캡처 결과를 표시하지 않았습니다."
                )
                return
            self._window.show_capture_preview(
                result.result.frame,
                capture_ms=result.result.capture_ms,
                crop_ms=result.result.crop_ms,
                black_frame=result.result.black_frame,
            )
            return
        if operation == "profile-load":
            self._window.set_profile_busy(False)
            if not isinstance(result, _ProfileEditorLoaded):
                self._window.show_profile_error(
                    "창 설정 응답이 올바르지 않아 편집기를 열지 않았습니다."
                )
                return
            self._render(result.tracking)
            if not self._completion_matches_target(result.tracking, result.target):
                self._window.show_profile_error(
                    "번역 대상 창 상태가 바뀌어 영역 편집기를 열지 않았습니다."
                )
                return
            self._profile_editor_frame = result.frame
            self._saved_profiles = result.profiles
            self._publish_saved_profiles()
            if result.persisted:
                self._set_active_profile(result.profile)
            self._window.show_profile_editor(
                result.profile,
                result.frame,
                persisted=result.persisted,
            )
            return
        if operation == "profile-capture":
            self._window.set_profile_busy(False)
            if not isinstance(result, _ProfileCaptureRefreshed):
                self._window.show_profile_error(
                    "새 번역 대상 화면 응답이 올바르지 않아 표시하지 않았습니다."
                )
                return
            self._render(result.tracking)
            if not self._completion_matches_target(result.tracking, result.target):
                self._window.show_profile_error(
                    "번역 대상 창 상태가 바뀌어 새 화면을 표시하지 않았습니다."
                )
                return
            self._profile_editor_frame = result.frame
            self._window.profile_editor_dialog.show_capture_frame(result.frame)
            return
        if operation == "profile-save":
            self._window.set_profile_busy(False)
            if not isinstance(result, _ProfileSaved):
                self._window.show_profile_error(
                    "저장된 창 설정 응답이 올바르지 않습니다."
                )
                return
            if result.preview_path is not None:
                self._profile_preview_paths[result.profile.id] = result.preview_path
            else:
                self._profile_preview_paths.pop(result.profile.id, None)
            self._remember_saved_profile(result.profile)
            self._set_active_profile(result.profile)
            dialog = self._window.profile_editor_dialog
            dialog.load_profile(
                result.profile,
                self._profile_editor_frame,
                persisted=True,
            )
            if result.tracking is None:
                dialog.show_saved()
                if result.preview_error is not None:
                    dialog.show_error(
                        "창 설정은 저장했지만 예시 화면 파일은 보관하지 못했습니다."
                    )
                self._window.show_profile_status(
                    f"사용 중: {result.profile.name} · 기본 영역: "
                    f"{result.profile.default_region.name} · "
                    + (
                        "예시 화면 보관 실패 · "
                        if result.preview_error is not None
                        else ""
                    )
                    + "번역 대상 창 상태는 잠시 후 다시 확인합니다."
                )
                self._submit_window_refresh(self._tracker.refresh, announce=False)
                return
            self._render(result.tracking)
            if not self._completion_matches_target(result.tracking, result.target):
                self._window.show_profile_error(
                    "창 설정은 저장했습니다. 번역 대상 창 상태가 바뀌어 다시 연결해야 합니다."
                )
                return
            dialog.show_saved()
            if result.preview_error is not None:
                dialog.show_error(
                    "창 설정은 저장했지만 예시 화면 파일은 보관하지 못했습니다."
                )
            return
        if operation == "profile-delete":
            self._window.set_profile_busy(False)
            if not isinstance(result, _ProfileDeleted) or not result.profile_id:
                self._window.show_profile_error(
                    "삭제할 창 설정을 찾지 못했습니다."
                )
                return
            self._forget_saved_profile(result.profile_id)
            if (
                self._active_profile is not None
                and self._active_profile.id == result.profile_id
            ):
                self._set_active_profile(None)
            edited_profile = self._window.profile_editor_dialog.profile
            if edited_profile is not None and edited_profile.id == result.profile_id:
                self._profile_editor_frame = None
                self._window.profile_editor_dialog.reject()
            self._window.show_profile_status(
                "창 설정과 저장된 영역을 삭제했습니다."
                if result.preview_error is None
                else (
                    "창 설정은 삭제했지만 예시 화면 파일을 정리하지 못했습니다. "
                    "다음 실행에는 목록에 표시되지 않습니다."
                )
            )
            return
        if operation == "profile-ocr":
            self._window.set_profile_busy(False)
            if not isinstance(result, _ProfileOcrCompleted):
                self._window.profile_editor_dialog.show_ocr_error(
                    "글자 인식 시험 응답이 올바르지 않습니다."
                )
                return
            self._render(result.tracking)
            selected = self._window.profile_editor_dialog.selected_region
            if (
                not self._completion_matches_target(result.tracking, result.target)
                or selected is None
                or selected.id != result.region.id
                or self._window.profile_editor_dialog.profile is None
                or self._window.profile_editor_dialog.profile.id != result.profile_id
            ):
                self._window.profile_editor_dialog.show_ocr_error(
                    "번역 대상 창이나 선택 영역이 바뀌어 이전 시험 결과를 표시하지 않았습니다."
                )
                return
            preview = result.preview
            acquisition = preview.acquisition
            if acquisition is not None:
                if acquisition.status is AcquireRegionTextStatus.CANCELLED:
                    self._window.profile_editor_dialog.show_ocr_error(
                        "대사 읽기 시험을 취소했습니다."
                    )
                    return
                if acquisition.status is not AcquireRegionTextStatus.SUCCEEDED:
                    messages = {
                        AcquireRegionTextStatus.MELONDS_EMPTY: (
                            "melonDS에서 현재 대사를 찾지 못했습니다."
                        ),
                        AcquireRegionTextStatus.MELONDS_ERROR: (
                            "melonDS 직접 읽기에 실패했습니다. GDB 설정, ROM Game Code와 "
                            "대사 주소를 확인해 주세요."
                        ),
                        AcquireRegionTextStatus.WINDOW_MINIMIZED: (
                            "번역 대상 창을 복원한 뒤 다시 시험해 주세요."
                        ),
                        AcquireRegionTextStatus.BLACK_FRAME: (
                            "직접 읽기에 실패했고 화면도 검게 캡처되었습니다."
                        ),
                        AcquireRegionTextStatus.CAPTURE_ERROR: (
                            "직접 읽기와 화면 캡처에 모두 실패했습니다."
                        ),
                        AcquireRegionTextStatus.OCR_EMPTY: (
                            "직접 읽기와 화면 인식에서 대사를 찾지 못했습니다."
                        ),
                        AcquireRegionTextStatus.OCR_LOW_CONFIDENCE: (
                            "화면에서 글자를 찾았지만 인식 신뢰도가 낮습니다."
                        ),
                        AcquireRegionTextStatus.OCR_ERROR: (
                            "직접 읽기 이후 화면 글자 인식에도 실패했습니다."
                        ),
                    }
                    self._window.profile_editor_dialog.show_ocr_error(
                        messages[acquisition.status]
                    )
                    return
                source_label = (
                    "melonDS 직접 읽기"
                    if acquisition.resolved_kind is TextSourceKind.MELONDS_GDB
                    else "화면 글자 인식 (대체 경로)"
                )
                timing_parts = [
                    f"{source_label} {acquisition.timings.total_ms:.1f}ms"
                ]
                if acquisition.timings.melon_ds_ms:
                    timing_parts.append(
                        f"GDB {acquisition.timings.melon_ds_ms:.1f}ms"
                    )
                if acquisition.timings.ocr_ms:
                    timing_parts.append(f"OCR {acquisition.timings.ocr_ms:.1f}ms")
                self._window.profile_editor_dialog.show_ocr_result(
                    text=acquisition.text or "",
                    mean_confidence=acquisition.mean_confidence,
                    timing_text=" · ".join(timing_parts),
                )
                return
            if preview.capture is None:
                self._window.profile_editor_dialog.show_ocr_error(
                    "대사 읽기 시험 결과가 올바르지 않습니다."
                )
                return
            if preview.capture.black_frame:
                self._window.profile_editor_dialog.show_ocr_error(
                    "선택 영역이 검게 캡처되어 글자를 읽지 않았습니다."
                )
                return
            recognition = preview.recognition
            if recognition is None or recognition.status is OcrStatus.EMPTY:
                self._window.profile_editor_dialog.show_ocr_error(
                    "선택 영역에서 읽을 수 있는 글자를 찾지 못했습니다."
                )
                return
            if recognition.status is OcrStatus.LOW_CONFIDENCE:
                self._window.profile_editor_dialog.show_ocr_error(
                    "글자를 찾았지만 인식 신뢰도가 설정값보다 낮습니다."
                )
                return
            acceptance = assess_automatic_english_ocr(
                recognition.text,
                recognition.lines,
                profile_confidence_threshold=(
                    result.region.ocr_options.confidence_threshold
                ),
            )
            automatic_status = _automatic_ocr_preview_status(
                acceptance.decision,
                acceptance.reason,
            )
            self._window.profile_editor_dialog.show_ocr_result(
                text=recognition.text,
                mean_confidence=recognition.mean_confidence,
                timing_text=(
                    f"캡처 {preview.capture.capture_ms:.1f}ms · "
                    f"전처리 {recognition.preprocess_ms:.1f}ms · "
                    f"OCR {recognition.ocr_ms:.1f}ms · {automatic_status}"
                ),
            )
            return
        if operation == "profile-translation":
            self._window.set_translation_busy(False)
            if not isinstance(result, _ProfileTranslationCompletion):
                self._clear_overlay_state(clear_settings=False)
                self._window.show_translation_error(
                    "다중 영역 번역 처리 결과가 올바르지 않아 표시하지 않았습니다."
                )
                return
            self._render(result.tracking)
            current_group = self._active_translation_capture_group_id
            if (
                not result.target.is_current(
                    self._active_profile,
                    result.tracking.window,
                )
                or (
                    current_group is not None
                    and current_group != result.result.capture_group_id
                )
            ):
                self._clear_overlay_state(clear_settings=False)
                self._window.show_translation_error(
                    "번역 대상 창, Profile 또는 번역 그룹이 바뀌어 이전 결과를 표시하지 않았습니다."
                )
                return
            self._active_translation_capture_group_id = result.result.capture_group_id
            if result.result.status is ProfileTranslationStatus.CANCELLED:
                self._overlay_preview_cards.clear()
                self._render_overlay_surface()
                self._window.show_translation_error("번역을 취소했습니다.")
            elif result.result.status is ProfileTranslationStatus.STALE:
                self._clear_overlay_state(clear_settings=False)
                self._window.show_translation_error(
                    "번역 대상 창 상태가 바뀌어 이전 번역 결과를 표시하지 않았습니다."
                )
            elif result.result.status is ProfileTranslationStatus.FAILED:
                self._window.show_translation_error(
                    "선택한 영역에서 번역을 완료하지 못했습니다."
                )
            elif result.result.status is ProfileTranslationStatus.PARTIAL:
                self._window.show_translation_error(
                    "일부 영역만 번역했습니다. 번역되지 않은 영역을 확인해 주세요."
                )
            elif completed_automatic:
                self._window.show_auto_translation_status(
                    "자동 번역: 다음 대사 감시 중"
                )
            return
        if operation == "translation":
            self._window.set_translation_busy(False)
            if not isinstance(result, _TranslationCompletion):
                self._translation_batch = ()
                self._overlay_preview_cards.clear()
                self._render_overlay_surface()
                self._window.show_translation_error(
                    "번역 처리 결과가 올바르지 않아 표시하지 않았습니다."
                )
                return
            self._render(result.tracking)
            if not self._completion_matches_target(result.tracking, result.target):
                self._translation_batch = ()
                self._clear_overlay_state(clear_settings=False)
                self._window.show_translation_error(
                    "번역 대상 창 상태가 바뀌어 이전 번역 결과를 표시하지 않았습니다."
                )
                return
            if result.selection_guard is not None:
                correlated_regions = result.result.correlation.regions
                if (
                    result.selected_region_id is None
                    or len(correlated_regions) != 1
                    or correlated_regions[0].region_id
                    != result.selected_region_id
                    or self._validated_guard_region(
                        result.selection_guard,
                        result.selected_region_id,
                    )
                    is None
                ):
                    self._translation_batch = ()
                    self._clear_overlay_state(clear_settings=False)
                    self._window.show_translation_error(
                        "번역 대상 창, Profile 또는 영역이 바뀌어 "
                        "이전 번역 결과를 표시하지 않았습니다."
                    )
                    return
            if (
                preview_correlation is not None
                and preview_correlation != result.result.correlation
            ):
                self._translation_batch = ()
                self._overlay_preview_cards.clear()
                self._render_overlay_surface()
                self._window.show_translation_error(
                    "번역 응답의 연결 정보가 달라 결과를 표시하지 않았습니다."
                )
                return
            self._render_translation_result(result.result, overlay_target)

    @Slot(object)
    def _task_progressed(self, progress: object) -> None:
        if not self._task_signal_is_current():
            return
        if self._closed or self._active_operation not in {
            "translation",
            "profile-translation",
        }:
            return
        if self._active_operation == "profile-translation":
            self._profile_translation_progressed(progress)
            return
        if isinstance(progress, DefaultRegionTranslationPreview):
            expected = self._translation_preview_correlation
            if expected is not None and expected != progress.correlation:
                self._cancel_active_profile_translation()
                self._window.show_translation_error(
                    "다른 번역 요청의 임시 결과를 감지해 현재 작업을 취소했습니다."
                )
                return
            self._translation_preview_correlation = progress.correlation
            self._window.show_translation_stream_preview(
                source_text=progress.source_text,
                partial_translation=progress.translation,
                first_delta_ms=progress.first_delta_ms,
            )
            self._render_overlay_preview(progress)
            return
        if isinstance(progress, _TranslationPreviewCleared):
            expected = self._translation_preview_correlation
            if expected is None or expected == progress.correlation:
                self._overlay_preview_cards.clear()
                self._render_overlay_surface()
                self._window.clear_translation_stream_preview()

    def _profile_translation_progressed(self, progress: object) -> None:
        target = self._profile_translation_target
        profile = self._active_profile
        window = self._tracker.current
        if (
            self._active_auto_epoch is not None
            and self._expected_auto_epoch is not None
            and self._active_auto_epoch != self._expected_auto_epoch
        ):
            self._cancel_active_profile_translation()
            return
        if target is None or not target.is_current(profile, window):
            self._cancel_active_profile_translation()
            return
        if isinstance(progress, _ProfileTranslationStarted):
            current_group = self._active_translation_capture_group_id
            if current_group not in {None, progress.capture_group_id}:
                self._cancel_active_profile_translation()
                return
            self._active_translation_capture_group_id = progress.capture_group_id
            return
        if isinstance(progress, _TranslationPreviewCleared):
            correlation = progress.correlation
            if not self._profile_correlation_is_current(correlation):
                return
            region_id = correlation.regions[0].region_id
            self._overlay_preview_cards.pop(region_id, None)
            self._render_overlay_surface()
            self._window.clear_translation_stream_preview()
            return
        if isinstance(progress, _ProfileRegionPreview):
            preview = progress.preview
            if not self._profile_region_event_is_current(
                progress.region,
                preview.correlation,
            ):
                return
            self._profile_fast_correlations.setdefault(
                progress.region.id,
                preview.correlation,
            )
            self._window.show_translation_stream_preview(
                source_text=preview.source_text,
                partial_translation=preview.translation,
                first_delta_ms=preview.first_delta_ms,
            )
            self._render_overlay_preview(preview)
            return
        if isinstance(progress, _ProfileRegionCommitted):
            result = progress.result
            if not self._profile_region_event_is_current(
                progress.region,
                result.correlation,
            ):
                return
            self._profile_fast_correlations.setdefault(
                progress.region.id,
                result.correlation,
            )
            self._render_translation_result(
                result,
                self._translation_overlay_target,
            )
            self._drain_pending_enrichment(progress.region.id)
            return
        if isinstance(progress, _ProfileRegionFailed):
            if (
                progress.capture_group_id
                != self._active_translation_capture_group_id
                or profile is None
                or profile.region(progress.region.id) != progress.region
            ):
                return
            self._window.show_translation_error(
                f"{progress.region.name} 영역 번역을 완료하지 못했습니다."
            )

    def _profile_correlation_is_current(
        self,
        correlation: TranslationCorrelation,
    ) -> bool:
        if (
            len(correlation.regions) != 1
            or correlation.capture_group_id
            != self._active_translation_capture_group_id
            or correlation.stage is not TranslationStage.STAGE_1
            or correlation.regions[0].item_ids
        ):
            return False
        expected = self._profile_fast_correlations.get(
            correlation.regions[0].region_id
        )
        return expected is None or expected == correlation

    def _profile_region_event_is_current(
        self,
        region: OcrRegion,
        correlation: TranslationCorrelation,
    ) -> bool:
        profile = self._active_profile
        return (
            self._profile_correlation_is_current(correlation)
            and profile is not None
            and profile.region(region.id) == region
            and correlation.regions[0].region_id == region.id
        )

    @Slot(object, object)
    def accept_enrichment_commit(
        self,
        correlation: object,
        result: object,
    ) -> None:
        """Accept a queued worker commit only for the exact live fast card lineage."""

        if self._closed or not isinstance(correlation, TranslationCorrelation):
            return
        if not isinstance(result, (Stage1Result, Stage2Result)) or not (
            (
                correlation.stage is TranslationStage.STAGE_1
                and isinstance(result, Stage1Result)
            )
            or (
                correlation.stage is TranslationStage.STAGE_2
                and isinstance(result, Stage2Result)
            )
        ):
            return
        if not self._enrichment_correlation_is_current(correlation):
            return
        correlated = correlation.regions[0]
        card = self._overlay_confirmed_cards.get(correlated.region_id)
        if card is None or (
            correlation.stage is TranslationStage.STAGE_2
            and not card.stage1_items
        ):
            self._buffer_enrichment_commit(correlation, result)
            return
        if not self._apply_enrichment_commit(correlation, result):
            return
        if correlation.stage is TranslationStage.STAGE_1:
            self._drain_pending_enrichment(correlated.region_id)

    def _enrichment_correlation_is_current(
        self,
        correlation: TranslationCorrelation,
    ) -> bool:
        target = self._profile_translation_target
        profile = self._active_profile
        window = self._tracker.current
        if (
            target is None
            or not target.is_current(profile, window)
            or correlation.capture_group_id
            != self._active_translation_capture_group_id
            or len(correlation.regions) != 1
            or profile is None
        ):
            return False
        correlated = correlation.regions[0]
        if profile.region(correlated.region_id) is None:
            return False
        expected = self._profile_fast_correlations.get(correlated.region_id)
        return expected is None or self._same_sentence_lineage(
            expected,
            correlation,
        )

    @staticmethod
    def _same_sentence_lineage(
        expected: TranslationCorrelation,
        candidate: TranslationCorrelation,
    ) -> bool:
        if len(expected.regions) != 1 or len(candidate.regions) != 1:
            return False
        expected_region = expected.regions[0]
        candidate_region = candidate.regions[0]
        return (
            expected.capture_group_id == candidate.capture_group_id
            and expected.session_id == candidate.session_id
            and expected_region.region_id == candidate_region.region_id
            and expected_region.sentence_id == candidate_region.sentence_id
        )

    def _buffer_enrichment_commit(
        self,
        correlation: TranslationCorrelation,
        result: Stage1Result | Stage2Result,
    ) -> None:
        region_id = correlation.regions[0].region_id
        pending = self._pending_enrichment_commits.setdefault(region_id, [])
        if any(item.correlation.stage is correlation.stage for item in pending):
            return
        pending.append(_PendingEnrichmentCommit(correlation, result))
        pending.sort(
            key=lambda item: (
                0
                if item.correlation.stage is TranslationStage.STAGE_1
                else 1
            )
        )

    def _drain_pending_enrichment(self, region_id: str) -> None:
        pending = self._pending_enrichment_commits.pop(region_id, ())
        for item in pending:
            if self._enrichment_correlation_is_current(item.correlation):
                self._apply_enrichment_commit(item.correlation, item.result)

    def _apply_enrichment_commit(
        self,
        correlation: TranslationCorrelation,
        result: Stage1Result | Stage2Result,
    ) -> bool:
        correlated = correlation.regions[0]
        card = self._overlay_confirmed_cards.get(correlated.region_id)
        if card is None:
            return False
        fast_correlated = card.correlation.regions[0]
        if (
            card.correlation.capture_group_id != correlation.capture_group_id
            or card.correlation.session_id != correlation.session_id
            or fast_correlated.region_id != correlated.region_id
            or fast_correlated.sentence_id != correlated.sentence_id
        ):
            return False
        try:
            if isinstance(result, Stage1Result):
                stage1_region = next(
                    (
                        item
                        for item in result.regions
                        if item.region_id == correlated.region_id
                    ),
                    None,
                )
                if (
                    stage1_region is None
                    or len(result.regions) != 1
                    or stage1_region.translation != card.translation
                ):
                    return False
                updated = replace(
                    card,
                    correlation=correlation,
                    stage1_items=stage1_region.items,
                    stage2_details=(),
                    marked_unknown_item_ids=(
                        card.marked_unknown_item_ids.intersection(
                            item.item_id for item in stage1_region.items
                        )
                    ),
                )
            else:
                if tuple(
                    item.item_id for item in card.stage1_items
                ) != correlated.item_ids:
                    return False
                updated = replace(
                    card,
                    correlation=correlation,
                    stage2_details=result.details,
                )
        except (TypeError, ValueError):
            return False
        self._overlay_confirmed_cards[correlated.region_id] = updated
        self._render_overlay_surface(required_target=self._translation_overlay_target)
        return True

    @Slot(object, str, str, bool)
    def set_learning_item_unknown(
        self,
        correlation: object,
        region_id: str,
        item_id: str,
        checked: bool,
    ) -> None:
        """Keep one live learning selection in the current Presenter session."""

        settings = self._overlay_settings
        if (
            self._closed
            or not isinstance(correlation, TranslationCorrelation)
            or not isinstance(region_id, str)
            or not isinstance(item_id, str)
            or not isinstance(checked, bool)
            or settings is None
            or settings.mode is not OverlayMode.INTERACTIVE
            or not self._enrichment_correlation_is_current(correlation)
        ):
            return
        correlated = correlation.regions[0]
        card = self._overlay_confirmed_cards.get(region_id)
        view = self._window.translation_overlay.view
        view_card = (
            None
            if view is None
            else next(
                (item for item in view.cards if item.region_id == region_id),
                None,
            )
        )
        if (
            card is None
            or view is None
            or view.settings != settings
            or not view.target.is_current(
                self._active_profile,
                self._tracker.current,
            )
            or view_card != card
            or card.correlation != correlation
            or correlated.region_id != region_id
            or item_id not in correlated.item_ids
            or item_id not in {item.item_id for item in card.stage1_items}
        ):
            return
        marked = set(card.marked_unknown_item_ids)
        if checked:
            marked.add(item_id)
        else:
            marked.discard(item_id)
        updated_marked = frozenset(marked)
        if updated_marked == card.marked_unknown_item_ids:
            return
        if self._record_learning_item_selection is not None:
            try:
                queued = self._record_learning_item_selection(item_id, checked)
            except Exception:
                queued = False
            if queued is not True:
                self._render_overlay_surface(
                    required_target=self._translation_overlay_target
                )
                return
        try:
            self._overlay_confirmed_cards[region_id] = replace(
                card,
                marked_unknown_item_ids=updated_marked,
            )
        except (TypeError, ValueError):
            return
        self._render_overlay_surface(required_target=self._translation_overlay_target)

    @Slot(object)
    def accept_enrichment_progress(self, result: object) -> None:
        """Queued diagnostic hook; validated data arrives through the commit signal."""

        if self._closed or not isinstance(result, EnrichmentRunResult):
            return

    @Slot(object)
    def _task_failed(self, error: object) -> None:
        if not self._task_signal_is_current():
            return
        operation = self._active_operation
        resume_auto_monitor = self._active_task_suspended_auto
        self._active_task = None
        self._active_operation = None
        self._active_task_suspended_auto = False
        if operation == "profile-translation":
            self._active_auto_generation = None
            self._active_auto_epoch = None
        self._translation_preview_correlation = None
        if operation in {"translation", "profile-translation"}:
            self._translation_batch = ()
            self._clear_inplace_overlay()
            self._translation_overlay_target = None
            self._profile_translation_target = None
            self._active_translation_capture_group_id = None
            self._clear_profile_enrichment_state()
            self._overlay_preview_cards.clear()
            self._render_overlay_surface()
        self._schedule_hotkey_drain()
        self._schedule_auto_dialogue_drain()
        if resume_auto_monitor:
            self._set_auto_translation_suspended(False)
        if self._closed:
            return
        if operation is not None and operation.startswith("translation-settings"):
            message = (
                str(error)
                if isinstance(error, (ValueError, OSError, KeyError))
                else "Profile별 번역 설정을 처리하지 못했습니다."
            )
            self._window.translation_settings_dialog.show_error(message)
            return
        if operation == "profile-hotkeys":
            self._window.show_profile_status(
                "창별 실행 설정을 적용하지 못했습니다."
            )
            self._disable_overlay_runtime(
                "번역 화면 설정을 적용하지 못해 화면 표시를 중지했습니다."
            )
            return
        if operation == "hotkey-save":
            dialog = self._window.hotkey_settings_dialog
            dialog.setEnabled(True)
            dialog.show_save_error(
                "단축키를 저장하지 못했습니다. 이전 설정은 그대로 유지됩니다."
            )
            return
        if operation == "ai":
            self._window.set_ai_probe_busy(False)
            self._window.ai_settings_dialog.show_unexpected_error()
            return
        if operation == "capture":
            self._window.set_capture_busy(False)
            if isinstance(error, WindowMinimizedError):
                message = (
                    "번역 대상 창이 최소화되어 캡처할 수 없습니다. "
                    "창을 복원한 뒤 다시 시도해 주세요."
                )
            elif isinstance(error, CapabilityUnavailable):
                message = error.reason
            elif isinstance(error, (CaptureError, OSError)):
                message = f"번역 대상 화면 캡처 실패: {error}"
            else:
                message = "번역 대상 화면 캡처 중 예상하지 못한 오류가 발생했습니다."
            self._window.show_capture_error(message)
            self._submit_window_refresh(self._tracker.refresh, announce=False)
            return
        if operation in {"translation", "profile-translation"}:
            self._window.set_translation_busy(False)
            if isinstance(error, CapabilityUnavailable):
                self._run_default_translation = None
                self._run_region_translation = None
                self._run_profile_translation = None
                self._translation_unavailable_reason = (
                    "OCR 실행 환경을 초기화하지 못했습니다. 앱을 재시작해 주세요."
                )
                self._window.set_translation_available(
                    False,
                    reason=self._translation_unavailable_reason,
                )
                self._window.set_region_selector_available(
                    False,
                    reason=self._translation_unavailable_reason,
                )
                self._window.show_translation_error(
                    self._translation_unavailable_reason
                )
                return
            self._window.show_translation_error(
                "번역 처리 중 예상하지 못한 오류가 발생했습니다."
            )
            self._submit_window_refresh(self._tracker.refresh, announce=False)
            return
        if operation is not None and operation.startswith("profile-"):
            self._window.set_profile_busy(False)
            self._window.profile_editor_dialog.show_ocr_busy(False)
            if isinstance(error, WindowMinimizedError):
                message = "번역 대상 창이 최소화되어 있습니다. 창을 복원한 뒤 다시 시도해 주세요."
            elif isinstance(error, CapabilityUnavailable):
                message = error.reason
            elif isinstance(error, (CaptureError, OSError)):
                message = "번역 대상 화면이나 설정을 처리하지 못했습니다. 다시 시도해 주세요."
            else:
                message = "창 설정을 처리하는 중 예상하지 못한 오류가 발생했습니다."
            self._window.show_profile_error(message)
            if operation in {"profile-load", "profile-capture", "profile-ocr"}:
                self._submit_window_refresh(self._tracker.refresh, announce=False)
            return
        self._window.set_window_scan_busy(False, announce=False)
        if isinstance(error, CapabilityUnavailable):
            message = error.reason
        elif isinstance(error, OSError):
            message = f"번역 대상 창 탐색 실패: {error}"
        else:
            message = "번역 대상 창 탐색 중 예상하지 못한 오류가 발생했습니다."
        self._window.show_game_window_error(message)
        if operation == "window":
            self._drain_pending_profile_save()

    @Slot()
    def _task_cancelled(self) -> None:
        if not self._task_signal_is_current():
            return
        operation = self._active_operation
        resume_auto_monitor = self._active_task_suspended_auto
        self._active_task = None
        self._active_operation = None
        self._active_task_suspended_auto = False
        automatic_cancel = (
            operation == "profile-translation"
            and self._active_auto_generation is not None
        )
        if operation == "profile-translation":
            self._active_auto_generation = None
            self._active_auto_epoch = None
        self._translation_preview_correlation = None
        if operation in {"translation", "profile-translation"}:
            self._translation_batch = ()
            self._clear_inplace_overlay()
            self._translation_overlay_target = None
            self._profile_translation_target = None
            self._active_translation_capture_group_id = None
            self._clear_profile_enrichment_state()
            self._overlay_preview_cards.clear()
            self._render_overlay_surface()
        self._schedule_hotkey_drain()
        self._schedule_auto_dialogue_drain()
        if resume_auto_monitor:
            self._set_auto_translation_suspended(False)
        if self._closed:
            return
        if operation is not None and operation.startswith("translation-settings"):
            self._window.translation_settings_dialog.show_error(
                "Profile별 번역 설정 작업을 취소했습니다."
            )
            return
        if operation == "profile-hotkeys":
            return
        if operation == "hotkey-save":
            dialog = self._window.hotkey_settings_dialog
            dialog.setEnabled(True)
            dialog.show_save_error("단축키 저장을 취소했습니다.")
            return
        if operation == "ai":
            self._window.set_ai_probe_busy(False)
            self._window.ai_settings_dialog.show_cancelled()
            return
        if operation in {"translation", "profile-translation"}:
            self._window.set_translation_busy(False)
            if automatic_cancel and self._pending_auto_dialogue is not None:
                self._window.show_auto_translation_status(
                    "자동 번역: 새 대사로 전환 중…"
                )
            else:
                self._window.show_translation_error("번역을 취소했습니다.")
            return
        if operation is not None and operation.startswith("profile-"):
            self._window.set_profile_busy(False)
            self._window.profile_editor_dialog.show_ocr_error(
                "창 설정 작업을 취소했습니다."
            )
            return
        if operation == "window":
            self._window.set_window_scan_busy(False, announce=False)
            self._drain_pending_profile_save()

    def _read_ai_settings(self) -> AiSettings | None:
        try:
            return self._window.ai_settings_dialog.settings_value()
        except (TypeError, ValueError):
            self._window.ai_settings_dialog.show_invalid_settings()
            return None

    def _persist_ai_settings(self, settings: AiSettings) -> bool:
        self._cancel_active_profile_translation()
        self._clear_profile_enrichment_state()
        if self._save_ai_settings_callback is not None:
            try:
                self._save_ai_settings_callback(settings)
            except Exception:
                self._window.ai_settings_dialog.show_save_error()
                return False
        self._ai_settings = settings
        self._refresh_translation_availability()
        return True

    def _refresh_translation_availability(self) -> None:
        if (
            self._run_default_translation is None
            and self._run_profile_translation is None
        ):
            self._window.set_translation_available(
                False,
                reason=self._translation_unavailable_reason,
            )
            return
        profile = self._active_profile
        if profile is not None and self._translation_settings is not None:
            view = self._translation_settings_view
            if view is None or view.settings.profile_id != profile.id:
                self._window.set_translation_available(
                    False,
                    reason="Profile별 AI 설정을 불러오는 중입니다.",
                )
                return
            if not view.settings.fast_ai.enabled:
                self._window.set_translation_available(
                    False,
                    reason="Profile별 AI 설정에서 빠른 번역을 활성화해 주세요.",
                )
                return
            self._window.set_translation_available(True)
            return
        if self._ai_settings.provider_mode is AiProviderMode.DISABLED:
            self._window.set_translation_available(
                False,
                reason="설정에서 내장 로컬 또는 외부 AI 서버를 먼저 지정해 주세요.",
            )
            return
        self._window.set_translation_available(True)

    def _set_active_profile(self, profile: GameProfile | None) -> None:
        current = self._active_profile
        profile_revision_changed = (
            (current is None) != (profile is None)
            or (
                current is not None
                and profile is not None
                and (
                    current.id != profile.id
                    or current.updated_at != profile.updated_at
                )
            )
        )
        if profile_revision_changed:
            self._cancel_active_profile_translation()
        self._dismiss_region_selector()
        self._window.shortcut_help_overlay.hide()
        self._window.set_shortcut_help_available(
            False,
            reason="새 Profile의 활성 단축키 구성을 확인하고 있습니다.",
        )
        self._translation_batch = ()
        self._pending_auto_dialogue = None
        self._active_auto_generation = None
        self._active_auto_epoch = None
        self._auto_generation_target_key = None
        self._expected_auto_epoch = None
        self._latest_auto_generation = None
        self._last_ready_auto_generation = None
        self._invalidated_auto_visual = None
        self._pending_hotkey_guard = None
        self._active_profile = profile
        if (
            self._translation_settings_view is not None
            and (
                profile is None
                or self._translation_settings_view.settings.profile_id != profile.id
            )
        ):
            self._translation_settings_view = None
        self._window.set_active_profile(profile)
        self._refresh_translation_availability()
        self._update_auto_translation_target(self._tracker.current)
        self._publish_saved_profiles()
        self._clear_overlay_state(clear_settings=True)
        callback = self._on_active_profile_changed
        load_overlay = self._load_overlay_settings
        if (callback is None and load_overlay is None) or self._closed:
            return

        def apply_profile_hotkeys(
            _is_cancelled: Callable[[], bool],
            _emit_progress: Callable[[object], None],
        ) -> _ProfileHotkeysActivated:
            configuration: HotkeyConfiguration | None = None
            hotkey_error: Exception | None = None
            if callback is not None:
                try:
                    configuration = callback(profile)
                    if configuration is not None and not isinstance(
                        configuration,
                        HotkeyConfiguration,
                    ):
                        raise TypeError(
                            "on_active_profile_changed must return "
                            "HotkeyConfiguration or None."
                        )
                except Exception as error:
                    hotkey_error = error
            overlay_settings: OverlaySettings | None = None
            overlay_error: Exception | None = None
            if profile is not None and load_overlay is not None:
                try:
                    overlay_settings = load_overlay(profile.id)
                    if not isinstance(overlay_settings, OverlaySettings):
                        raise TypeError(
                            "load_overlay_settings must return OverlaySettings."
                        )
                    if overlay_settings.profile_id != profile.id:
                        raise ValueError(
                            "loaded Overlay settings belong to another Profile."
                        )
                except Exception as error:
                    overlay_error = error
            translation_settings_view: TranslationSettingsView | None = None
            translation_settings_error: Exception | None = None
            if profile is not None and self._translation_settings is not None:
                try:
                    translation_settings_view = self._translation_settings.load(
                        profile.id
                    )
                except Exception as error:
                    translation_settings_error = error
            return _ProfileHotkeysActivated(
                profile_id=None if profile is None else profile.id,
                profile_updated_at=(
                    None if profile is None else profile.updated_at
                ),
                configuration=configuration,
                hotkey_error=hotkey_error,
                overlay_settings=overlay_settings,
                overlay_error=overlay_error,
                translation_settings_view=translation_settings_view,
                translation_settings_error=translation_settings_error,
            )

        self._start_task(
            apply_profile_hotkeys,
            task_kind="profile-hotkeys",
            thread_name="profile-hotkey-activation",
        )

    def _update_auto_translation_target(self, window: GameWindow | None) -> None:
        callback = self._configure_auto_translation
        if callback is None:
            return
        profile = self._active_profile
        if (
            profile is None
            or not profile.auto_translation.enabled
            or window is None
            or window.minimized
            or not profile.matcher.matches_stable_identity(window)
            or self._screen_region_session is not None
        ):
            profile = None
            window = None
        try:
            revision = callback(profile, window)
            if (
                not isinstance(revision, bool)
                and isinstance(revision, int)
                and revision >= 1
            ):
                if revision != self._expected_auto_epoch:
                    self._invalidated_auto_visual = None
                    self._clear_inplace_overlay()
                self._expected_auto_epoch = revision
        except Exception:
            self._window.show_auto_translation_status(
                "자동 번역 감시를 갱신하지 못했습니다. 수동 번역은 계속 사용할 수 있습니다."
            )

    def _set_auto_translation_suspended(self, suspended: bool) -> None:
        callback = self._suspend_auto_translation
        if callback is None or self._closed:
            return
        try:
            callback(suspended)
        except Exception:
            self._window.show_auto_translation_status(
                "자동 번역 감시를 잠시 멈추지 못했습니다. 수동 기능은 계속 사용할 수 있습니다."
            )

    def _publish_saved_profiles(self) -> None:
        active_profile_id = (
            None if self._active_profile is None else self._active_profile.id
        )
        self._window.set_saved_profiles(
            self._saved_profiles,
            active_profile_id=active_profile_id,
            preview_paths=self._profile_preview_paths,
        )

    def _remember_saved_profile(self, profile: GameProfile) -> None:
        retained = tuple(
            saved for saved in self._saved_profiles if saved.id != profile.id
        )
        self._saved_profiles = (*retained, profile)
        self._publish_saved_profiles()

    def _forget_saved_profile(self, profile_id: str) -> None:
        self._saved_profiles = tuple(
            profile for profile in self._saved_profiles if profile.id != profile_id
        )
        self._profile_preview_paths.pop(profile_id, None)
        self._publish_saved_profiles()

    def _drain_pending_profile_save(self) -> None:
        profile = self._pending_profile_save
        if profile is None or self._closed or self._active_task is not None:
            return
        self._pending_profile_save = None
        self.save_game_profile(profile)

    def _current_region_guard(self) -> _RegionSelectorSession | None:
        profile = self._active_profile
        window = self._tracker.current
        if (
            profile is None
            or window is None
            or window.minimized
            or not profile.matcher.matches_stable_identity(window)
        ):
            return None
        return _RegionSelectorSession(
            snapshot=build_region_selector_snapshot(profile),
            target=OverlayTarget.from_live(profile, window),
        )

    def _guard_for_direct_region_hotkey(
        self,
        invocation: HotkeyInvocation,
    ) -> _RegionSelectorSession | None:
        configuration = self._hotkey_configuration
        profile = self._active_profile
        if (
            configuration is None
            or profile is None
            or configuration.effective.profile_id != profile.id
            or not any(
                entry.invocation == invocation
                for entry in configuration.effective.entries
            )
        ):
            return None
        guard = self._current_region_guard()
        if guard is None or invocation.region_id is None:
            return None
        return (
            guard
            if self._validated_guard_region(guard, invocation.region_id) is not None
            else None
        )

    def _selector_session_is_current(
        self,
        session: _RegionSelectorSession,
    ) -> bool:
        profile = self._active_profile
        window = self._tracker.current
        return (
            isinstance(session, _RegionSelectorSession)
            and session.snapshot.is_current(profile)
            and session.target.is_current(profile, window)
            and profile is not None
            and window is not None
            and profile.matcher.matches_stable_identity(window)
        )

    def _validated_guard_region(
        self,
        session: _RegionSelectorSession,
        region_id: str,
    ) -> OcrRegion | None:
        if not self._selector_session_is_current(session):
            return None
        profile = self._active_profile
        if profile is None:
            return None
        region = profile.region(region_id)
        return region if region is not None and region.enabled else None

    def _validated_selector_region(
        self,
        session: _RegionSelectorSession | None,
        region_id: str,
    ) -> OcrRegion | None:
        if session is None or not any(
            entry.region.id == region_id for entry in session.snapshot.entries
        ):
            return None
        return self._validated_guard_region(session, region_id)

    def _dismiss_region_selector(self) -> None:
        self._region_selector_session = None
        self._window.region_selector_overlay.dismiss()

    @staticmethod
    def _position_auxiliary_overlay(
        overlay: QWidget,
        window: GameWindow,
    ) -> None:
        width = min(overlay.width(), window.client_width)
        height = min(overlay.height(), window.client_height)
        overlay.resize(width, height)
        overlay.move(
            window.client_x + (window.client_width - width) // 2,
            window.client_y + (window.client_height - height) // 2,
        )

    def _is_same_live_target(self, target: GameWindow) -> bool:
        current = self._tracker.current
        return (
            not self._closed
            and current is not None
            and current.window_id == target.window_id
            and current.process_id == target.process_id
            and not current.minimized
        )

    @staticmethod
    def _same_window_geometry(
        expected: GameWindow,
        current: GameWindow | None,
    ) -> bool:
        return (
            current is not None
            and not current.minimized
            and expected.window_id == current.window_id
            and expected.process_id == current.process_id
            and expected.client_x == current.client_x
            and expected.client_y == current.client_y
            and expected.client_width == current.client_width
            and expected.client_height == current.client_height
            and expected.dpi == current.dpi
        )

    @staticmethod
    def _completion_matches_target(
        tracking: WindowTrackingResult,
        target: GameWindow,
    ) -> bool:
        live_window = tracking.window
        return (
            tracking.state is WindowTrackingState.CONNECTED
            and live_window is not None
            and live_window.window_id == target.window_id
            and live_window.process_id == target.process_id
            and not live_window.minimized
        )

    def _overlay_target_for(self, window: GameWindow) -> OverlayTarget | None:
        profile = self._active_profile
        settings = self._overlay_settings
        if (
            self._overlay_runtime_failed
            or profile is None
            or settings is None
            or settings.profile_id != profile.id
            or settings.mode in (OverlayMode.HIDDEN, OverlayMode.DISABLED)
            or window.minimized
            or not profile.matcher.matches_stable_identity(window)
        ):
            return None
        return OverlayTarget.from_live(profile, window)

    def _render_overlay_preview(
        self,
        preview: DefaultRegionTranslationPreview,
    ) -> None:
        if (
            self._inplace_translation_enabled
            and self._active_auto_generation is not None
        ):
            return
        target = self._translation_overlay_target
        profile = self._active_profile
        window = self._tracker.current
        if target is None:
            return
        if not target.is_current(profile, window):
            self._clear_overlay_state(clear_settings=False)
            return
        if profile is None or len(preview.correlation.regions) != 1:
            return
        correlated_region = preview.correlation.regions[0]
        region = profile.region(correlated_region.region_id)
        if region is None:
            return
        try:
            self._overlay_preview_cards[region.id] = OverlayTranslationCard(
                correlation=preview.correlation,
                region_name=region.name,
                source_text=preview.source_text,
                translation=preview.translation,
                provisional=True,
            )
        except (TypeError, ValueError):
            self._overlay_preview_cards.pop(region.id, None)
            return
        self._render_overlay_surface(required_target=target)

    def _finish_overlay_translation(
        self,
        result: DefaultRegionTranslationResult,
        target: OverlayTarget | None,
    ) -> None:
        profile = self._active_profile
        window = self._tracker.current
        self._try_show_inplace_translation(result)
        if target is None:
            return
        if not target.is_current(profile, window):
            self._clear_overlay_state(clear_settings=False)
            return
        if result.status is not DefaultRegionTranslationStatus.SUCCEEDED:
            self._render_overlay_surface(required_target=target)
            return
        if (
            profile is None
            or result.source_text is None
            or result.translation is None
            or len(result.correlation.regions) != 1
        ):
            self._render_overlay_surface(required_target=target)
            return
        region = profile.region(result.correlation.regions[0].region_id)
        if region is None:
            self._render_overlay_surface(required_target=target)
            return
        self._overlay_preview_cards.pop(region.id, None)
        try:
            self._overlay_confirmed_cards[region.id] = OverlayTranslationCard(
                correlation=result.correlation,
                region_name=region.name,
                source_text=result.source_text,
                translation=result.translation,
                provisional=False,
            )
        except (TypeError, ValueError):
            self._render_overlay_surface(required_target=target)
            return
        self._render_overlay_surface(required_target=target)

    def _try_show_inplace_translation(
        self,
        result: DefaultRegionTranslationResult,
    ) -> bool:
        surface = self._window.inplace_translation_overlay
        profile = self._active_profile
        window = self._tracker.current
        target = self._profile_translation_target
        generation = self._active_auto_generation
        epoch = self._active_auto_epoch
        snapshot = result.visual_snapshot
        settings = self._overlay_settings
        if (
            not self._inplace_translation_enabled
            or generation is None
            or epoch is None
            or (
                self._expected_auto_epoch is not None
                and epoch != self._expected_auto_epoch
            )
            or self._invalidated_auto_visual == (epoch, generation)
            or generation != self._latest_auto_generation
            or generation != self._last_ready_auto_generation
            or target is None
            or not target.is_current(profile, window)
            or profile is None
            or window is None
            or settings is None
            or settings.profile_id != profile.id
            or settings.mode is not OverlayMode.VISIBLE
            or result.status is not DefaultRegionTranslationStatus.SUCCEEDED
            or result.translation is None
            or result.resolved_text_source is not TextSourceKind.SCREEN_OCR
            or snapshot is None
            or profile.default_region.region_type is not RegionType.DIALOGUE
            or snapshot.pixel_rect
            != self._region_pixel_rect(window, profile.default_region.rect)
            or len(result.correlation.regions) != 1
            or result.correlation.stage is not TranslationStage.STAGE_1
            or result.correlation.regions[0].region_id != profile.default_region.id
        ):
            self._clear_inplace_overlay()
            return False
        try:
            surface.apply_view(snapshot, result.translation, window)
        except Exception:
            self._clear_inplace_overlay()
            return False
        self._inplace_visible_region_id = profile.default_region.id
        self._inplace_visible_target = target
        self._inplace_visible_correlation = result.correlation
        self._inplace_visible_generation = generation
        self._inplace_visible_epoch = epoch
        return True

    @staticmethod
    def _region_pixel_rect(
        window: GameWindow,
        region: NormalizedRect,
    ) -> PixelRect:
        left = min(
            max(floor(region.x * window.client_width), 0),
            window.client_width - 1,
        )
        top = min(
            max(floor(region.y * window.client_height), 0),
            window.client_height - 1,
        )
        right = min(
            max(ceil((region.x + region.width) * window.client_width), left + 1),
            window.client_width,
        )
        bottom = min(
            max(ceil((region.y + region.height) * window.client_height), top + 1),
            window.client_height,
        )
        return PixelRect(left, top, right - left, bottom - top)

    def _clear_inplace_overlay(self) -> None:
        self._inplace_visible_region_id = None
        self._inplace_visible_target = None
        self._inplace_visible_correlation = None
        self._inplace_visible_generation = None
        self._inplace_visible_epoch = None
        self._window.inplace_translation_overlay.clear()

    def _render_overlay_surface(
        self,
        *,
        required_target: OverlayTarget | None = None,
    ) -> None:
        overlay = self._window.translation_overlay
        profile = self._active_profile
        settings = self._overlay_settings
        window = self._tracker.current
        visible_target = self._inplace_visible_target
        if visible_target is not None and (
            not visible_target.is_current(profile, window)
            or settings is None
            or profile is None
            or settings.profile_id != profile.id
            or settings.mode is not OverlayMode.VISIBLE
        ):
            self._clear_inplace_overlay()
        if (
            self._overlay_runtime_failed
            or profile is None
            or settings is None
            or window is None
            or window.minimized
            or settings.profile_id != profile.id
            or not profile.matcher.matches_stable_identity(window)
        ):
            overlay.clear()
            return
        if required_target is not None and not required_target.is_current(
            profile,
            window,
        ):
            overlay.clear()
            return
        identity: tuple[object, ...] = (
            profile.id,
            profile.updated_at,
            window.window_id,
            window.process_id,
            window.client_x,
            window.client_y,
            window.client_width,
            window.client_height,
            window.dpi,
        )
        if self._overlay_live_identity not in (None, identity):
            self._clear_changed_overlay_target_lineage()
        self._overlay_live_identity = identity
        region_ids = list(self._overlay_confirmed_cards)
        region_ids.extend(
            region_id
            for region_id in self._overlay_preview_cards
            if region_id not in self._overlay_confirmed_cards
        )
        hidden_region_id = (
            self._inplace_visible_region_id
            if self._inplace_translation_enabled
            and self._window.inplace_translation_overlay.isVisible()
            else None
        )
        region_ids = [
            region_id for region_id in region_ids if region_id != hidden_region_id
        ]
        cards = tuple(
            self._overlay_preview_cards.get(region_id)
            or self._overlay_confirmed_cards[region_id]
            for region_id in region_ids
        )
        if not cards and settings.mode is not OverlayMode.EDITING:
            overlay.clear()
            return
        target = OverlayTarget.from_live(profile, window)
        try:
            overlay.apply_view(
                OverlayView(
                    settings=settings,
                    target=target,
                    cards=cards,
                ),
                window,
            )
        except Exception:
            self._disable_overlay_runtime(
                "번역 화면을 안전하게 표시하지 못해 화면 기능을 중지했습니다."
            )

    def _clear_changed_overlay_target_lineage(self) -> None:
        """Drop every result tied to the previous HWND/client geometry."""

        if self._active_auto_generation is not None:
            self._cancel_active_profile_translation()
        self._pending_auto_dialogue = None
        self._active_auto_generation = None
        self._active_auto_epoch = None
        self._auto_generation_target_key = None
        self._latest_auto_generation = None
        self._last_ready_auto_generation = None
        self._invalidated_auto_visual = None
        self._translation_preview_correlation = None
        self._clear_overlay_state(clear_settings=False)

    def _clear_overlay_display_state(self) -> None:
        self._overlay_confirmed_cards.clear()
        self._overlay_preview_cards.clear()
        self._overlay_live_identity = None
        self._translation_overlay_target = None
        self._clear_inplace_overlay()
        self._window.translation_overlay.clear()

    def _clear_overlay_state(self, *, clear_settings: bool) -> None:
        self._overlay_confirmed_cards.clear()
        self._overlay_preview_cards.clear()
        self._overlay_live_identity = None
        self._translation_overlay_target = None
        self._profile_translation_target = None
        self._active_translation_capture_group_id = None
        self._clear_profile_enrichment_state()
        self._clear_inplace_overlay()
        self._window.translation_overlay.clear()
        if clear_settings:
            self._overlay_settings = None
            self._overlay_runtime_failed = False
            self._window.set_overlay_available(
                False,
                reason="저장된 Profile의 번역 화면 설정이 필요합니다.",
            )

    def _disable_overlay_runtime(self, message: str) -> None:
        self._overlay_runtime_failed = True
        self._overlay_confirmed_cards.clear()
        self._overlay_preview_cards.clear()
        self._overlay_live_identity = None
        self._translation_overlay_target = None
        self._profile_translation_target = None
        self._active_translation_capture_group_id = None
        self._clear_profile_enrichment_state()
        self._clear_inplace_overlay()
        self._window.translation_overlay.clear()
        self._window.set_overlay_available(False, reason=message)
        self._window.show_overlay_status(message)

    def _clear_profile_enrichment_state(self) -> None:
        self._profile_fast_correlations.clear()
        self._pending_enrichment_commits.clear()

    def _render_translation_result(
        self,
        result: DefaultRegionTranslationResult,
        overlay_target: OverlayTarget | None = None,
    ) -> None:
        self._finish_overlay_translation(result, overlay_target)
        if result.status is DefaultRegionTranslationStatus.SUCCEEDED:
            if result.source_text is None or result.translation is None:
                self._window.show_translation_error(
                    "완료된 번역 결과가 올바르지 않아 표시하지 않았습니다."
                )
                return
            if result.resolved_text_source is TextSourceKind.MELONDS_GDB:
                confidence_text = "melonDS 직접 읽기"
            elif result.mean_confidence is None:
                confidence_text = ""
            else:
                fallback_label = (
                    "대체 OCR · " if result.text_source_fallback_used else ""
                )
                confidence_text = (
                    f"{fallback_label}OCR 신뢰도 "
                    f"{result.mean_confidence * 100:.0f}%"
                )
            self._window.show_translation_result(
                source_text=result.source_text,
                translation=result.translation,
                confidence_text=confidence_text,
                timing_text=self._format_translation_timings(result),
            )
            return

        ocr_scope = (
            "전체 Client"
            if self._active_profile is None
            else f"{self._active_profile.default_region.name} 영역"
        )
        messages = {
            DefaultRegionTranslationStatus.CANCELLED: "번역을 취소했습니다.",
            DefaultRegionTranslationStatus.STALE: (
                "번역 대상 창 상태가 바뀌어 이전 번역 결과를 표시하지 않았습니다."
            ),
            DefaultRegionTranslationStatus.WINDOW_MINIMIZED: (
                "번역 대상 창이 최소화되어 있습니다. 창을 복원한 뒤 다시 시도해 주세요."
            ),
            DefaultRegionTranslationStatus.BLACK_FRAME: (
                "번역 대상 화면이 검게 캡처되어 번역하지 않았습니다."
            ),
            DefaultRegionTranslationStatus.CAPTURE_ERROR: (
                "번역 대상 화면을 가져오지 못했습니다. 연결 상태를 확인해 주세요."
            ),
            DefaultRegionTranslationStatus.OCR_EMPTY: (
                f"{ocr_scope}에서 읽을 수 있는 영어 문장을 찾지 못했습니다."
            ),
            DefaultRegionTranslationStatus.OCR_LOW_CONFIDENCE: (
                "영어 문장 인식 신뢰도가 낮아 번역하지 않았습니다."
            ),
            DefaultRegionTranslationStatus.OCR_ERROR: (
                "영어 문장을 읽는 중 오류가 발생했습니다."
            ),
            DefaultRegionTranslationStatus.TEXT_SOURCE_EMPTY: (
                "melonDS에서 현재 대사를 찾지 못했습니다. 대사 주소와 문자 해석 설정을 "
                "확인해 주세요."
            ),
            DefaultRegionTranslationStatus.TEXT_SOURCE_ERROR: (
                "melonDS 직접 읽기에 실패했습니다. GDB, ROM Game Code와 대사 주소를 "
                "확인해 주세요."
            ),
            DefaultRegionTranslationStatus.TRANSLATION_INVALID: (
                "번역 결과를 안전하게 확인할 수 없어 표시하지 않았습니다."
            ),
            DefaultRegionTranslationStatus.CORRELATION_ERROR: (
                "다른 요청의 번역 응답을 감지해 결과를 표시하지 않았습니다."
            ),
            DefaultRegionTranslationStatus.PROVIDER_ERROR: (
                "AI 서버에서 번역을 완료하지 못했습니다. 연결 상태를 확인해 주세요."
            ),
        }
        self._window.show_translation_error(
            messages.get(
                result.status,
                "번역을 완료하지 못했습니다.",
            )
        )

    @staticmethod
    def _format_translation_timings(result: DefaultRegionTranslationResult) -> str:
        timings = result.timings
        first_token = (
            "없음"
            if timings.stage1_first_token_ms is None
            else f"{timings.stage1_first_token_ms:.0f}ms"
        )
        first_preview = (
            "없음"
            if timings.stage1_first_preview_ms is None
            else f"{timings.stage1_first_preview_ms:.0f}ms"
        )
        source_timing = (
            f"melonDS {timings.text_source_ms:.0f}ms · "
            if timings.text_source_ms > 0
            else ""
        )
        return (
            f"전체 {timings.total_stage1_ms:.0f}ms · "
            f"{source_timing}"
            f"캡처 {timings.capture_ms:.0f}ms · 영역 {timings.crop_ms:.0f}ms · "
            f"전처리 {timings.preprocess_ms:.0f}ms · OCR {timings.ocr_ms:.0f}ms · "
            f"모델 준비 {timings.model_load_ms:.0f}ms · "
            f"용어 확인 {timings.glossary_ms:.0f}ms · "
            f"첫 응답 {first_token} · 첫 미리보기 {first_preview} · "
            f"AI {timings.stage1_ai_ms:.0f}ms · 검사 {timings.validation_ms:.1f}ms"
        )

    def _render_ai_probe(self, result: AiConnectionProbeResult) -> None:
        dialog = self._window.ai_settings_dialog
        if result.status is AiConnectionProbeStatus.SUCCESS:
            timings = (
                result.first_delta_ms,
                result.stream_ms,
                result.validation_ms,
            )
            if any(
                isinstance(value, bool) or not isinstance(value, (int, float))
                for value in timings
            ):
                dialog.show_unexpected_error()
                return
            dialog.show_success(
                first_delta_ms=float(result.first_delta_ms),
                stream_ms=float(result.stream_ms),
                validation_ms=float(result.validation_ms),
            )
            return
        if result.status is AiConnectionProbeStatus.CANCELLED:
            dialog.show_cancelled()
            return
        if result.status is AiConnectionProbeStatus.TRANSPORT_ERROR:
            dialog.show_transport_error()
            return
        if result.status in {
            AiConnectionProbeStatus.CORRELATION_ERROR,
            AiConnectionProbeStatus.PLAIN_VALIDATION_ERROR,
        }:
            dialog.show_plain_validation_error()
            return
        dialog.show_unexpected_error()

    def _render(self, result: WindowTrackingResult) -> None:
        screen_session = self._screen_region_session
        if screen_session is not None and not self._same_window_geometry(
            screen_session.target,
            result.window,
        ):
            self._window.screen_region_editor.cancel()
        session = self._region_selector_session
        if session is not None and not session.target.is_current(
            self._active_profile,
            result.window,
        ):
            self._dismiss_region_selector()
        if self._window.shortcut_help_overlay.isVisible():
            if result.window is None or result.window.minimized:
                self._window.shortcut_help_overlay.hide()
            else:
                self._position_auxiliary_overlay(
                    self._window.shortcut_help_overlay,
                    result.window,
                )
        if result.state is WindowTrackingState.SELECTION_REQUIRED:
            self._update_auto_translation_target(None)
            self._clear_overlay_state(clear_settings=False)
            self._poll_timer.stop()
            self._window.show_game_windows(result.candidates)
            return
        if result.state is WindowTrackingState.DISCONNECTED:
            self._update_auto_translation_target(None)
            self._clear_overlay_state(clear_settings=False)
            if self._tracker.matcher is None:
                self._window.show_game_windows(())
            else:
                self._window.show_game_disconnected()
                self._poll_timer.start()
            return
        if result.window is None:
            self._update_auto_translation_target(None)
            self._clear_overlay_state(clear_settings=False)
            self._window.show_game_window_error(
                "연결된 번역 대상 창 정보가 없습니다."
            )
            return
        self._window.show_connected_game(
            result.window,
            reconnected=result.state is WindowTrackingState.RECONNECTED,
        )
        if result.window.minimized:
            self._update_auto_translation_target(None)
            self._clear_overlay_state(clear_settings=False)
        else:
            self._update_auto_translation_target(result.window)
            self._render_overlay_surface()
        self._poll_timer.start()
