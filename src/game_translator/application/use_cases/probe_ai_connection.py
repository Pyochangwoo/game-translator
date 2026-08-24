from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from enum import StrEnum
from time import perf_counter_ns
from typing import TypeAlias
from uuid import uuid4

from game_translator.application.plain_translation import (
    PLAIN_TRANSLATION_MAX_CHARS,
    PlainTranslationValidationError,
    validate_plain_translation,
)
from game_translator.application.ports.translation import StreamingChatProvider
from game_translator.application.use_cases.translate_plain import (
    build_plain_translation_request,
)
from game_translator.domain.translation import (
    RegionSentenceCorrelation,
    TextDelta,
    TranslationCorrelation,
    TranslationStage,
)

PROBE_MAX_OUTPUT_CHARS = PLAIN_TRANSLATION_MAX_CHARS
_PROBE_REGION_ID = "ai-probe-region"
_PROBE_SOURCE_TEXT = "The lantern flickers."
_JsonValue: TypeAlias = (
    bool | int | float | str | list["_JsonValue"] | dict[str, "_JsonValue"] | None
)


class AiConnectionProbeStatus(StrEnum):
    SUCCESS = "SUCCESS"
    CANCELLED = "CANCELLED"
    TRANSPORT_ERROR = "TRANSPORT_ERROR"
    CORRELATION_ERROR = "CORRELATION_ERROR"
    PLAIN_VALIDATION_ERROR = "PLAIN_VALIDATION_ERROR"


