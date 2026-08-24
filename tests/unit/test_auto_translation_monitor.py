from dataclasses import replace
from datetime import UTC, datetime
from threading import Event, Lock
from time import monotonic, sleep

from game_translator.application.auto_translation import AutoDialogueDecision
from game_translator.application.ports.text_source import TextSourceReadResult
from game_translator.application.source_visual import SourceVisualSnapshot
from game_translator.application.use_cases.capture_game_region import CaptureGameRegion
from game_translator.domain.auto_translation import AutoTranslationSettings
from game_translator.domain.models import (
    CapturedFrame,
    GameWindow,
    NormalizedRect,
    PixelRect,
    RegionType,
)
from game_translator.domain.ocr import (
    OcrBounds,
    OcrLine,
    OcrModelVariant,
    OcrPreprocessOptions,
    OcrRecognitionOptions,
    OcrStatus,
)
from game_translator.domain.profile import GameProfile, OcrRegion
from game_translator.domain.text_source import (
    MelonDsCpu,
    MelonDsEndpoint,
    MelonDsMemoryBinding,
    RegionTextSource,
    TextSourceKind,
)
from game_translator.domain.window_matcher import WindowMatcher
from game_translator.infrastructure.auto_translation import AutoTranslationMonitor


class _UnusedCaptureProvider:
    def __init__(self) -> None:
        self.calls = 0

    def capture_client(self, _window):
        self.calls += 1
        raise AssertionError("direct melonDS monitoring must bypass capture")


class _DirectTextProvider:
    def __init__(self) -> None:
        self.read_calls = 0
        self.cancel_calls = 0

    def read(self, _endpoint, _binding, *, is_cancelled):
        assert not is_cancelled()
        self.read_calls += 1
        return TextSourceReadResult("Mara waits.", 1.5)

    def cancel_active(self) -> bool:
        self.cancel_calls += 1
        return True


class _RecordingCleaner:
    def __init__(self) -> None:
        self.calls = []

    def clean(self, frame, pixel_rect, lines, *, coordinate_scale):
        self.calls.append((frame, pixel_rect, lines, coordinate_scale))
        return SourceVisualSnapshot(
            background=frame,
            pixel_rect=pixel_rect,
            content_bounds=OcrBounds(2, 2, frame.width - 2, frame.height - 2),
            cleanup_ms=1.25,
        )


class _RegionCaptureProvider:
    def __init__(self, frame: CapturedFrame) -> None:
        self.frame = frame
        self.calls = 0

    def capture_region(self, _window, _region):
        self.calls += 1
        return self.frame


class _OneShotRegionCaptureProvider(_RegionCaptureProvider):
    def __init__(self, frame: CapturedFrame) -> None:
        super().__init__(frame)
        self._lock = Lock()
        self._next_frame: CapturedFrame | None = None
        self.one_shot_used = Event()

    def queue_once(self, frame: CapturedFrame) -> None:
        with self._lock:
            self._next_frame = frame
            self.one_shot_used.clear()

    def capture_region(self, _window, _region):
        with self._lock:
            selected = self._next_frame or self.frame
            used_one_shot = self._next_frame is not None
            self._next_frame = None
            self.calls += 1
        if used_one_shot:
            self.one_shot_used.set()
        return selected


class _OcrRecognizer:
    def __init__(self, line: OcrLine) -> None:
        self.line = line
        self.calls = 0
        self.options = []

    def execute(self, _frame, options):
        self.calls += 1
        self.options.append(options)
        return _RecognizeResult(self.line)


class _RecognizeResult:
    def __init__(self, line: OcrLine) -> None:
        self.status = OcrStatus.OK
        self.text = line.text
        self.lines = (line,)
        self.mean_confidence = line.confidence
        self.preprocess_ms = 2.0
        self.ocr_ms = 3.0
        self.model_load_ms = 0.0


class _UnusedTextProvider:
    def read(self, *_args, **_kwargs):
        raise AssertionError("screen OCR monitoring must not read direct text")


