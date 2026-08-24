from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from copy import copy
from dataclasses import dataclass, replace
from threading import Condition, Thread
from time import monotonic_ns

from game_translator.application.auto_translation import (
    AutoDialogueDecision,
    AutoDialogueEvent,
    AutoDialogueTarget,
    DetectedRegionText,
    DialogueStabilityDetector,
    DialogueStabilityObservation,
)
from game_translator.application.english_ocr import (
    EnglishOcrAcceptance,
    EnglishOcrDecision,
    assess_automatic_english_ocr,
    effective_automatic_ocr_confidence,
)
from game_translator.application.ports.text_replacement import TextReplacementCleaner
from game_translator.application.ports.text_source import TextSourceProvider
from game_translator.application.use_cases.capture_game_region import CaptureGameRegion
from game_translator.application.use_cases.recognize_text import RecognizeText
from game_translator.domain.models import CapturedFrame, GameWindow, PixelRect, RegionType
from game_translator.domain.ocr import OcrLine, OcrStatus
from game_translator.domain.profile import GameProfile
from game_translator.domain.text_source import TextSourceKind

_VISUAL_GRID_COLUMNS = 24
_VISUAL_GRID_ROWS = 12
_VISUAL_CHANGE_THRESHOLD = 0.08


@dataclass(frozen=True, slots=True)
class _OcrVisualCandidate:
    frame: CapturedFrame
    pixel_rect: PixelRect
    lines: tuple[OcrLine, ...]
    coordinate_scale: float
    signature: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class _OcrTextCandidate:
    detected: DetectedRegionText
    visual: _OcrVisualCandidate
    acceptance: EnglishOcrAcceptance


@dataclass(frozen=True, slots=True)
class _OcrSample:
    signature: tuple[int, ...]
    visual_changed_ns: int
    stable_visual: bool
    last_ocr_ns: int
    ocr_observed: bool = False
    blank_evidence: bool = False
    candidate: _OcrTextCandidate | None = None
    invalidation_evidence: bool = False


