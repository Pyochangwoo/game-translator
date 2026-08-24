from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from time import perf_counter_ns

from game_translator.application.context import render_context_block
from game_translator.application.glossary import render_glossary_block
from game_translator.application.plain_translation import (
    PLAIN_TRANSLATION_MAX_CHARS,
    PlainTranslationPreview,
    PlainTranslationPreviewSink,
    PlainTranslationResult,
    PlainTranslationTimings,
    PlainTranslationValidationError,
    validate_plain_source,
    validate_plain_translation,
)
from game_translator.application.ports.translation import (
    ChatCompletionRequest,
    ChatGenerationOptions,
    ChatMessage,
    ChatRole,
    ContextRequestProvenance,
    GlossaryRequestProvenance,
    StreamingChatProvider,
)
from game_translator.domain.context import ContextSelection
from game_translator.domain.glossary import GlossarySelection
from game_translator.domain.translation import (
    StreamCorrelationError,
    TextDelta,
    TranslationCorrelation,
    TranslationError,
    TranslationStage,
)

Clock = Callable[[], int]

PLAIN_TRANSLATION_SYSTEM_MESSAGE = (
    "Translate English game dialogue into natural Korean. Return only the translation."
)
_FAST_PLAIN_GENERATION_OPTIONS = ChatGenerationOptions(
    temperature=0.7,
    max_new_tokens=64,
)


class PlainTranslationCancelled(TranslationError):
    """The caller cancelled a plain translation before validation completed."""


def build_plain_translation_request(
    correlation: TranslationCorrelation,
    source_text: str,
    *,
    glossary_matches: GlossarySelection | None = None,
    context_selection: ContextSelection | None = None,
    generation_options: ChatGenerationOptions | None = None,
) -> ChatCompletionRequest:
    """Build a schema-free request whose dynamic user content is only source text."""

    if not isinstance(correlation, TranslationCorrelation):
        raise TypeError("correlation must be TranslationCorrelation.")
    if correlation.stage is not TranslationStage.STAGE_1:
        raise ValueError("plain translation requires a STAGE_1 correlation.")
    if len(correlation.regions) != 1:
        raise ValueError("plain translation requires exactly one correlated region.")
    source = validate_plain_source(source_text)
    if glossary_matches is not None and not isinstance(
        glossary_matches,
        GlossarySelection,
    ):
        raise TypeError("glossary_matches must be GlossarySelection or None.")
    if context_selection is not None and not isinstance(
        context_selection,
        ContextSelection,
    ):
        raise TypeError("context_selection must be ContextSelection or None.")
    if generation_options is not None and not isinstance(
        generation_options,
        ChatGenerationOptions,
    ):
        raise TypeError("generation_options must be ChatGenerationOptions or None.")
    if (
        context_selection is not None
        and context_selection.session_id != correlation.session_id
    ):
        raise ValueError("context and correlation must belong to the same session.")
    if (
        glossary_matches is not None
        and context_selection is not None
        and glossary_matches.profile_id != context_selection.profile_id
    ):
        raise ValueError("glossary and context must belong to the same profile.")
    glossary_block = (
        "" if glossary_matches is None else render_glossary_block(glossary_matches)
    )
    context_block = (
        "" if context_selection is None else render_context_block(context_selection)
    )
    system_message = PLAIN_TRANSLATION_SYSTEM_MESSAGE
    if glossary_block:
        system_message = f"{system_message}\n\n{glossary_block}"
    if context_block:
        system_message = f"{system_message}\n\n{context_block}"
    glossary_provenance = None
    if glossary_matches is not None:
        glossary_provenance = GlossaryRequestProvenance(
            glossary_id=glossary_matches.glossary_id,
            profile_id=glossary_matches.profile_id,
            glossary_version=glossary_matches.version,
            normalization_version=glossary_matches.normalization_version,
            selection_fingerprint=glossary_matches.fingerprint,
            truncated=glossary_matches.truncated,
        )
    context_provenance = None
    if context_selection is not None:
        context_provenance = ContextRequestProvenance(
            profile_id=context_selection.profile_id,
            session_id=context_selection.session_id,
            policy_version=context_selection.policy_version,
            context_hash=context_selection.context_hash,
            selected_sentence_count=context_selection.selected_sentence_count,
            estimated_tokens=context_selection.estimated_tokens,
            generation=context_selection.generation,
            reset_reason=context_selection.reset_reason,
        )
    return ChatCompletionRequest(
        correlation=correlation,
        messages=(
            ChatMessage(ChatRole.SYSTEM, system_message),
            ChatMessage(ChatRole.USER, source),
        ),
        json_schema=None,
        generation_options=generation_options or _FAST_PLAIN_GENERATION_OPTIONS,
        glossary_provenance=glossary_provenance,
        context_provenance=context_provenance,
    )


