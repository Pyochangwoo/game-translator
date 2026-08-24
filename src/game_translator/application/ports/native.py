from typing import Protocol

from game_translator.domain.models import CapabilityReport


class NativeCapabilities(Protocol):
    def inspect(self) -> CapabilityReport: ...