class AutoTranslationMonitor:
    """Background monitor for one active Profile Default Region."""

    def __init__(
        self,
        capture: CaptureGameRegion,
        recognize: Callable[[], RecognizeText],
        text_source_provider: TextSourceProvider,
        on_event: Callable[[AutoDialogueEvent], None],
        *,
        text_replacement_cleaner: TextReplacementCleaner | None = None,
        clock_ns: Callable[[], int] = monotonic_ns,
    ) -> None:
        if not isinstance(capture, CaptureGameRegion):
            raise TypeError("capture must be CaptureGameRegion.")
        if not callable(recognize) or not callable(on_event) or not callable(clock_ns):
            raise TypeError("recognize, on_event and clock_ns must be callable.")
        if not callable(getattr(text_source_provider, "read", None)):
            raise TypeError("text_source_provider must provide read().")
        if text_replacement_cleaner is not None and not callable(
            getattr(text_replacement_cleaner, "clean", None)
        ):
            raise TypeError("text_replacement_cleaner must provide clean() or be None.")
        self._capture = capture
        self._recognize = recognize
        self._text_source_provider = text_source_provider
        self._on_event = on_event
        self._clock_ns = clock_ns
        self._text_replacement_cleaner = text_replacement_cleaner
        self._condition = Condition()
        self._closed = False
        self._suspended = False
        self._target: AutoDialogueTarget | None = None
        self._target_revision = 0
        self._observation_token = 0
        self._thread: Thread | None = None

    def start(self) -> None:
        with self._condition:
            if self._closed:
                raise RuntimeError("automatic translation monitor is closed.")
            if self._thread is not None:
                return
            self._thread = Thread(
                target=self._run,
                name="automatic-dialogue-monitor",
                daemon=True,
            )
            self._thread.start()

    def configure(
        self,
        profile: GameProfile | None,
        window: GameWindow | None,
    ) -> int:
        target = None
        if (
            profile is not None
            and profile.auto_translation.enabled
            and window is not None
            and not window.minimized
            and profile.matcher.matches_stable_identity(window)
        ):
            target = AutoDialogueTarget(profile, window, profile.default_region)
        should_cancel = False
        with self._condition:
            old_key = _target_key(self._target)
            new_key = _target_key(target)
            self._target = target
            if old_key != new_key:
                self._target_revision += 1
                self._observation_token += 1
                should_cancel = old_key is not None
            revision = self._target_revision
            self._condition.notify_all()
        if should_cancel:
            self._cancel_active_read()
        return max(1, revision)

    def set_suspended(self, suspended: bool) -> None:
        if not isinstance(suspended, bool):
            raise TypeError("suspended must be a boolean.")
        with self._condition:
            if self._suspended != suspended:
                self._observation_token += 1
            self._suspended = suspended
            self._condition.notify_all()
        if suspended:
            self._cancel_active_read()

    def close(self, timeout_seconds: float = 1.0) -> bool:
        with self._condition:
            if self._closed:
                thread = self._thread
            else:
                self._closed = True
                self._target = None
                self._target_revision += 1
                self._observation_token += 1
                self._condition.notify_all()
                thread = self._thread
        self._cancel_active_read()
        if thread is None:
            return True
        thread.join(timeout_seconds)
        return not thread.is_alive()

    def _run(self) -> None:
        active_revision = -1
        detector: DialogueStabilityDetector | None = None
        last_visual: tuple[int, ...] | None = None
        visual_changed_ns = 0
        target_started_ns = 0
        last_ocr_ns = 0
        visual_snapshot_active = False
        visual_snapshot_signature: tuple[int, ...] | None = None
        visual_invalidation_streak = 0
        blank_evidence_streak = 0
        weak_candidate_key = ""
        weak_candidate_streak = 0

        def consume_ocr_sample(
            sample: _OcrSample,
            target: AutoDialogueTarget,
            revision: int,
            observation_token: int,
            active_detector: DialogueStabilityDetector,
        ) -> tuple[
            DialogueStabilityObservation,
            DetectedRegionText | None,
            _OcrVisualCandidate | None,
            DialogueStabilityDetector,
        ] | None:
            nonlocal last_visual
            nonlocal visual_changed_ns
            nonlocal last_ocr_ns
            nonlocal visual_snapshot_active
            nonlocal visual_snapshot_signature
            nonlocal visual_invalidation_streak
            nonlocal blank_evidence_streak
            nonlocal weak_candidate_key
            nonlocal weak_candidate_streak

            if not self._observation_is_current(
                target,
                revision,
                observation_token,
            ):
                return None
            last_visual = sample.signature
            visual_changed_ns = sample.visual_changed_ns
            last_ocr_ns = sample.last_ocr_ns
            if visual_snapshot_active and sample.invalidation_evidence:
                visual_invalidation_streak += 1
                if visual_invalidation_streak >= 2:
                    self._emit_visual_invalidation(
                        target,
                        revision,
                        active_detector.current_generation,
                        observation_token,
                    )
                    visual_snapshot_active = False
                    visual_snapshot_signature = None
                    visual_invalidation_streak = 0
            else:
                visual_invalidation_streak = 0

            if not sample.ocr_observed:
                return None
            if sample.blank_evidence:
                blank_evidence_streak += 1
                weak_candidate_key = ""
                weak_candidate_streak = 0
                if blank_evidence_streak < 2:
                    return None
                candidate_detector = copy(active_detector)
                observation = candidate_detector.observe(
                    "",
                    now_ns=last_ocr_ns,
                    stable_hint=sample.stable_visual,
                )
                return observation, None, None, candidate_detector

            blank_evidence_streak = 0
            candidate = sample.candidate
            if candidate is None:
                weak_candidate_key = ""
                weak_candidate_streak = 0
                return None
            if candidate.acceptance.decision is EnglishOcrDecision.WEAK:
                candidate_key = candidate.acceptance.normalized_key
                if candidate_key == weak_candidate_key:
                    weak_candidate_streak += 1
                else:
                    weak_candidate_key = candidate_key
                    weak_candidate_streak = 1
                if weak_candidate_streak < 2:
                    return None
            else:
                weak_candidate_key = ""
                weak_candidate_streak = 0
            candidate_detector = copy(active_detector)
            observation = candidate_detector.observe(
                candidate.detected.text,
                now_ns=last_ocr_ns,
                stable_hint=sample.stable_visual,
            )
            return (
                observation,
                candidate.detected,
                candidate.visual,
                candidate_detector,
            )

        while True:
            with self._condition:
                while not self._closed and (self._target is None or self._suspended):
                    self._condition.wait()
                if self._closed:
                    return
                target = self._target
                revision = self._target_revision
                observation_token = self._observation_token
            if target is None:
                continue
            if revision != active_revision:
                active_revision = revision
                detector = DialogueStabilityDetector(target.profile.auto_translation)
                last_visual = None
                target_started_ns = visual_changed_ns = self._clock_ns()
                last_ocr_ns = 0
                visual_snapshot_active = False
                visual_snapshot_signature = None
                visual_invalidation_streak = 0
                blank_evidence_streak = 0
                weak_candidate_key = ""
                weak_candidate_streak = 0
            visual_candidate = None
            try:
                if detector is None:  # pragma: no cover - revision initializes it
                    continue
                if target.region.text_source.kind is TextSourceKind.MELONDS_GDB:
                    observed = None
                    try:
                        observed = self._read_direct(target)
                    except Exception:
                        if not target.region.text_source.fallback_to_ocr:
                            raise
                    if not self._observation_is_current(
                        target,
                        revision,
                        observation_token,
                    ):
                        self._wait(target.profile.auto_translation.poll_interval_ms)
                        continue
                    if observed is not None and observed[0].strip():
                        if visual_snapshot_active:
                            self._emit_visual_invalidation(
                                target,
                                revision,
                                detector.current_generation,
                                observation_token,
                            )
                            visual_snapshot_active = False
                            visual_snapshot_signature = None
                            visual_invalidation_streak = 0
                        blank_evidence_streak = 0
                        weak_candidate_key = ""
                        weak_candidate_streak = 0
                        text, detected = observed
                        candidate_detector = copy(detector)
                        observation = candidate_detector.observe(
                            text,
                            now_ns=self._clock_ns(),
                        )
                    elif target.region.text_source.fallback_to_ocr:
                        sample = self._sample_ocr(
                            target,
                            last_visual=last_visual,
                            visual_changed_ns=visual_changed_ns,
                            target_started_ns=target_started_ns,
                            last_ocr_ns=last_ocr_ns,
                            visual_snapshot_signature=visual_snapshot_signature,
                        )
                        consumed = consume_ocr_sample(
                            sample,
                            target,
                            revision,
                            observation_token,
                            detector,
                        )
                        if consumed is None:
                            self._wait(target.profile.auto_translation.poll_interval_ms)
                            continue
                        (
                            observation,
                            detected,
                            visual_candidate,
                            candidate_detector,
                        ) = consumed
                    else:
                        blank_evidence_streak = 0
                        weak_candidate_key = ""
                        weak_candidate_streak = 0
                        text, detected = "", None
                        candidate_detector = copy(detector)
                        observation = candidate_detector.observe(
                            text,
                            now_ns=self._clock_ns(),
                        )
                else:
                    sample = self._sample_ocr(
                        target,
                        last_visual=last_visual,
                        visual_changed_ns=visual_changed_ns,
                        target_started_ns=target_started_ns,
                        last_ocr_ns=last_ocr_ns,
                        visual_snapshot_signature=visual_snapshot_signature,
                    )
                    consumed = consume_ocr_sample(
                        sample,
                        target,
                        revision,
                        observation_token,
                        detector,
                    )
                    if consumed is None:
                        self._wait(target.profile.auto_translation.poll_interval_ms)
                        continue
                    (
                        observation,
                        detected,
                        visual_candidate,
                        candidate_detector,
                    ) = consumed
                current = self._observation_is_current(
                    target,
                    revision,
                    observation_token,
                )
                if (
                    current
                    and observation.decision is AutoDialogueDecision.READY
                    and detected is not None
                    and visual_candidate is not None
                    and target.region.region_type is RegionType.DIALOGUE
                ):
                    detected = self._attach_visual_snapshot(
                        detected,
                        visual_candidate,
                    )
                current = self._observation_is_current(
                    target,
                    revision,
                    observation_token,
                )
                if not current:
                    self._wait(target.profile.auto_translation.poll_interval_ms)
                    continue
                detector = candidate_detector
                if current and observation.decision is AutoDialogueDecision.READY:
                    visual_snapshot_active = (
                        detected is not None and detected.visual_snapshot is not None
                    )
                    visual_snapshot_signature = (
                        visual_candidate.signature
                        if visual_snapshot_active and visual_candidate is not None
                        else None
                    )
                    visual_invalidation_streak = 0
                elif current and observation.decision in {
                    AutoDialogueDecision.CHANGING,
                    AutoDialogueDecision.CLEARED,
                }:
                    visual_snapshot_active = False
                    visual_snapshot_signature = None
                    visual_invalidation_streak = 0
                if current and observation.decision is not AutoDialogueDecision.NONE:
                    self._on_event(
                        AutoDialogueEvent(
                            observation.decision,
                            target,
                            observation.generation,
                            detected=(
                                detected
                                if observation.decision is AutoDialogueDecision.READY
                                else None
                            ),
                            epoch=revision,
                        )
                    )
            except Exception:
                # Monitoring is optional. Transport/OCR errors are retried without
                # leaking raw dialogue, packet, or provider exception messages.
                current = self._observation_is_current(
                    target,
                    revision,
                    observation_token,
                )
                if current and visual_snapshot_active and detector is not None:
                    self._emit_visual_invalidation(
                        target,
                        revision,
                        detector.current_generation,
                        observation_token,
                    )
                    visual_snapshot_active = False
                    visual_snapshot_signature = None
                    visual_invalidation_streak = 0
            self._wait(target.profile.auto_translation.poll_interval_ms)

    def _read_direct(
        self,
        target: AutoDialogueTarget,
    ) -> tuple[str, DetectedRegionText | None] | None:
        source = target.region.text_source
        endpoint = target.profile.melon_ds_endpoint
        binding = source.melon_ds
        if endpoint is None or binding is None:
            return None
        result = self._text_source_provider.read(
            endpoint,
            binding,
            is_cancelled=lambda: self._cancelled_target(target),
        )
        return result.text, (
            None
            if not result.text.strip()
            else DetectedRegionText(
                text=result.text,
                resolved_text_source=TextSourceKind.MELONDS_GDB,
                text_source_ms=result.read_ms,
            )
        )

    def _sample_ocr(
        self,
        target: AutoDialogueTarget,
        *,
        last_visual: tuple[int, ...] | None,
        visual_changed_ns: int,
        target_started_ns: int,
        last_ocr_ns: int,
        visual_snapshot_signature: tuple[int, ...] | None,
    ) -> _OcrSample:
        captured = self._capture.execute(target.window, target.region.rect)
        now_ns = self._clock_ns()
        signature = _visual_fingerprint(captured.frame)
        changed = (
            last_visual is not None
            and _visual_distance(last_visual, signature) > _VISUAL_CHANGE_THRESHOLD
        )
        if last_visual is None or changed:
            visual_changed_ns = now_ns
        stable_visual = (
            now_ns - visual_changed_ns
            >= target.profile.auto_translation.stability_ms * 1_000_000
        )
        fallback_due = (
            now_ns - (last_ocr_ns or target_started_ns)
            >= target.profile.auto_translation.max_ocr_interval_ms * 1_000_000
        )
        invalidation_evidence = captured.black_frame or (
            visual_snapshot_signature is not None
            and _visual_distance(visual_snapshot_signature, signature)
            > _VISUAL_CHANGE_THRESHOLD
        )
        if captured.black_frame:
            return _OcrSample(
                signature=signature,
                visual_changed_ns=visual_changed_ns,
                stable_visual=False,
                last_ocr_ns=last_ocr_ns,
                invalidation_evidence=invalidation_evidence,
            )
        if not (stable_visual or fallback_due):
            return _OcrSample(
                signature=signature,
                visual_changed_ns=visual_changed_ns,
                stable_visual=stable_visual,
                last_ocr_ns=last_ocr_ns,
                invalidation_evidence=invalidation_evidence,
            )
        ocr_options = target.region.ocr_options
        effective_confidence = effective_automatic_ocr_confidence(
            ocr_options.confidence_threshold
        )
        if effective_confidence != ocr_options.confidence_threshold:
            ocr_options = replace(
                ocr_options,
                confidence_threshold=effective_confidence,
            )
        recognized = self._recognize().execute(
            captured.frame,
            ocr_options,
        )
        last_ocr_ns = self._clock_ns()
        if recognized.status is OcrStatus.LOW_CONFIDENCE:
            return _OcrSample(
                signature=signature,
                visual_changed_ns=visual_changed_ns,
                stable_visual=stable_visual,
                last_ocr_ns=last_ocr_ns,
                ocr_observed=True,
                blank_evidence=True,
                invalidation_evidence=invalidation_evidence,
            )
        text = recognized.text if recognized.status is OcrStatus.OK else ""
        if not text:
            return _OcrSample(
                signature=signature,
                visual_changed_ns=visual_changed_ns,
                stable_visual=stable_visual,
                last_ocr_ns=last_ocr_ns,
                ocr_observed=True,
                blank_evidence=True,
                invalidation_evidence=invalidation_evidence,
            )
        acceptance = assess_automatic_english_ocr(
            text,
            recognized.lines,
            profile_confidence_threshold=(
                target.region.ocr_options.confidence_threshold
            ),
        )
        if acceptance.decision is EnglishOcrDecision.REJECTED:
            return _OcrSample(
                signature=signature,
                visual_changed_ns=visual_changed_ns,
                stable_visual=stable_visual,
                last_ocr_ns=last_ocr_ns,
                ocr_observed=True,
                blank_evidence=True,
                invalidation_evidence=invalidation_evidence,
            )
        detected = DetectedRegionText(
            text=text,
            resolved_text_source=TextSourceKind.SCREEN_OCR,
            mean_confidence=recognized.mean_confidence,
            capture_ms=captured.capture_ms,
            crop_ms=captured.crop_ms,
            preprocess_ms=recognized.preprocess_ms,
            ocr_ms=recognized.ocr_ms,
            model_load_ms=recognized.model_load_ms,
        )
        visual = _OcrVisualCandidate(
            frame=captured.frame,
            pixel_rect=captured.pixel_rect,
            lines=recognized.lines,
            coordinate_scale=target.region.ocr_options.preprocess.scale,
            signature=signature,
        )
        return _OcrSample(
            signature=signature,
            visual_changed_ns=visual_changed_ns,
            stable_visual=stable_visual,
            last_ocr_ns=last_ocr_ns,
            ocr_observed=True,
            candidate=_OcrTextCandidate(
                detected=detected,
                visual=visual,
                acceptance=acceptance,
            ),
            invalidation_evidence=invalidation_evidence,
        )

    def _observation_is_current(
        self,
        target: AutoDialogueTarget,
        revision: int,
        observation_token: int,
    ) -> bool:
        with self._condition:
            return (
                not self._closed
                and not self._suspended
                and revision == self._target_revision
                and observation_token == self._observation_token
                and _target_key(self._target) == _target_key(target)
            )

    def _emit_visual_invalidation(
        self,
        target: AutoDialogueTarget,
        revision: int,
        generation: int,
        observation_token: int,
    ) -> None:
        if self._observation_is_current(target, revision, observation_token):
            self._on_event(
                AutoDialogueEvent(
                    AutoDialogueDecision.VISUAL_INVALIDATED,
                    target,
                    generation,
                    epoch=revision,
                )
            )

    def _attach_visual_snapshot(
        self,
        detected: DetectedRegionText,
        candidate: _OcrVisualCandidate,
    ) -> DetectedRegionText:
        cleaner = self._text_replacement_cleaner
        if cleaner is None:
            return detected
        try:
            visual = cleaner.clean(
                candidate.frame,
                candidate.pixel_rect,
                candidate.lines,
                coordinate_scale=candidate.coordinate_scale,
            )
        except Exception:
            return detected
        return replace(detected, visual_snapshot=visual)

    def _cancelled_target(self, target: AutoDialogueTarget) -> bool:
        with self._condition:
            return (
                self._closed
                or self._suspended
                or _target_key(self._target) != _target_key(target)
            )

    def _wait(self, interval_ms: int) -> None:
        with self._condition:
            if not self._closed:
                self._condition.wait(interval_ms / 1_000)

    def _cancel_active_read(self) -> None:
        cancel_active = getattr(self._text_source_provider, "cancel_active", None)
        if callable(cancel_active):
            with suppress(Exception):
                cancel_active()