def _is_cancelled(callback: Callable[[], bool]) -> bool:
    value = callback()
    if not isinstance(value, bool):
        raise TypeError("is_cancelled must return a boolean.")
    return value


class TranslatePlain:
    """Stream one source sentence, validate it, then attach app correlation."""

    def __init__(
        self,
        provider: StreamingChatProvider,
        *,
        perf_counter_ns: Clock = perf_counter_ns,
        generation_options: ChatGenerationOptions | None = None,
    ) -> None:
        self._provider = provider
        if not callable(perf_counter_ns):
            raise TypeError("perf_counter_ns must be callable.")
        self._perf_counter_ns = perf_counter_ns
        if generation_options is not None and not isinstance(
            generation_options,
            ChatGenerationOptions,
        ):
            raise TypeError("generation_options must be ChatGenerationOptions or None.")
        self._generation_options = generation_options

    def execute(
        self,
        correlation: TranslationCorrelation,
        source_text: str,
        *,
        is_cancelled: Callable[[], bool],
        glossary_matches: GlossarySelection | None = None,
        context_selection: ContextSelection | None = None,
        preview_sink: PlainTranslationPreviewSink | None = None,
    ) -> PlainTranslationResult:
        if not callable(is_cancelled):
            raise TypeError("is_cancelled must be callable.")
        if preview_sink is not None and (
            not callable(getattr(preview_sink, "update", None))
            or not callable(getattr(preview_sink, "clear", None))
        ):
            raise TypeError("preview_sink must provide callable update and clear methods.")

        execute_started_ns = self._perf_counter_ns()
        completed = False
        try:
            request = build_plain_translation_request(
                correlation,
                source_text,
                glossary_matches=glossary_matches,
                context_selection=context_selection,
                generation_options=self._generation_options,
            )
            if _is_cancelled(is_cancelled):
                raise PlainTranslationCancelled("plain translation was cancelled")

            pieces: list[str] = []
            output_chars = 0
            first_delta_ns: int | None = None
            first_preview_ns: int | None = None
            stream_started_ns = self._perf_counter_ns()
            iterator = self._provider.stream(request, is_cancelled=is_cancelled)
            try:
                for delta in iterator:
                    if _is_cancelled(is_cancelled):
                        raise PlainTranslationCancelled(
                            "plain translation was cancelled"
                        )
                    if not isinstance(delta, TextDelta):
                        raise TypeError("provider returned a non-delta value.")
                    if delta.correlation != correlation:
                        raise StreamCorrelationError(
                            "plain translation delta correlation does not match the request"
                        )
                    if first_delta_ns is None:
                        first_delta_ns = self._perf_counter_ns()
                    output_chars += len(delta.text)
                    if output_chars > PLAIN_TRANSLATION_MAX_CHARS:
                        raise PlainTranslationValidationError(
                            "plain translation exceeds the size limit"
                        )
                    pieces.append(delta.text)
                    if preview_sink is not None:
                        preview_sink.update(
                            PlainTranslationPreview(
                                correlation=correlation,
                                translation="".join(pieces),
                                first_delta_ms=(
                                    first_delta_ns - stream_started_ns
                                )
                                / 1_000_000,
                            )
                        )
                        if first_preview_ns is None:
                            first_preview_ns = self._perf_counter_ns()
            finally:
                close = getattr(iterator, "close", None)
                if callable(close):
                    with suppress(Exception):
                        close()

            stream_finished_ns = self._perf_counter_ns()
            if _is_cancelled(is_cancelled):
                raise PlainTranslationCancelled("plain translation was cancelled")
            translation = validate_plain_translation(source_text, "".join(pieces))
            finished_ns = self._perf_counter_ns()
            if first_delta_ns is None:
                raise AssertionError(
                    "validated plain translation did not contain a stream delta"
                )
            timings = PlainTranslationTimings(
                first_delta_ms=(first_delta_ns - stream_started_ns) / 1_000_000,
                first_preview_ms=(
                    None
                    if first_preview_ns is None
                    else (first_preview_ns - stream_started_ns) / 1_000_000
                ),
                stream_ms=(stream_finished_ns - stream_started_ns) / 1_000_000,
                validation_ms=(finished_ns - stream_finished_ns) / 1_000_000,
                total_ms=(finished_ns - execute_started_ns) / 1_000_000,
            )
            completed = True
            return PlainTranslationResult(correlation, translation, timings)
        finally:
            if not completed and preview_sink is not None:
                with suppress(Exception):
                    preview_sink.clear(correlation)


__all__ = [
    "PLAIN_TRANSLATION_SYSTEM_MESSAGE",
    "PlainTranslationCancelled",
    "TranslatePlain",
    "build_plain_translation_request",
]