class _MutableStatusRecognizer(_OcrRecognizer):
    def __init__(self, line: OcrLine) -> None:
        super().__init__(line)
        self.status = OcrStatus.OK

    def execute(self, _frame, options):
        self.calls += 1
        self.options.append(options)
        result = _RecognizeResult(self.line)
        result.status = self.status
        if self.status is OcrStatus.EMPTY:
            result.text = ""
        return result


class _BlockingCallRecognizer(_OcrRecognizer):
    def __init__(self, line: OcrLine, *, block_on_call: int) -> None:
        super().__init__(line)
        self.block_on_call = block_on_call
        self.entered = Event()
        self.release = Event()

    def execute(self, frame, options):
        result = super().execute(frame, options)
        if self.calls == self.block_on_call:
            self.entered.set()
            if not self.release.wait(1.5):
                raise TimeoutError("blocked OCR sample was not released")
        return result


class _RecoveringDirectTextProvider:
    def __init__(self) -> None:
        self.available = Event()

    def read(self, _endpoint, _binding, *, is_cancelled):
        assert not is_cancelled()
        if not self.available.is_set():
            raise OSError("direct source unavailable")
        return TextSourceReadResult("Mara waits.", 1.0)

    def cancel_active(self) -> bool:
        return True


class _AdvancingClock:
    def __init__(self, step_ms: int = 250) -> None:
        self._now_ns = 0
        self._step_ns = step_ms * 1_000_000

    def __call__(self) -> int:
        self._now_ns += self._step_ns
        return self._now_ns


def _wait_for_calls(recognizer: _OcrRecognizer, expected: int) -> None:
    deadline = monotonic() + 1.5
    while recognizer.calls < expected and monotonic() < deadline:
        sleep(0.01)
    assert recognizer.calls >= expected


def _window() -> GameWindow:
    return GameWindow(
        window_id=101,
        process_id=202,
        process_name="melonDS.exe",
        window_class="melonDS",
        title="[w1] [60/60] melonDS 1.1",
        client_x=10,
        client_y=20,
        client_width=640,
        client_height=480,
        minimized=False,
    )


def _profile() -> GameProfile:
    now = datetime(2026, 8, 22, tzinfo=UTC)
    region = OcrRegion(
        id="22222222-2222-4222-8222-222222222222",
        name="Dialogue",
        region_type=RegionType.DIALOGUE,
        rect=NormalizedRect(0.1, 0.6, 0.8, 0.3),
        enabled=True,
        is_additional_target=False,
        ocr_options=OcrRecognitionOptions(),
        context_enabled=True,
        text_source=RegionTextSource(
            kind=TextSourceKind.MELONDS_GDB,
            melon_ds=MelonDsMemoryBinding(
                MelonDsCpu.ARM9,
                0x02000100,
                max_bytes=128,
            ),
        ),
    )
    return GameProfile(
        id="11111111-1111-4111-8111-111111111111",
        game_id="33333333-3333-4333-8333-333333333333",
        game_name="NDS Game",
        name="melonDS",
        matcher=WindowMatcher(
            "melonDS.exe",
            "melonDS",
            r"\A\[w1\] \[\d+/\d+\] melonDS 1\.1\Z",
        ),
        default_region_id=region.id,
        regions=(region,),
        created_at=now,
        updated_at=now,
        melon_ds_endpoint=MelonDsEndpoint(expected_game_identity="IREO"),
        auto_translation=AutoTranslationSettings(
            enabled=True,
            poll_interval_ms=100,
            stability_ms=150,
            max_ocr_interval_ms=250,
        ),
    )


