from game_translator.domain.errors import CapabilityUnavailable
from game_translator.domain.ocr import (
    OcrModelVariant,
    OcrProviderResult,
    PreparedOcrImage,
)


class UnavailableOcrProvider:
    def __init__(self, reason: str) -> None:
        if not isinstance(reason, str):
            raise TypeError("reason must be a string.")
        self._reason = reason or "OCR runtime is unavailable."

    def recognize(
        self,
        image: PreparedOcrImage,
        model: OcrModelVariant,
    ) -> OcrProviderResult:
        del image, model
        raise CapabilityUnavailable("ocr", self._reason)