def _target_key(target: AutoDialogueTarget | None) -> tuple[object, ...] | None:
    if target is None:
        return None
    profile = target.profile
    window = target.window
    return (
        profile.id,
        profile.updated_at,
        target.region.id,
        window.window_id,
        window.process_id,
        window.client_x,
        window.client_y,
        window.client_width,
        window.client_height,
        window.dpi,
    )


def _visual_fingerprint(frame: CapturedFrame) -> tuple[int, ...]:
    values: list[int] = []
    for row in range(_VISUAL_GRID_ROWS):
        y = min(frame.height - 1, ((row * 2 + 1) * frame.height) // (_VISUAL_GRID_ROWS * 2))
        for column in range(_VISUAL_GRID_COLUMNS):
            x = min(
                frame.width - 1,
                ((column * 2 + 1) * frame.width) // (_VISUAL_GRID_COLUMNS * 2),
            )
            offset = (y * frame.stride) + (x * 4)
            blue, green, red = frame.data[offset : offset + 3]
            luminance = (29 * blue + 150 * green + 77 * red) >> 8
            values.append(luminance // 16)
    return tuple(values)


def _visual_distance(left: tuple[int, ...], right: tuple[int, ...]) -> float:
    if len(left) != len(right) or not left:
        return 1.0
    return sum(abs(a - b) >= 2 for a, b in zip(left, right, strict=True)) / len(left)


__all__ = ["AutoTranslationMonitor"]