def _ocr_profile() -> GameProfile:
    profile = _profile()
    region = replace(
        profile.default_region,
        text_source=RegionTextSource(kind=TextSourceKind.SCREEN_OCR),
        ocr_options=OcrRecognitionOptions(
            model=OcrModelVariant.TINY,
            preprocess=OcrPreprocessOptions(scale=2.0),
        ),
    )
    return replace(
        profile,
        regions=(region,),
        melon_ds_endpoint=None,
        auto_translation=AutoTranslationSettings(
            enabled=True,
            poll_interval_ms=100,
            stability_ms=600,
            max_ocr_interval_ms=250,
        ),
    )


def test_monitor_polls_direct_text_until_ready_without_capture_or_ocr() -> None:
    capture = _UnusedCaptureProvider()
    source = _DirectTextProvider()
    cleaner = _RecordingCleaner()
    ready = Event()
    events = []

    def receive(event) -> None:
        events.append(event)
        if event.decision is AutoDialogueDecision.READY:
            ready.set()

    monitor = AutoTranslationMonitor(
        CaptureGameRegion(capture),
        lambda: (_ for _ in ()).throw(
            AssertionError("direct monitoring must not initialize OCR")
        ),
        source,
        receive,
        text_replacement_cleaner=cleaner,
    )
    monitor.configure(_profile(), _window())
    monitor.start()
    try:
        assert ready.wait(1.5)
        assert [event.decision for event in events[:2]] == [
            AutoDialogueDecision.CHANGING,
            AutoDialogueDecision.READY,
        ]
        assert events[-1].detected is not None
        assert events[-1].detected.text == "Mara waits."
        assert capture.calls == 0
        assert source.read_calls >= 2
        assert cleaner.calls == []
    finally:
        assert monitor.close()
    assert source.cancel_calls >= 1


def test_monitor_cleans_exact_ocr_frame_only_once_when_dialogue_becomes_ready() -> None:
    profile = _ocr_profile()
    pixel_rect = PixelRect(64, 288, 512, 144)
    pixels = bytes((64, 64, 64, 255)) * (pixel_rect.width * pixel_rect.height)
    frame = CapturedFrame(
        pixel_rect.width,
        pixel_rect.height,
        pixel_rect.width * 4,
        pixels,
        2.5,
    )
    capture = _RegionCaptureProvider(frame)
    line = OcrLine("Mara waits.", 0.94, OcrBounds(20, 16, 240, 72))
    recognizer = _OcrRecognizer(line)
    cleaner = _RecordingCleaner()
    ready = Event()
    events = []

    def receive(event) -> None:
        events.append(event)
        if event.decision is AutoDialogueDecision.READY:
            ready.set()

    monitor = AutoTranslationMonitor(
        CaptureGameRegion(capture),
        lambda: recognizer,
        _UnusedTextProvider(),
        receive,
        text_replacement_cleaner=cleaner,
        clock_ns=_AdvancingClock(),
    )
    monitor.configure(profile, _window())
    monitor.start()
    try:
        assert ready.wait(1.5)
    finally:
        assert monitor.close()

    assert recognizer.calls >= 2
    assert [event.decision for event in events[:2]] == [
        AutoDialogueDecision.CHANGING,
        AutoDialogueDecision.READY,
    ]
    assert len(cleaner.calls) == 1
    cleaned_frame, cleaned_rect, cleaned_lines, cleaned_scale = cleaner.calls[0]
    assert cleaned_frame is frame
    assert cleaned_rect == pixel_rect
    assert cleaned_lines == (line,)
    assert cleaned_scale == 2.0
    detected = events[-1].detected
    assert detected is not None
    assert detected.visual_snapshot is not None
    assert detected.visual_snapshot.pixel_rect == pixel_rect


