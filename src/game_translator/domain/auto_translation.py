from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class AutoTranslationSettings:
    """Persisted, provider-neutral automatic dialogue detection policy."""

    enabled: bool = False
    poll_interval_ms: int = 100
    stability_ms: int = 250
    max_ocr_interval_ms: int = 350

    def __post_init__(self) -> None:
        if not isinstance(self.enabled, bool):
            raise TypeError("enabled must be a boolean.")
        for name, minimum, maximum in (
            ("poll_interval_ms", 100, 1_000),
            ("stability_ms", 150, 2_000),
            ("max_ocr_interval_ms", 250, 5_000),
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{name} must be an integer.")
            if not minimum <= value <= maximum:
                raise ValueError(f"{name} must be between {minimum} and {maximum}.")
        if self.max_ocr_interval_ms < self.poll_interval_ms:
            raise ValueError("max_ocr_interval_ms must not be shorter than polling.")


__all__ = ["AutoTranslationSettings"]
