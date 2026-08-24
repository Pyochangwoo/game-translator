from typing import Protocol

from game_translator.domain.models import CapturedFrame
from game_translator.domain.ocr import (
    OcrModelVariant,
    OcrPreprocessOptions,
    OcrProviderResult,
    PreparedOcrImage,
)


class OcrPreprocessor(Protocol):
    def preprocess(
        self,
        frame: CapturedFrame,
        options: OcrPreprocessOptions,
    ) -> PreparedOcrImage: ...


class OcrProvider(Protocol):
    def recognize(
        self,
        image: PreparedOcrImage,
        model: OcrModelVariant,
    ) -> OcrProviderResult: ...
