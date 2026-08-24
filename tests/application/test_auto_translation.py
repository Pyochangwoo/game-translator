from dataclasses import replace
from datetime import UTC, datetime

import pytest

from game_translator.application.auto_translation import (
    AutoDialogueDecision,
    AutoDialogueTarget,
    DetectedRegionText,
    DialogueStabilityDetector,
)
from game_translator.domain.auto_translation import AutoTranslationSettings
from game_translator.domain.models import GameWindow, NormalizedRect, RegionType
from game_translator.domain.ocr import OcrRecognitionOptions
from game_translator.domain.profile import GameProfile, OcrRegion
from game_translator.domain.text_source import TextSourceKind
from game_translator.domain.window_matcher import WindowMatcher


def _target_window() -> GameWindow:
    return GameWindow(
        window_id=101,
        process_id=202,
        process_name="chrome.exe",
        window_class="Chrome_WidgetWin_1",
        title="YouTube - Original video",
        client_x=10,
        client_y=20,
        client_width=1280,
        client_height=720,
        minimized=False,
    )


def _target_profile() -> GameProfile:
    now = datetime(2026, 8, 24, tzinfo=UTC)
    region = OcrRegion(
        id="22222222-2222-4222-8222-222222222222",
        name="Dialogue",
        region_type=RegionType.DIALOGUE,
        rect=NormalizedRect(0.1, 0.6, 0.8, 0.3),
        enabled=True,
        is_additional_target=False,
        ocr_options=OcrRecognitionOptions(),
        context_enabled=True,
    )
    return GameProfile(
        id="11111111-1111-4111-8111-111111111111",
        game_id="33333333-3333-4333-8333-333333333333",
        game_name="Browser",
        name="YouTube",
        matcher=WindowMatcher.from_window(_target_window()),
        default_region_id=region.id,
        regions=(region,),
        created_at=now,
        updated_at=now,
    )


def test_auto_dialogue_target_accepts_changed_title_with_stable_identity() -> None:
    profile = _target_profile()
    changed = replace(_target_window(), title="YouTube - Different video")

    target = AutoDialogueTarget(profile, changed, profile.default_region)

    assert target.window == changed


@pytest.mark.parametrize(
    ("field", "value"),
    (("process_name", "other.exe"), ("window_class", "OtherWindow")),
)
def test_auto_dialogue_target_rejects_changed_stable_identity(
    field: str,
    value: str,
) -> None:
    profile = _target_profile()
    changed = replace(_target_window(), **{field: value})

    with pytest.raises(ValueError, match="live non-minimized"):
        AutoDialogueTarget(profile, changed, profile.default_region)


def test_auto_dialogue_target_still_rejects_minimized_window() -> None:
    profile = _target_profile()
    minimized = replace(
        _target_window(),
        title="YouTube - Different video",
        minimized=True,
    )

    with pytest.raises(ValueError, match="live non-minimized"):
        AutoDialogueTarget(profile, minimized, profile.default_region)


def test_detector_waits_for_stability_and_emits_each_sentence_once() -> None:
    detector = DialogueStabilityDetector(
        AutoTranslationSettings(stability_ms=250)
    )

    first = detector.observe("  The   gate is open. ", now_ns=0)
    assert first.decision is AutoDialogueDecision.CHANGING
    assert detector.observe(
        "The gate is open.", now_ns=249_000_000
    ).decision is AutoDialogueDecision.NONE

    ready = detector.observe("The gate is open.", now_ns=250_000_000)
    assert ready.decision is AutoDialogueDecision.READY
    assert ready.text == "The gate is open."
    assert detector.observe(
        "THE GATE IS OPEN.", now_ns=800_000_000
    ).decision is AutoDialogueDecision.NONE

    changed = detector.observe("Run!", now_ns=810_000_000)
    assert changed.decision is AutoDialogueDecision.CHANGING
    assert changed.generation > ready.generation
    next_ready = detector.observe("Run!", now_ns=1_060_000_000)
    assert next_ready.decision is AutoDialogueDecision.READY
    assert next_ready.text == "Run!"


def test_detector_accepts_text_after_visual_stability_and_tracks_clear() -> None:
    detector = DialogueStabilityDetector(AutoTranslationSettings())

    ready = detector.observe("Choose wisely.", now_ns=10, stable_hint=True)
    assert ready.decision is AutoDialogueDecision.READY

    cleared = detector.observe("", now_ns=20, stable_hint=True)
    assert cleared.decision is AutoDialogueDecision.CLEARED


def test_detected_text_validates_safe_timing_and_confidence_metadata() -> None:
    detected = DetectedRegionText(
        text="The gate is open.",
        resolved_text_source=TextSourceKind.SCREEN_OCR,
        mean_confidence=0.9,
        capture_ms=4,
        ocr_ms=12,
    )

    assert detected.mean_confidence == 0.9
    assert detected.capture_ms == 4.0
    assert detected.ocr_ms == 12.0