def _milliseconds(value: object, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{field_name} must be a number.")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0:
        raise ValueError(f"{field_name} must be finite and non-negative.")
    return numeric


@dataclass(frozen=True, slots=True)
class AiConnectionProbeResult:
    status: AiConnectionProbeStatus
    transport_succeeded: bool
    first_delta_ms: float | None
    stream_ms: float
    validation_ms: float
    total_ms: float
    plain_validation_succeeded: bool
    delta_count: int

    def __post_init__(self) -> None:
        if not isinstance(self.status, AiConnectionProbeStatus):
            raise TypeError("status must be AiConnectionProbeStatus.")
        if not isinstance(self.transport_succeeded, bool):
            raise TypeError("transport_succeeded must be a boolean.")
        if not isinstance(self.plain_validation_succeeded, bool):
            raise TypeError("plain_validation_succeeded must be a boolean.")
        if self.first_delta_ms is not None:
            _milliseconds(self.first_delta_ms, "first_delta_ms")
        _milliseconds(self.stream_ms, "stream_ms")
        _milliseconds(self.validation_ms, "validation_ms")
        _milliseconds(self.total_ms, "total_ms")
        if isinstance(self.delta_count, bool) or not isinstance(self.delta_count, int):
            raise TypeError("delta_count must be an integer.")
        if self.delta_count < 0:
            raise ValueError("delta_count must be non-negative.")
        if (self.delta_count == 0) is not (self.first_delta_ms is None):
            raise ValueError("first_delta_ms must be present exactly when a delta was received.")
        if self.plain_validation_succeeded and not self.transport_succeeded:
            raise ValueError("plain validation success requires transport success.")
        if self.first_delta_ms is not None and self.first_delta_ms > self.stream_ms:
            raise ValueError("first_delta_ms must not exceed stream_ms.")
        if self.stream_ms > self.total_ms or self.validation_ms > self.total_ms:
            raise ValueError("stage timings must not exceed total_ms.")
        if self.status is AiConnectionProbeStatus.SUCCESS:
            if not (
                self.transport_succeeded
                and self.plain_validation_succeeded
                and self.delta_count > 0
            ):
                raise ValueError("SUCCESS requires transport, plain validation, and a delta.")
        elif self.status in {
            AiConnectionProbeStatus.TRANSPORT_ERROR,
            AiConnectionProbeStatus.CORRELATION_ERROR,
        }:
            if self.transport_succeeded or self.plain_validation_succeeded:
                raise ValueError(
                    "transport/correlation failure cannot report stage success."
                )
        elif (
            self.status is AiConnectionProbeStatus.PLAIN_VALIDATION_ERROR
            and (not self.transport_succeeded or self.plain_validation_succeeded)
        ):
            raise ValueError(
                "plain validation failure requires only transport success."
            )


def make_transport_compatible_json_schema(
    schema: Mapping[str, object],
) -> dict[str, object]:
    """Copy a structured-lane schema without llama.cpp-incompatible maxLength."""

    if not isinstance(schema, Mapping):
        raise TypeError("schema must be a mapping.")
    active: set[int] = set()

    def copy_value(value: object) -> _JsonValue:
        if isinstance(value, Mapping):
            identity = id(value)
            if identity in active:
                raise ValueError("schema must not contain recursive containers.")
            active.add(identity)
            try:
                copied: dict[str, _JsonValue] = {}
                for key, child in value.items():
                    if not isinstance(key, str):
                        raise TypeError("schema object keys must be strings.")
                    if key == "maxLength":
                        continue
                    copied[key] = copy_value(child)
                return copied
            finally:
                active.remove(identity)
        if isinstance(value, (list, tuple)):
            identity = id(value)
            if identity in active:
                raise ValueError("schema must not contain recursive containers.")
            active.add(identity)
            try:
                return [copy_value(child) for child in value]
            finally:
                active.remove(identity)
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("schema numbers must be finite.")
        if value is None or isinstance(value, (bool, int, float, str)):
            return value
        raise TypeError("schema must contain only JSON-compatible values.")

    copied = copy_value(schema)
    if not isinstance(copied, dict):
        raise TypeError("schema must produce a JSON object.")
    return copied


def _elapsed_ms(start_ns: int, end_ns: int) -> float:
    return max(0, end_ns - start_ns) / 1_000_000


class ProbeAiConnection:
    """Exercise schema-free streaming and completed plain translation validation."""

    def __init__(
        self,
        provider: StreamingChatProvider,
        *,
        clock_ns: Callable[[], int] = perf_counter_ns,
    ) -> None:
        if not callable(clock_ns):
            raise TypeError("clock_ns must be callable.")
        self._provider = provider
        self._clock_ns = clock_ns

    def execute(
        self,
        *,
        is_cancelled: Callable[[], bool],
    ) -> AiConnectionProbeResult:
        if not callable(is_cancelled):
            raise TypeError("is_cancelled must be callable.")
        started_ns = self._clock_ns()
        correlation = self._correlation()
        request = build_plain_translation_request(correlation, _PROBE_SOURCE_TEXT)
        chunks: list[str] = []
        output_chars = 0
        delta_count = 0
        first_delta_ns: int | None = None
        stream_finished_ns = started_ns

        try:
            if self._cancelled(is_cancelled):
                return self._result(
                    AiConnectionProbeStatus.CANCELLED,
                    started_ns=started_ns,
                    stream_finished_ns=self._clock_ns(),
                )
            iterator = self._provider.stream(request, is_cancelled=is_cancelled)
            try:
                for delta in iterator:
                    if self._cancelled(is_cancelled):
                        return self._result(
                            AiConnectionProbeStatus.CANCELLED,
                            started_ns=started_ns,
                            stream_finished_ns=self._clock_ns(),
                            first_delta_ns=first_delta_ns,
                            delta_count=delta_count,
                        )
                    if not isinstance(delta, TextDelta):
                        raise TypeError("provider returned a non-delta value")
                    if delta.correlation != correlation:
                        return self._result(
                            AiConnectionProbeStatus.CORRELATION_ERROR,
                            started_ns=started_ns,
                            stream_finished_ns=self._clock_ns(),
                            first_delta_ns=first_delta_ns,
                            delta_count=delta_count,
                        )
                    if first_delta_ns is None:
                        first_delta_ns = self._clock_ns()
                    delta_count += 1
                    output_chars += len(delta.text)
                    if output_chars > PROBE_MAX_OUTPUT_CHARS:
                        raise PlainTranslationValidationError(
                            "plain translation exceeds the size limit"
                        )
                    chunks.append(delta.text)
            finally:
                close = getattr(iterator, "close", None)
                if callable(close):
                    with suppress(Exception):
                        close()
            stream_finished_ns = self._clock_ns()
        except PlainTranslationValidationError:
            stream_finished_ns = self._clock_ns()
            return self._result(
                AiConnectionProbeStatus.PLAIN_VALIDATION_ERROR,
                started_ns=started_ns,
                stream_finished_ns=stream_finished_ns,
                first_delta_ns=first_delta_ns,
                delta_count=delta_count,
                transport_succeeded=True,
            )
        except Exception:
            stream_finished_ns = self._clock_ns()
            return self._result(
                (
                    AiConnectionProbeStatus.CANCELLED
                    if self._cancelled_without_error(is_cancelled)
                    else AiConnectionProbeStatus.TRANSPORT_ERROR
                ),
                started_ns=started_ns,
                stream_finished_ns=stream_finished_ns,
                first_delta_ns=first_delta_ns,
                delta_count=delta_count,
            )

        if self._cancelled_without_error(is_cancelled):
            return self._result(
                AiConnectionProbeStatus.CANCELLED,
                started_ns=started_ns,
                stream_finished_ns=stream_finished_ns,
                first_delta_ns=first_delta_ns,
                delta_count=delta_count,
                transport_succeeded=True,
            )

        validation_started_ns = self._clock_ns()
        try:
            validate_plain_translation(_PROBE_SOURCE_TEXT, "".join(chunks))
        except Exception:
            return self._result(
                AiConnectionProbeStatus.PLAIN_VALIDATION_ERROR,
                started_ns=started_ns,
                stream_finished_ns=stream_finished_ns,
                first_delta_ns=first_delta_ns,
                delta_count=delta_count,
                transport_succeeded=True,
                validation_started_ns=validation_started_ns,
                validation_finished_ns=self._clock_ns(),
            )
        validation_finished_ns = self._clock_ns()
        if self._cancelled_without_error(is_cancelled):
            return self._result(
                AiConnectionProbeStatus.CANCELLED,
                started_ns=started_ns,
                stream_finished_ns=stream_finished_ns,
                first_delta_ns=first_delta_ns,
                delta_count=delta_count,
                transport_succeeded=True,
                plain_validation_succeeded=True,
                validation_started_ns=validation_started_ns,
                validation_finished_ns=validation_finished_ns,
            )
        return self._result(
            AiConnectionProbeStatus.SUCCESS,
            started_ns=started_ns,
            stream_finished_ns=stream_finished_ns,
            first_delta_ns=first_delta_ns,
            delta_count=delta_count,
            transport_succeeded=True,
            plain_validation_succeeded=True,
            validation_started_ns=validation_started_ns,
            validation_finished_ns=validation_finished_ns,
        )

    @staticmethod
    def _correlation() -> TranslationCorrelation:
        token = uuid4().hex
        return TranslationCorrelation(
            request_id=f"ai-probe-{token}",
            capture_group_id=f"ai-probe-capture-{token}",
            session_id=f"ai-probe-session-{token}",
            stage=TranslationStage.STAGE_1,
            regions=(
                RegionSentenceCorrelation(
                    region_id=_PROBE_REGION_ID,
                    sentence_id=f"ai-probe-sentence-{token}",
                ),
            ),
        )

    @staticmethod
    def _cancelled(callback: Callable[[], bool]) -> bool:
        value = callback()
        if not isinstance(value, bool):
            raise TypeError("is_cancelled must return a boolean.")
        return value

    @classmethod
    def _cancelled_without_error(cls, callback: Callable[[], bool]) -> bool:
        try:
            return cls._cancelled(callback)
        except Exception:
            return False

    def _result(
        self,
        status: AiConnectionProbeStatus,
        *,
        started_ns: int,
        stream_finished_ns: int,
        first_delta_ns: int | None = None,
        delta_count: int = 0,
        transport_succeeded: bool = False,
        plain_validation_succeeded: bool = False,
        validation_started_ns: int | None = None,
        validation_finished_ns: int | None = None,
    ) -> AiConnectionProbeResult:
        finished_ns = self._clock_ns()
        validation_ms = 0.0
        if validation_started_ns is not None and validation_finished_ns is not None:
            validation_ms = _elapsed_ms(validation_started_ns, validation_finished_ns)
        return AiConnectionProbeResult(
            status=status,
            transport_succeeded=transport_succeeded,
            first_delta_ms=(
                None
                if first_delta_ns is None
                else _elapsed_ms(started_ns, first_delta_ns)
            ),
            stream_ms=_elapsed_ms(started_ns, stream_finished_ns),
            validation_ms=validation_ms,
            total_ms=_elapsed_ms(started_ns, finished_ns),
            plain_validation_succeeded=plain_validation_succeeded,
            delta_count=delta_count,
        )


__all__ = [
    "PROBE_MAX_OUTPUT_CHARS",
    "AiConnectionProbeResult",
    "AiConnectionProbeStatus",
    "ProbeAiConnection",
    "make_transport_compatible_json_schema",
]
