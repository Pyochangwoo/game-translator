from __future__ import annotations

from collections.abc import Callable, Iterator
from threading import Event

import pytest

from game_translator.application.glossary import select_glossary_matches
from game_translator.application.plain_translation import (
    PLAIN_TRANSLATION_MAX_CHARS,
    PlainTranslationPreview,
    PlainTranslationValidationError,
    validate_plain_translation,
)
from game_translator.application.ports.translation import ChatCompletionRequest
from game_translator.application.use_cases.translate_plain import (
    PLAIN_TRANSLATION_SYSTEM_MESSAGE,
    PlainTranslationCancelled,
    TranslatePlain,
    build_plain_translation_request,
)
from game_translator.domain.glossary import (
    GLOSSARY_NORMALIZATION_VERSION,
    GlossaryEntry,
    GlossaryEntryType,
    GlossarySnapshot,
)
from game_translator.domain.translation import (
    RegionSentenceCorrelation,
    StreamCorrelationError,
    TextDelta,
    TranslationCorrelation,
    TranslationStage,
)


def _correlation(
    *,
    stage: TranslationStage = TranslationStage.STAGE_1,
    regions: tuple[RegionSentenceCorrelation, ...] | None = None,
) -> TranslationCorrelation:
    return TranslationCorrelation(
        request_id="plain-request",
        capture_group_id="plain-capture",
        session_id="plain-session",
        stage=stage,
        regions=regions
        or (RegionSentenceCorrelation("dialogue-region", "sentence-1"),),
    )


class FakeProvider:
    def __init__(
        self,
        chunks: tuple[str, ...] = ("등불이 ", "깜빡인다."),
        *,
        correlation: TranslationCorrelation | None = None,
    ) -> None:
        self.chunks = chunks
        self.correlation = correlation
        self.requests: list[ChatCompletionRequest] = []
        self.closed = Event()

    def stream(
        self,
        request: ChatCompletionRequest,
        *,
        is_cancelled: Callable[[], bool],
    ) -> Iterator[TextDelta]:
        del is_cancelled
        self.requests.append(request)
        try:
            for chunk in self.chunks:
                yield TextDelta(self.correlation or request.correlation, chunk)
        finally:
            self.closed.set()


class FakePreviewSink:
    def __init__(self) -> None:
        self.updates: list[PlainTranslationPreview] = []
        self.clears: list[TranslationCorrelation] = []

    def update(self, preview: PlainTranslationPreview) -> None:
        self.updates.append(preview)

    def clear(self, correlation: TranslationCorrelation) -> None:
        self.clears.append(correlation)


def test_plain_translation_sends_only_source_as_dynamic_user_content() -> None:
    provider = FakeProvider()
    correlation = _correlation()

    result = TranslatePlain(provider).execute(
        correlation,
        "The lantern flickers.",
        is_cancelled=lambda: False,
    )

    assert result.translation == "등불이 깜빡인다."
    assert result.correlation is correlation
    assert result.region_id == "dialogue-region"
    assert result.sentence_id == "sentence-1"
    assert result.timings.first_delta_ms >= 0
    assert result.timings.first_preview_ms is None
    assert result.timings.stream_ms >= result.timings.first_delta_ms
    assert result.timings.total_ms >= result.timings.stream_ms
    assert provider.closed.is_set()
    request = provider.requests[0]
    assert request.json_schema is None
    assert request.generation_options is not None
    assert request.generation_options.temperature == 0.7
    assert request.generation_options.max_new_tokens == 64
    assert [(message.role.value, message.content) for message in request.messages] == [
        ("system", PLAIN_TRANSLATION_SYSTEM_MESSAGE),
        ("user", "The lantern flickers."),
    ]
    assert request.messages[-1].content == "The lantern flickers."
    assert request.messages[-1].content.count("The lantern flickers.") == 1
    visible_text = "\n".join(message.content for message in request.messages)
    for app_value in (
        correlation.request_id,
        correlation.capture_group_id,
        correlation.session_id,
        result.region_id,
        result.sentence_id,
    ):
        assert app_value not in visible_text