def test_suspend_discards_inflight_ocr_before_detector_commit() -> None:
    profile = _ocr_profile()
    profile = replace(
        profile,
        auto_translation=replace(
            profile.auto_translation,
            stability_ms=150,
        ),
    )
    pixel_rect = PixelRect(64, 288, 512, 144)
    frame = CapturedFrame(
        pixel_rect.width,
        pixel_rect.height,
        pixel_rect.width * 4,
        bytes((64, 64, 64, 255)) * (pixel_rect.width * pixel_rect.height),
        2.5,
    )
    line = OcrLine("Mara waits.", 0.94, OcrBounds(20, 16, 240, 72))
    recognizer = _BlockingCallRecognizer(line, block_on_call=2)
    cleaner = _RecordingCleaner()
    ready = Event()
    events = []

    def receive(event) -> None:
        events.append(event)
        if event.decision is AutoDialogueDecision.READY:
            ready.set()

    monitor = AutoTranslationMonitor(
        CaptureGameRegion(_RegionCaptureProvider(frame)),
        lambda: recognizer,
        _UnusedTextProvider(),
        receive,
        text_replacement_cleaner=cleaner,
        clock_ns=_AdvancingClock(),
    )
    monitor.configure(profile, _window())
    monitor.start()
    try:
        assert recognizer.entered.wait(1.5)
        monitor.set_suspended(True)
        recognizer.release.set()
        sleep(0.2)
        assert not ready.is_set()

        monitor.set_suspended(False)
        assert ready.wait(1.5)
    finally:
        recognizer.release.set()
        assert monitor.close()

    assert [event.decision for event in events].count(
        AutoDialogueDecision.READY
    ) == 1
    assert len(cleaner.calls) == 1


def test_auto_ocr_applies_confidence_floor_before_creating_candidate() -> None:
    profile = _ocr_profile()
    region = replace(
        profile.default_region,
        ocr_options=replace(
            profile.default_region.ocr_options,
            confidence_threshold=0.2,
        ),
    )
    profile = replace(profile, regions=(region,))
    pixel_rect = PixelRect(64, 288, 512, 144)
    frame = CapturedFrame(
        pixel_rect.width,
        pixel_rect.height,
        pixel_rect.width * 4,
        bytes((64, 64, 64, 255)) * (pixel_rect.width * pixel_rect.height),
        1,
    )
    recognizer = _OcrRecognizer(
        OcrLine("faint English", 0.49, OcrBounds(20, 16, 240, 72))
    )
    cleaner = _RecordingCleaner()
    events = []
    monitor = AutoTranslationMonitor(
        CaptureGameRegion(_RegionCaptureProvider(frame)),
        lambda: recognizer,
        _UnusedTextProvider(),
        events.append,
        text_replacement_cleaner=cleaner,
        clock_ns=_AdvancingClock(),
    )
    monitor.configure(profile, _window())
    monitor.start()
    try:
        _wait_for_calls(recognizer, 2)
    finally:
        assert monitor.close()

    assert recognizer.options
    assert all(option.confidence_threshold == 0.5 for option in recognizer.options)
    assert events == []
    assert cleaner.calls == []


def test_non_latin_and_symbol_only_ocr_never_create_ready_candidate() -> None:
    profile = _ocr_profile()
    pixel_rect = PixelRect(64, 288, 512, 144)
    frame = CapturedFrame(
        pixel_rect.width,
        pixel_rect.height,
        pixel_rect.width * 4,
        bytes((64, 64, 64, 255)) * (pixel_rect.width * pixel_rect.height),
        1,
    )
    cleaner = _RecordingCleaner()
    for text in ("\u6f22\u5b57", "123!?", "Hello \u6f22"):
        recognizer = _OcrRecognizer(
            OcrLine(text, 0.99, OcrBounds(20, 16, 240, 72))
        )
        events = []
        monitor = AutoTranslationMonitor(
            CaptureGameRegion(_RegionCaptureProvider(frame)),
            lambda recognizer=recognizer: recognizer,
            _UnusedTextProvider(),
            events.append,
            text_replacement_cleaner=cleaner,
            clock_ns=_AdvancingClock(),
        )
        monitor.configure(profile, _window())
        monitor.start()
        try:
            _wait_for_calls(recognizer, 2)
        finally:
            assert monitor.close()
        assert events == []
    assert cleaner.calls == []


