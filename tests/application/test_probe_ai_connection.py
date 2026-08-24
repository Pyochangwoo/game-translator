from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import FrozenInstanceError
from threading import Event

import pytest

from game_translator.application.plain_translation import (
    PLAIN_TRANSLATION_MAX_CHARS,
)
from game_translator.application.ports.translation import ChatCompletionRequest
from game_translator.application.use_cases.probe_ai_connection import (
    AiConnectionProbeResult,
    AiConnectionProbeStatus,
    ProbeAiConnection,
    make_transport_compatible_json_schema,
)
from game_translator.application.use_cases.translate_plain import (
    PLAIN_TRANSLATION_SYSTEM_MESSAGE,
)
from game_translator.domain.translation import (
    TextDelta,
    TranslationCorrelation,
)


class FakeProvider:
    def __init__(
        self,
        chunks: tuple[str, ...] = ("등뢍이 ", "깜빡인다."),
        *,
        error: Exception | None = None,
        correlation: TranslationCorrelation | None = None,
    ) -> None:
        self.chunks = chunks
        self.error = error
        self.correlation = correlation
        self.requests: list[ChatCompletionRequest] = []

    def stream(
        self,
        request: ChatCompletionRequest,
        *,
        is_cancelled: Callable[[], bool],
    ) -> Iterator[TextDelta]:
        del is_cancelled
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        correlation = self.correlation or request.correlation
        for chunk in self.chunks:
            yield TextDelta(correlation=correlation, text=chunk)


def test_probe_success_reports_plain_validation_and_sends_source_only() -> None:
    provider = FakeProvider()

    result = ProbeAiConnection(provider).execute(is_cancelled=lambda: False)

    assert result.status is AiConnectionProbeStatus.SUCCESS
    assert result.transport_succeeded
    assert result.plain_validation_succeeded
    assert result.delta_count == 2
    assert result.first_delta_ms is not None
    assert result.stream_ms >= 0
    assert result.validation_ms >= 0
    assert result.total_ms >= 0
    request = provider.requests[0]
    assert request.correlation.stage.value == "STAGE_1"
    assert request.correlation.regions[0].region_id == "ai-probe-region"
    assert request.correlation.regions[0].item_ids == ()
    assert request.json_schema is None
    assert [(message.role.value, message.content) for message in request.messages] == [
        ("system", PLAIN_TRANSLATION_SYSTEM_MESSAGE),
        ("user", "The lantern flickers.")
    ]
    visible_text = "\n".join(message.content for message in request.messages)
    for forbidden in (
        "ai-probe",
        "region_id",
        "request_id",
        "capture_group_id",
        "session_id",
        "sentence_id",
    ):
        assert forbidden not in visible_text.casefold()


def test_probe_transport_failure_does_not_expose_provider_or_prompt_text() -> None:
    provider = FakeProvider(error=RuntimeError("AUTH-SECRET PROMPT-SECRET"))

    result = ProbeAiConnection(provider).execute(is_cancelled=lambda: False)

    assert result.status is AiConnectionProbeStatus.TRANSPORT_ERROR
    assert not result.transport_succeeded
    assert result.first_delta_ms is None
    assert "SECRET" not in repr(result)


def test_probe_rejects_mismatched_delta_correlation() -> None:
    initial_provider = FakeProvider()
    ProbeAiConnection(initial_provider).execute(is_cancelled=lambda: False)
    original = initial_provider.requests[0].correlation
    unrelated = TranslationCorrelation(
        request_id="unrelated-request",
        capture_group_id=original.capture_group_id,
        session_id=original.session_id,
        stage=original.stage,
        regions=original.regions,
    )

    result = ProbeAiConnection(FakeProvider(correlation=unrelated)).execute(
        is_cancelled=lambda: False
    )

    assert result.status is AiConnectionProbeStatus.CORRELATION_ERROR
    assert not result.transport_succeeded
    assert not result.plain_validation_succeeded


@pytest.mark.parametrize(
    "chunks",
    [
        (),
        ("English only.",),
        ("The lantern flickers.",),
        ("<start_of_turn>translation\n등뢍이 깜빡인다.",),
        ("가" * (PLAIN_TRANSLATION_MAX_CHARS + 1),),
    ],
)
def test_probe_distinguishes_plain_validation_failure(
    chunks: tuple[str, ...],
) -> None:
    result = ProbeAiConnection(FakeProvider(chunks)).execute(
        is_cancelled=lambda: False
    )

    assert result.status is AiConnectionProbeStatus.PLAIN_VALIDATION_ERROR
    assert result.transport_succeeded
    assert not result.plain_validation_succeeded
    assert "English only" not in repr(result)


def test_probe_honours_cancellation_before_transport() -> None:
    provider = FakeProvider()

    result = ProbeAiConnection(provider).execute(is_cancelled=lambda: True)

    assert result.status is AiConnectionProbeStatus.CANCELLED
    assert not result.transport_succeeded
    assert provider.requests == []


def test_probe_honours_mid_stream_cancellation_and_closes_iterator() -> None:
    cancelled = Event()
    closed = Event()

    class CancellingProvider:
        def stream(
            self,
            request: ChatCompletionRequest,
            *,
            is_cancelled: Callable[[], bool],
        ) -> Iterator[TextDelta]:
            del is_cancelled
            try:
                yield TextDelta(request.correlation, "등뢍이 ")
                cancelled.set()
                yield TextDelta(request.correlation, "깜빡인다.")
            finally:
                closed.set()

    result = ProbeAiConnection(CancellingProvider()).execute(
        is_cancelled=cancelled.is_set
    )

    assert result.status is AiConnectionProbeStatus.CANCELLED
    assert result.delta_count == 1
    assert result.first_delta_ms is not None
    assert closed.is_set()


def test_probe_result_is_immutable() -> None:
    result = ProbeAiConnection(FakeProvider()).execute(is_cancelled=lambda: False)

    with pytest.raises(FrozenInstanceError):
        result.total_ms = 0  # type: ignore[misc]


def test_transport_schema_copy_preserves_structured_lane_compatibility() -> None:
    source = {
        "type": "object",
        "maxLength": 99,
        "$defs": {
            "text": {
                "anyOf": (
                    {"type": "string", "maxLength": 4000},
                    {"type": "null"},
                )
            }
        },
    }

    compatible = make_transport_compatible_json_schema(source)

    assert not _contains_key(compatible, "maxLength")
    assert _contains_key(source, "maxLength")
    assert compatible["$defs"] is not source["$defs"]


def test_transport_schema_copy_rejects_recursive_or_non_json_values() -> None:
    recursive: dict[str, object] = {}
    recursive["self"] = recursive

    with pytest.raises(ValueError, match="recursive"):
        make_transport_compatible_json_schema(recursive)
    with pytest.raises(TypeError, match="JSON-compatible"):
        make_transport_compatible_json_schema({"invalid": object()})


def test_probe_result_rejects_inconsistent_success_flags() -> None:
    with pytest.raises(ValueError, match="SUCCESS"):
        AiConnectionProbeResult(
            status=AiConnectionProbeStatus.SUCCESS,
            transport_succeeded=True,
            first_delta_ms=None,
            stream_ms=1.0,
            validation_ms=1.0,
            total_ms=2.0,
            plain_validation_succeeded=False,
            delta_count=0,
        )


def _contains_key(value: object, target: str) -> bool:
    if isinstance(value, Mapping):
        return target in value or any(
            _contains_key(child, target) for child in value.values()
        )
    if isinstance(value, (list, tuple)):
        return any(_contains_key(child, target) for child in value)
    return False