def test_plain_preview_is_cumulative_and_first_delta_and_preview_are_distinct() -> None:
    ticks = iter(
        (
            0,
            1_000_000,
            3_000_000,
            4_000_000,
            6_000_000,
            8_000_000,
        )
    )
    correlation = _correlation()
    preview = FakePreviewSink()

    result = TranslatePlain(
        FakeProvider(),
        perf_counter_ns=ticks.__next__,
    ).execute(
        correlation,
        "The lantern flickers.",
        is_cancelled=lambda: False,
        preview_sink=preview,
    )

    assert [update.translation for update in preview.updates] == [
        "등불이 ",
        "등불이 깜빡인다.",
    ]
    assert all(update.correlation is correlation for update in preview.updates)
    assert all(update.first_delta_ms == 2 for update in preview.updates)
    assert preview.clears == []
    assert result.timings.first_delta_ms == 2
    assert result.timings.first_preview_ms == 3
    assert result.timings.stream_ms == 5
    assert result.timings.validation_ms == 2
    assert result.timings.total_ms == 8


def test_invalid_plain_result_clears_provisional_preview() -> None:
    correlation = _correlation()
    preview = FakePreviewSink()

    with pytest.raises(PlainTranslationValidationError):
        TranslatePlain(FakeProvider(("English only.",))).execute(
            correlation,
            "The lantern flickers.",
            is_cancelled=lambda: False,
            preview_sink=preview,
        )

    assert [update.translation for update in preview.updates] == ["English only."]
    assert preview.clears == [correlation]


def _glossary_selection(source_text: str, *, max_entries: int = 8):
    snapshot = GlossarySnapshot(
        "private-glossary-id",
        "private-profile-id",
        7,
        GLOSSARY_NORMALIZATION_VERSION,
        (
            GlossaryEntry(
                "private-mara-id",
                "Mara",
                "마라",
                GlossaryEntryType.CHARACTER,
            ),
            GlossaryEntry(
                "private-potion-id",
                "Potion",
                "상처약",
                GlossaryEntryType.ITEM,
            ),
        ),
    )
    return select_glossary_matches(
        source_text,
        snapshot,
        max_entries=max_entries,
    )


def test_plain_request_appends_only_matched_terms_and_keeps_exact_user_source() -> None:
    source = "  Mara waits.  "

    request = build_plain_translation_request(
        _correlation(),
        source,
        glossary_matches=_glossary_selection(source),
    )

    assert request.messages[0].content == (
        f"{PLAIN_TRANSLATION_SYSTEM_MESSAGE}\n\n"
        "Use these game-specific terms when they occur:\n"
        "- Mara -> 마라"
    )
    assert request.messages[1].content == source
    visible_text = "\n".join(message.content for message in request.messages)
    assert "Potion" not in visible_text
    assert "private-" not in visible_text
    assert "glossary" not in visible_text.casefold()
    provenance = request.glossary_provenance
    assert provenance is not None
    assert provenance.glossary_id == "private-glossary-id"
    assert provenance.profile_id == "private-profile-id"
    assert provenance.glossary_version == 7
    assert provenance.normalization_version == GLOSSARY_NORMALIZATION_VERSION
    assert provenance.selection_fingerprint == _glossary_selection(source).fingerprint
    assert provenance.truncated is False


def test_no_glossary_match_preserves_the_existing_wire_messages_exactly() -> None:
    correlation = _correlation()
    source = "The lantern flickers."

    baseline = build_plain_translation_request(correlation, source)
    unmatched = build_plain_translation_request(
        correlation,
        source,
        glossary_matches=_glossary_selection(source),
    )

    assert unmatched.messages == baseline.messages
    assert baseline.glossary_provenance is None
    assert unmatched.glossary_provenance is not None
    assert unmatched.glossary_provenance.glossary_id == "private-glossary-id"
    assert unmatched.glossary_provenance.profile_id == "private-profile-id"
    assert unmatched.glossary_provenance.glossary_version == 7
    assert unmatched.glossary_provenance.selection_fingerprint