def test_ambiguous_a_or_i_requires_two_matching_ocr_samples() -> None:
    profile = replace(
        _ocr_profile(),
        auto_translation=AutoTranslationSettings(
            enabled=True,
            poll_interval_ms=100,
            stability_ms=150,
            max_ocr_interval_ms=250,
        ),
    )
    pixel_rect = PixelRect(64, 288, 512, 144)
    frame = CapturedFrame(
        pixel_rect.width,
        pixel_rect.height,
        pixel_rect.width * 4,
        bytes((64, 64, 64, 255)) * (pixel_rect.width * pixel_rect.height),
        1,
    )
    recognizer = _OcrRecognizer(OcrLine("I", 0.95, OcrBounds(20, 16, 40, 72)))
    ready = Event()
    events = []

    def receive(event) -> None:
        events.append(event)
        if event.decision is AutoDialogueDecision.READY:
            ready.set()

    monitor = AutoTranslationMonitor(
        CaptureGameRegion(_RegionCaptureProvider(frame)),
        lambda: recognizer,
        _UnusedTextProvider(),
        receive,
        clock_ns=_AdvancingClock(),
    )
    monitor.configure(profile, _window())
    monitor.start()
    try:
        assert ready.wait(1.5)
    finally:
        assert monitor.close()

    assert recognizer.calls >= 2
    assert [event.decision for event in events] == [AutoDialogueDecision.READY]
    assert events[0].detected is not None
    assert events[0].detected.text == "I"


def test_single_blank_does_not_clear_but_two_consecutive_blanks_do() -> None:
    profile = _ocr_profile()
    pixel_rect = PixelRect(64, 288, 512, 144)
    frame = CapturedFrame(
        pixel_rect.width,
        pixel_rect.height,
        pixel_rect.width * 4,
        bytes((64, 64, 64, 255)) * (pixel_rect.width * pixel_rect.height),
        1,
    )
    recognizer = _MutableStatusRecognizer(
        OcrLine("Mara waits.", 0.94, OcrBounds(20, 16, 240, 72))
    )
    ready = Event()
    cleared = Event()
    events = []

    def receive(event) -> None:
        events.append(event)
        if event.decision is AutoDialogueDecision.READY:
            ready.set()
        elif event.decision is AutoDialogueDecision.CLEARED:
            cleared.set()

    monitor = AutoTranslationMonitor(
        CaptureGameRegion(_RegionCaptureProvider(frame)),
        lambda: recognizer,
        _UnusedTextProvider(),
        receive,
        clock_ns=_AdvancingClock(),
    )
    monitor.configure(profile, _window())
    monitor.start()
    try:
        assert ready.wait(1.5)
        ready_calls = recognizer.calls
        recognizer.status = OcrStatus.EMPTY
        _wait_for_calls(recognizer, ready_calls + 1)
        recognizer.status = OcrStatus.OK
        sleep(0.2)
        assert not cleared.is_set()

        recognizer.status = OcrStatus.EMPTY
        assert cleared.wait(1.5)
    finally:
        assert monitor.close()

    assert [event.decision for event in events].count(AutoDialogueDecision.CLEARED) == 1


