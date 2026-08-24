from __future__ import annotations

import math
import unicodedata
from dataclasses import dataclass, field
from enum import StrEnum

from game_translator.application.source_visual import SourceVisualSnapshot
from game_translator.domain.auto_translation import AutoTranslationSettings
from game_translator.domain.models import GameWindow
from game_translator.domain.profile import GameProfile, OcrRegion
from game_translator.domain.text_source import TextSourceKind


class AutoDialogueDecision(StrEnum):
    NONE = "NONE"
    CHANGING = "CHANGING"
    READY = "READY"
    CLEARED = "CLEARED"
    VISUAL_INVALIDATED = "VISUAL_INVALIDATED"


@dataclass(frozen=True, slots=True)
class DetectedRegionText:
    text: str
    resolved_text_source: TextSourceKind
    mean_confidence: float | None = None
    text_source_ms: float = 0.0
    capture_ms: float = 0.0
    crop_ms: float = 0.0
    preprocess_ms: float = 0.0
    ocr_ms: float = 0.0
    model_load_ms: float = 0.0
    visual_snapshot: SourceVisualSnapshot | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.text, str) or not self.text.strip():
            raise ValueError("text must be non-empty.")
        if not isinstance(self.resolved_text_source, TextSourceKind):
            raise TypeError("resolved_text_source must be TextSourceKind.")
        if self.mean_confidence is not None:
            if isinstance(self.mean_confidence, bool) or not isinstance(
                self.mean_confidence,
                (int, float),
            ):
                raise TypeError("mean_confidence must be a number or None.")
            confidence = float(self.mean_confidence)
            if not math.isfinite(confidence) or not 0 <= confidence <= 1:
                raise ValueError("mean_confidence must be between zero and one.")
            object.__setattr__(self, "mean_confidence", confidence)
        for name in (
            "text_source_ms",
            "capture_ms",
            "crop_ms",
            "preprocess_ms",
            "ocr_ms",
            "model_load_ms",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise TypeError(f"{name} must be a number.")
            value = float(value)
            if not math.isfinite(value) or value < 0:
                raise ValueError(f"{name} must be finite and non-negative.")
            object.__setattr__(self, name, value)
        if self.visual_snapshot is not None and not isinstance(
            self.visual_snapshot,
            SourceVisualSnapshot,
        ):
            raise TypeError("visual_snapshot must be SourceVisualSnapshot or None.")


@dataclass(frozen=True, slots=True)
class AutoDialogueTarget:
    profile: GameProfile
    window: GameWindow
    region: OcrRegion

    def __post_init__(self) -> None:
        if not isinstance(self.profile, GameProfile):
            raise TypeError("profile must be GameProfile.")
        if not isinstance(self.window, GameWindow):
            raise TypeError("window must be GameWindow.")
        if not isinstance(self.region, OcrRegion):
            raise TypeError("region must be OcrRegion.")
        if self.profile.region(self.region.id) != self.region:
            raise ValueError("region must belong to profile.")
        if not self.region.enabled:
            raise ValueError("automatic translation requires an enabled Region.")
        if (
            not self.profile.matcher.matches_stable_identity(self.window)
            or self.window.minimized
        ):
            raise ValueError("target window must be the live non-minimized Profile window.")


@dataclass(frozen=True, slots=True)
class AutoDialogueEvent:
    decision: AutoDialogueDecision
    target: AutoDialogueTarget
    generation: int
    detected: DetectedRegionText | None = None
    epoch: int = 1

    def __post_init__(self) -> None:
        if not isinstance(self.decision, AutoDialogueDecision):
            raise TypeError("decision must be AutoDialogueDecision.")
        if not isinstance(self.target, AutoDialogueTarget):
            raise TypeError("target must be AutoDialogueTarget.")
        if isinstance(self.generation, bool) or not isinstance(self.generation, int):
            raise TypeError("generation must be an integer.")
        if self.generation < 1:
            raise ValueError("generation must be positive.")
        if isinstance(self.epoch, bool) or not isinstance(self.epoch, int):
            raise TypeError("epoch must be an integer.")
        if self.epoch < 1:
            raise ValueError("epoch must be positive.")
        if self.decision is AutoDialogueDecision.READY:
            if not isinstance(self.detected, DetectedRegionText):
                raise ValueError("READY requires detected text.")
        elif self.detected is not None:
            raise ValueError("only READY may expose detected text.")


@dataclass(frozen=True, slots=True)
class DialogueStabilityObservation:
    decision: AutoDialogueDecision
    generation: int
    text: str | None = None


class DialogueStabilityDetector:
    """Turn text observations into one READY event per visible dialogue."""

    def __init__(self, settings: AutoTranslationSettings) -> None:
        if not isinstance(settings, AutoTranslationSettings):
            raise TypeError("settings must be AutoTranslationSettings.")
        self._settings = settings
        self._candidate_key = ""
        self._candidate_text = ""
        self._candidate_since_ns = 0
        self._committed_key = ""
        self._generation = 0

    @property
    def current_generation(self) -> int:
        """Positive lineage for fail-closed visual invalidation events."""

        return max(1, self._generation)

    def observe(
        self,
        text: str,
        *,
        now_ns: int,
        stable_hint: bool = False,
    ) -> DialogueStabilityObservation:
        if not isinstance(text, str):
            raise TypeError("text must be a string.")
        if isinstance(now_ns, bool) or not isinstance(now_ns, int) or now_ns < 0:
            raise ValueError("now_ns must be a non-negative integer.")
        if not isinstance(stable_hint, bool):
            raise TypeError("stable_hint must be a boolean.")
        display = " ".join(unicodedata.normalize("NFKC", text).split())
        key = display.casefold()
        if key != self._candidate_key:
            self._candidate_key = key
            self._candidate_text = display
            self._candidate_since_ns = now_ns
            self._generation += 1
            if stable_hint and not key:
                if self._committed_key:
                    self._committed_key = ""
                    return DialogueStabilityObservation(
                        AutoDialogueDecision.CLEARED,
                        self._generation,
                    )
                return DialogueStabilityObservation(
                    AutoDialogueDecision.NONE,
                    self._generation,
                )
            if stable_hint and key:
                self._committed_key = key
                return DialogueStabilityObservation(
                    AutoDialogueDecision.READY,
                    self._generation,
                    display,
                )
            return DialogueStabilityObservation(
                AutoDialogueDecision.CHANGING,
                self._generation,
            )

        stable_ns = self._settings.stability_ms * 1_000_000
        if now_ns - self._candidate_since_ns < stable_ns and not stable_hint:
            return DialogueStabilityObservation(
                AutoDialogueDecision.NONE,
                max(1, self._generation),
            )
        if not key:
            if self._committed_key:
                self._committed_key = ""
                return DialogueStabilityObservation(
                    AutoDialogueDecision.CLEARED,
                    max(1, self._generation),
                )
            return DialogueStabilityObservation(
                AutoDialogueDecision.NONE,
                max(1, self._generation),
            )
        if key == self._committed_key:
            return DialogueStabilityObservation(
                AutoDialogueDecision.NONE,
                max(1, self._generation),
            )
        self._committed_key = key
        return DialogueStabilityObservation(
            AutoDialogueDecision.READY,
            max(1, self._generation),
            self._candidate_text,
        )


__all__ = [
    "AutoDialogueDecision",
    "AutoDialogueEvent",
    "AutoDialogueTarget",
    "DetectedRegionText",
    "DialogueStabilityDetector",
    "DialogueStabilityObservation",
]