def test_plain_request_preserves_glossary_truncation_in_local_provenance() -> None:
    selection = _glossary_selection("Mara uses a Potion.", max_entries=1)

    request = build_plain_translation_request(
        _correlation(),
        "Mara uses a Potion.",
        glossary_matches=selection,
    )

    assert selection.truncated is True
    assert request.glossary_provenance is not None
    assert request.glossary_provenance.truncated is True


def test_translate_plain_forwards_optional_glossary_matches_to_provider() -> None:
    source = "Mara waits."
    provider = FakeProvider()

    result = TranslatePlain(provider).execute(
        _correlation(),
        source,
        is_cancelled=lambda: False,
        glossary_matches=_glossary_selection(source),
    )

    assert result.translation == "등불이 깜빡인다."
    assert provider.requests[0].messages[1].content == source
    assert "- Mara -> 마라" in provider.requests[0].messages[0].content


@pytest.mark.parametrize(
    "output",
    [
        "",
        "English only.",
        "등불이 깜빡인다. The lantern flickers. SOURCE-SECRET",
        "<start_of_turn>translation\n등불이 깜빡인다.",
        "등불이 깜빡인다.<|eot_id|>",
        "가" * (PLAIN_TRANSLATION_MAX_CHARS + 1),
    ],
)
def test_plain_translation_validation_fails_closed_without_echoing_text(
    output: str,
) -> None:
    source = "The lantern flickers. SOURCE-SECRET"

    with pytest.raises(PlainTranslationValidationError) as captured:
        validate_plain_translation(source, output)

    message = str(captured.value)
    assert "SOURCE-SECRET" not in message
    if output:
        assert output not in message


def test_plain_translation_rejects_wrong_correlation_and_closes_stream() -> None:
    unrelated = TranslationCorrelation(
        request_id="other-request",
        capture_group_id="plain-capture",
        session_id="plain-session",
        stage=TranslationStage.STAGE_1,
        regions=(RegionSentenceCorrelation("dialogue-region", "sentence-1"),),
    )
    provider = FakeProvider(correlation=unrelated)

    with pytest.raises(StreamCorrelationError, match="correlation"):
        TranslatePlain(provider).execute(
            _correlation(),
            "The lantern flickers.",
            is_cancelled=lambda: False,
        )

    assert provider.closed.is_set()


def test_plain_translation_mid_stream_cancellation_closes_stream() -> None:
    cancelled = Event()

    class CancellingProvider(FakeProvider):
        def stream(
            self,
            request: ChatCompletionRequest,
            *,
            is_cancelled: Callable[[], bool],
        ) -> Iterator[TextDelta]:
            del is_cancelled
            self.requests.append(request)
            try:
                yield TextDelta(request.correlation, "등불이 ")
                cancelled.set()
                yield TextDelta(request.correlation, "깜빡인다.")
            finally:
                self.closed.set()

    provider = CancellingProvider()

    with pytest.raises(PlainTranslationCancelled, match="cancelled"):
        TranslatePlain(provider).execute(
            _correlation(),
            "The lantern flickers.",
            is_cancelled=cancelled.is_set,
        )

    assert provider.closed.is_set()


@pytest.mark.parametrize(
    "correlation",
    [
        _correlation(stage=TranslationStage.STAGE_2),
        _correlation(
            regions=(
                RegionSentenceCorrelation("dialogue", "sentence-1"),
                RegionSentenceCorrelation("choice", "sentence-2"),
            )
        ),
    ],
)
def test_plain_translation_requires_one_stage1_region(
    correlation: TranslationCorrelation,
) -> None:
    provider = FakeProvider()

    with pytest.raises(ValueError):
        TranslatePlain(provider).execute(
            correlation,
            "The lantern flickers.",
            is_cancelled=lambda: False,
        )

    assert provider.requests == []