def test_two_rejected_ocr_samples_clear_without_creating_new_ready() -> None:
    profile = _ocr_profile()
    pixel_rect = PixelRect(64, 288, 512, 144)
    frame = CapturedFrame(
        pixel_rect.width,
        pixel_rect.height,
        pixel_rect.width * 4,
        bytes((64, 64, 64, 255)) * (pixel_rect.width * pixel_rect.height),
        1,
    )
    recognizer = _OcrRecognizer(
        OcrLine("Mara waits.", 0.94, OcrBounds(20, 16, 240, 72))
    )
    ready = Event()
    cleared = Event()
    events = []

    def receive(event) -> None:
        events.append(event)
        if event.decision is AutoDialogueDecision.READY:
            ready.set()
        elif event.decision is AutoDialogueDecision.CLEARED:
            cleared.set()

    monitor = AutoTranslationMonitor(
        CaptureGameRegion(_RegionCaptureProvider(frame)),
        lambda: recognizer,
        _UnusedTextProvider(),
        receive,
        clock_ns=_AdvancingClock(),
    )
    monitor.configure(profile, _window())
    monitor.start()
    try:
        assert ready.wait(1.5)
        ready_calls = recognizer.calls
        recognizer.line = OcrLine("\u6f22", 0.99, OcrBounds(20, 16, 80, 72))
        _wait_for_calls(recognizer, ready_calls + 1)
        recognizer.line = OcrLine(
            "Mara waits.",
            0.94,
            OcrBounds(20, 16, 240, 72),
        )
        sleep(0.2)
        assert not cleared.is_set()

        recognizer.line = OcrLine("\u6f22", 0.99, OcrBounds(20, 16, 80, 72))
        assert cleared.wait(1.5)
    finally:
        assert monitor.close()

    assert [event.decision for event in events].count(AutoDialogueDecision.READY) == 1
    assert [event.decision for event in events].count(AutoDialogueDecision.CLEARED) == 1


def test_material_visual_change_invalidates_only_the_ready_visual_snapshot() -> None:
    profile = _ocr_profile()
    pixel_rect = PixelRect(64, 288, 512, 144)
    original = CapturedFrame(
        pixel_rect.width,
        pixel_rect.height,
        pixel_rect.width * 4,
        bytes((48, 48, 48, 255)) * (pixel_rect.width * pixel_rect.height),
        1,
    )
    changed = replace(
        original,
        data=bytes((220, 220, 220, 255)) * (pixel_rect.width * pixel_rect.height),
    )
    capture = _RegionCaptureProvider(original)
    recognizer = _OcrRecognizer(
        OcrLine("Mara waits.", 0.94, OcrBounds(20, 16, 240, 72))
    )
    ready = Event()
    invalidated = Event()
    events = []

    def receive(event) -> None:
        events.append(event)
        if event.decision is AutoDialogueDecision.READY:
            ready.set()
        elif (
            ready.is_set()
            and event.decision is AutoDialogueDecision.VISUAL_INVALIDATED
        ):
            invalidated.set()

    monitor = AutoTranslationMonitor(
        CaptureGameRegion(capture),
        lambda: recognizer,
        _UnusedTextProvider(),
        receive,
        text_replacement_cleaner=_RecordingCleaner(),
        clock_ns=_AdvancingClock(),
    )
    assert monitor.configure(profile, _window()) == 1
    monitor.start()
    try:
        assert ready.wait(1.5)
        capture.frame = changed
        assert invalidated.wait(1.5)
    finally:
        assert monitor.close()

    ready_event = next(
        event for event in events if event.decision is AutoDialogueDecision.READY
    )
    invalidation = events[-1]
    assert invalidation.decision is AutoDialogueDecision.VISUAL_INVALIDATED
    assert invalidation.epoch == ready_event.epoch == 1


def test_single_material_or_black_capture_does_not_invalidate_snapshot() -> None:
    profile = _ocr_profile()
    pixel_rect = PixelRect(64, 288, 512, 144)
    original = CapturedFrame(
        pixel_rect.width,
        pixel_rect.height,
        pixel_rect.width * 4,
        bytes((48, 48, 48, 255)) * (pixel_rect.width * pixel_rect.height),
        1,
    )
    material = replace(
        original,
        data=bytes((220, 220, 220, 255)) * (pixel_rect.width * pixel_rect.height),
    )
    black = replace(
        original,
        data=bytes((0, 0, 0, 255)) * (pixel_rect.width * pixel_rect.height),
    )
    capture = _OneShotRegionCaptureProvider(original)
    recognizer = _OcrRecognizer(
        OcrLine("Mara waits.", 0.94, OcrBounds(20, 16, 240, 72))
    )
    ready = Event()
    invalidated = Event()

    def receive(event) -> None:
        if event.decision is AutoDialogueDecision.READY:
            ready.set()
        elif event.decision is AutoDialogueDecision.VISUAL_INVALIDATED:
            invalidated.set()

    monitor = AutoTranslationMonitor(
        CaptureGameRegion(capture),
        lambda: recognizer,
        _UnusedTextProvider(),
        receive,
        text_replacement_cleaner=_RecordingCleaner(),
        clock_ns=_AdvancingClock(),
    )
    monitor.configure(profile, _window())
    monitor.start()
    try:
        assert ready.wait(1.5)
        for transient in (material, black):
            capture.queue_once(transient)
            assert capture.one_shot_used.wait(1.5)
            sleep(0.25)
            assert not invalidated.is_set()
    finally:
        assert monitor.close()


