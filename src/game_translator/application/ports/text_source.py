from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from game_translator.domain.text_source import (
    MelonDsEndpoint,
    MelonDsMemoryBinding,
)


class TextSourceError(RuntimeError):
    """Base error for sanitized failures while acquiring engine text."""


class TextSourceCancelled(TextSourceError):
    """The caller cancelled an in-flight text-source read."""


class TextSourceConnectionError(TextSourceError):
    """The configured text source could not be reached safely."""


class TextSourceProtocolError(TextSourceError):
    """The text source returned an invalid or incomplete protocol response."""


class TextSourceBoundsError(TextSourceError):
    """A resolved guest-memory read left the allowed address range."""


class TextSourceIdentityError(TextSourceError):
    """The running game did not match the configured immutable identity."""


class TextSourceDecodeError(TextSourceError):
    """Guest-memory bytes did not satisfy the configured decoder contract."""


@dataclass(frozen=True, slots=True)
class TextSourceReadResult:
    text: str
    read_ms: float

    def __post_init__(self) -> None:
        if not isinstance(self.text, str):
            raise TypeError("text must be a string.")
        if isinstance(self.read_ms, bool) or not isinstance(
            self.read_ms,
            (int, float),
        ):
            raise TypeError("read_ms must be a number.")
        read_ms = float(self.read_ms)
        if not math.isfinite(read_ms) or read_ms < 0:
            raise ValueError("read_ms must be a finite non-negative number.")
        object.__setattr__(self, "read_ms", read_ms)


class TextSourceProvider(Protocol):
    """Read visible text from a non-OCR source without exposing raw memory."""

    def read(
        self,
        endpoint: MelonDsEndpoint,
        binding: MelonDsMemoryBinding,
        *,
        is_cancelled: Callable[[], bool],
    ) -> TextSourceReadResult: ...

    def close(self) -> None: ...


__all__ = [
    "TextSourceBoundsError",
    "TextSourceCancelled",
    "TextSourceConnectionError",
    "TextSourceDecodeError",
    "TextSourceError",
    "TextSourceIdentityError",
    "TextSourceProtocolError",
    "TextSourceProvider",
    "TextSourceReadResult",
]
