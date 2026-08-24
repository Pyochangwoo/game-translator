from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from game_translator.application.ports.text_source import TextSourceProvider
from game_translator.application.use_cases.acquire_region_text import (
    AcquireRegionText,
    AcquireRegionTextRequest,
    AcquireRegionTextResult,
)
from game_translator.application.use_cases.capture_game_region import (
    CaptureGameRegion,
    CaptureResult,
)
from game_translator.application.use_cases.recognize_text import (
    RecognizeText,
    RecognizeTextResult,
)
from game_translator.domain.models import GameWindow
from game_translator.domain.profile import OcrRegion
from game_translator.domain.text_source import MelonDsEndpoint, TextSourceKind


def _never_cancelled() -> bool:
    return False


@dataclass(frozen=True, slots=True)
class ProfileRegionPreview:
    region_id: str
    capture: CaptureResult | None
    recognition: RecognizeTextResult | None
    acquisition: AcquireRegionTextResult | None = None


class PreviewProfileRegion:
    def __init__(
        self,
        capture_game_region: CaptureGameRegion,
        recognize_text: RecognizeText | Callable[[], RecognizeText],
        *,
        text_source_provider: TextSourceProvider | None = None,
        melon_ds_endpoint: MelonDsEndpoint | None = None,
    ) -> None:
        self._capture_game_region = capture_game_region
        self._recognize_text = recognize_text
        self._melon_ds_endpoint = melon_ds_endpoint
        self._acquire_text = AcquireRegionText(
            text_source_provider,
            capture_game_region,
            recognize_text,
        )

    def _resolved_recognize_text(self) -> RecognizeText:
        value = self._recognize_text
        resolved = (
            value
            if callable(getattr(value, "execute", None))
            else value()
        )
        if not callable(getattr(resolved, "execute", None)):
            raise TypeError("recognize_text factory must return an OCR executor.")
        self._recognize_text = resolved
        return resolved  # type: ignore[return-value]

    def execute(
        self,
        window: GameWindow,
        region: OcrRegion,
        *,
        melon_ds_endpoint: MelonDsEndpoint | None = None,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> ProfileRegionPreview:
        if not isinstance(window, GameWindow):
            raise TypeError("window must be GameWindow.")
        if not isinstance(region, OcrRegion):
            raise TypeError("region must be OcrRegion.")
        if is_cancelled is None:
            is_cancelled = _never_cancelled
        if not callable(is_cancelled):
            raise TypeError("is_cancelled must be callable.")
        if region.text_source.kind is TextSourceKind.MELONDS_GDB:
            acquisition = self._acquire_text.execute(
                AcquireRegionTextRequest(
                    window=window,
                    region=region.rect,
                    text_source=region.text_source,
                    melon_ds_endpoint=(
                        melon_ds_endpoint or self._melon_ds_endpoint
                    ),
                    ocr_options=region.ocr_options,
                ),
                is_cancelled=is_cancelled,
            )
            return ProfileRegionPreview(
                region_id=region.id,
                capture=None,
                recognition=None,
                acquisition=acquisition,
            )
        capture = self._capture_game_region.execute(window, region.rect)
        recognition = (
            None
            if capture.black_frame
            else self._resolved_recognize_text().execute(
                capture.frame,
                region.ocr_options,
            )
        )
        return ProfileRegionPreview(
            region_id=region.id,
            capture=capture,
            recognition=recognition,
        )


__all__ = ["PreviewProfileRegion", "ProfileRegionPreview"]