def test_black_capture_invalidates_snapshot_without_clearing_dialogue_state() -> None:
    profile = _ocr_profile()
    pixel_rect = PixelRect(64, 288, 512, 144)
    original = CapturedFrame(
        pixel_rect.width,
        pixel_rect.height,
        pixel_rect.width * 4,
        bytes((48, 48, 48, 255)) * (pixel_rect.width * pixel_rect.height),
        1,
    )
    black = replace(
        original,
        data=bytes((0, 0, 0, 255)) * (pixel_rect.width * pixel_rect.height),
    )
    capture = _RegionCaptureProvider(original)
    recognizer = _OcrRecognizer(
        OcrLine("Mara waits.", 0.94, OcrBounds(20, 16, 240, 72))
    )
    ready = Event()
    invalidated = Event()
    events = []

    def receive(event) -> None:
        events.append(event)
        if event.decision is AutoDialogueDecision.READY:
            ready.set()
        elif event.decision is AutoDialogueDecision.VISUAL_INVALIDATED:
            invalidated.set()

    monitor = AutoTranslationMonitor(
        CaptureGameRegion(capture),
        lambda: recognizer,
        _UnusedTextProvider(),
        receive,
        text_replacement_cleaner=_RecordingCleaner(),
        clock_ns=_AdvancingClock(),
    )
    monitor.configure(profile, _window())
    monitor.start()
    try:
        assert ready.wait(1.5)
        ready_ocr_calls = recognizer.calls
        capture.frame = black
        assert invalidated.wait(1.5)
        capture.frame = original
        deadline = monotonic() + 1.5
        while recognizer.calls <= ready_ocr_calls and monotonic() < deadline:
            sleep(0.01)
        assert recognizer.calls > ready_ocr_calls
    finally:
        assert monitor.close()

    assert [event.decision for event in events].count(AutoDialogueDecision.READY) == 1
    assert AutoDialogueDecision.CLEARED not in {
        event.decision for event in events
    }


def test_configure_revision_changes_across_none_and_same_target_recovery() -> None:
    monitor = AutoTranslationMonitor(
        CaptureGameRegion(_UnusedCaptureProvider()),
        lambda: (_ for _ in ()).throw(AssertionError("unused OCR")),
        _DirectTextProvider(),
        lambda _event: None,
    )

    assert monitor.configure(_profile(), _window()) == 1
    assert monitor.configure(_profile(), _window()) == 1
    assert monitor.configure(None, None) == 2
    assert monitor.configure(_profile(), _window()) == 3
    assert monitor.close()


def test_configure_keeps_title_only_epoch_and_rotates_on_hwnd_or_pid() -> None:
    source = _DirectTextProvider()
    monitor = AutoTranslationMonitor(
        CaptureGameRegion(_UnusedCaptureProvider()),
        lambda: (_ for _ in ()).throw(AssertionError("unused OCR")),
        source,
        lambda _event: None,
    )
    profile = _profile()
    original = _window()
    changed_title = replace(original, title="YouTube - Different video")

    assert monitor.configure(profile, original) == 1
    assert not profile.matcher.matches(changed_title)
    assert profile.matcher.matches_stable_identity(changed_title)
    assert monitor.configure(profile, changed_title) == 1
    assert source.cancel_calls == 0

    changed_hwnd = replace(changed_title, window_id=303)
    assert monitor.configure(profile, changed_hwnd) == 2
    assert source.cancel_calls == 1

    changed_pid = replace(changed_hwnd, process_id=404)
    assert monitor.configure(profile, changed_pid) == 3
    assert source.cancel_calls == 2

    changed_class = replace(changed_pid, window_class="OtherWindow")
    assert monitor.configure(profile, changed_class) == 4
    assert source.cancel_calls == 3
    assert monitor.close()


