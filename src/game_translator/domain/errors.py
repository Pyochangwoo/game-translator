class CapabilityUnavailable(RuntimeError):
    def __init__(self, feature: str, reason: str) -> None:
        self.feature = feature
        self.reason = reason
        super().__init__(f"{feature}: {reason}")


class CaptureError(RuntimeError):
    """Base error for failures that prevent a client-area capture."""


class WindowMinimizedError(CaptureError):
    def __init__(self) -> None:
        super().__init__("최소화된 번역 대상 창은 캡처할 수 없습니다.")