def test_two_low_confidence_samples_clear_without_visual_invalidation() -> None:
    profile = _ocr_profile()
    pixel_rect = PixelRect(64, 288, 512, 144)
    frame = CapturedFrame(
        pixel_rect.width,
        pixel_rect.height,
        pixel_rect.width * 4,
        bytes((48, 48, 48, 255)) * (pixel_rect.width * pixel_rect.height),
        1,
    )
    capture = _RegionCaptureProvider(frame)
    recognizer = _MutableStatusRecognizer(
        OcrLine("Mara waits.", 0.94, OcrBounds(20, 16, 240, 72))
    )
    ready = Event()
    cleared = Event()
    invalidated = Event()
    events = []

    def receive(event) -> None:
        events.append(event)
        if event.decision is AutoDialogueDecision.READY:
            ready.set()
        elif event.decision is AutoDialogueDecision.CLEARED:
            cleared.set()
        elif event.decision is AutoDialogueDecision.VISUAL_INVALIDATED:
            invalidated.set()

    monitor = AutoTranslationMonitor(
        CaptureGameRegion(capture),
        lambda: recognizer,
        _UnusedTextProvider(),
        receive,
        text_replacement_cleaner=_RecordingCleaner(),
        clock_ns=_AdvancingClock(),
    )
    monitor.configure(profile, _window())
    monitor.start()
    try:
        assert ready.wait(1.5)
        recognizer.status = OcrStatus.LOW_CONFIDENCE
        assert cleared.wait(1.5)
    finally:
        assert monitor.close()

    assert not invalidated.is_set()
    assert AutoDialogueDecision.CLEARED in {event.decision for event in events}


def test_direct_source_recovery_invalidates_ocr_fallback_visual() -> None:
    profile = replace(
        _profile(),
        auto_translation=AutoTranslationSettings(
            enabled=True,
            poll_interval_ms=100,
            stability_ms=600,
            max_ocr_interval_ms=250,
        ),
    )
    pixel_rect = PixelRect(64, 288, 512, 144)
    frame = CapturedFrame(
        pixel_rect.width,
        pixel_rect.height,
        pixel_rect.width * 4,
        bytes((48, 48, 48, 255)) * (pixel_rect.width * pixel_rect.height),
        1,
    )
    capture = _RegionCaptureProvider(frame)
    recognizer = _OcrRecognizer(
        OcrLine("Mara waits.", 0.94, OcrBounds(20, 16, 240, 72))
    )
    direct = _RecoveringDirectTextProvider()
    ready = Event()
    invalidated = Event()
    events = []

    def receive(event) -> None:
        events.append(event)
        if event.decision is AutoDialogueDecision.READY:
            ready.set()
        elif event.decision is AutoDialogueDecision.VISUAL_INVALIDATED:
            invalidated.set()

    monitor = AutoTranslationMonitor(
        CaptureGameRegion(capture),
        lambda: recognizer,
        direct,
        receive,
        text_replacement_cleaner=_RecordingCleaner(),
        clock_ns=_AdvancingClock(),
    )
    monitor.configure(profile, _window())
    monitor.start()
    try:
        assert ready.wait(1.5)
        direct.available.set()
        assert invalidated.wait(1.5)
    finally:
        assert monitor.close()

    assert events[-1].decision is AutoDialogueDecision.VISUAL_INVALIDATED
