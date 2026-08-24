from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from threading import RLock

from game_translator.application.ports.translation import (
    ChatCompletionRequest,
    GuardedCommitOutcome,
    RepairRequestFactory,
    StreamingChatProvider,
    StructuredOutputCodec,
    TranslationCommitOutcome,
    TranslationCommitSink,
    TranslationDatabaseSink,
    TranslationExecutionGuard,
    TranslationOverlaySink,
    TranslationPreviewSink,
)
from game_translator.application.translation_validation import (
    Stage1ValidationContext,
    Stage2ValidationContext,
    TranslationValidationError,
    validate_stage1,
    validate_stage2,
)
from game_translator.domain.translation import (
    StreamCorrelationError,
    StructuredOutputError,
    TextDelta,
    TranslationCorrelation,
    TranslationResult,
    TranslationStage,
)


class TranslationExecutionStatus(StrEnum):
    COMMITTED = "COMMITTED"
    DATABASE_ONLY = "DATABASE_ONLY"
    CANCELLED = "CANCELLED"
    STALE = "STALE"
    INVALID = "INVALID"
    CORRELATION_ERROR = "CORRELATION_ERROR"
    PROVIDER_ERROR = "PROVIDER_ERROR"
    COMMIT_FAILED = "COMMIT_FAILED"


@dataclass(frozen=True, slots=True)
class TranslationExecutionResult:
    status: TranslationExecutionStatus
    result: TranslationResult | None
    attempts: int
    preview_update_count: int
    error: str | None = None


def _guarded_commit_outcome(
    outcome: TranslationCommitOutcome,
) -> GuardedCommitOutcome:
    if not isinstance(outcome, TranslationCommitOutcome):
        raise TypeError("commit sink returned an invalid outcome.")
    return {
        TranslationCommitOutcome.COMMITTED: GuardedCommitOutcome.COMMITTED,
        TranslationCommitOutcome.DATABASE_ONLY: GuardedCommitOutcome.DATABASE_ONLY,
        TranslationCommitOutcome.FAILED: GuardedCommitOutcome.COMMIT_FAILED,
    }[outcome]


class _AlwaysActiveGuard:
    def __init__(self) -> None:
        self._lock = RLock()

    def is_cancelled(self, correlation: TranslationCorrelation) -> bool:
        del correlation
        return False

    def is_stage1_current(self, correlation: TranslationCorrelation) -> bool:
        del correlation
        return True

    def is_stage2_correlation_valid(
        self,
        correlation: TranslationCorrelation,
    ) -> bool:
        del correlation
        return True

    def is_overlay_current(self, correlation: TranslationCorrelation) -> bool:
        del correlation
        return True

    def commit_if_current(
        self,
        correlation: TranslationCorrelation,
        commit: Callable[[bool], TranslationCommitOutcome],
    ) -> GuardedCommitOutcome:
        if not callable(commit):
            raise TypeError("commit must be callable.")
        with self._lock:
            outcome = commit(True)
        del correlation
        return _guarded_commit_outcome(outcome)


class _NoopPreviewSink:
    def update(
        self,
        correlation: TranslationCorrelation,
        text: str,
        *,
        repair_attempt: int,
    ) -> None:
        del correlation, text, repair_attempt

    def clear(self, correlation: TranslationCorrelation) -> None:
        del correlation


class _NoopCommitSink:
    def commit(
        self,
        correlation: TranslationCorrelation,
        result: TranslationResult,
    ) -> None:
        del correlation, result



class OrderedTranslationCommitSink:
    """Persist first, then optionally publish; never roll durable state back."""

    def __init__(
        self,
        database_sink: TranslationDatabaseSink,
        overlay_sink: TranslationOverlaySink,
    ) -> None:
        self._database_sink = database_sink
        self._overlay_sink = overlay_sink

    def commit(
        self,
        correlation: TranslationCorrelation,
        result: TranslationResult,
        *,
        overlay_allowed: bool,
    ) -> TranslationCommitOutcome:
        try:
            self._database_sink.commit(correlation, result)
        except Exception:
            return TranslationCommitOutcome.FAILED
        if not overlay_allowed:
            return TranslationCommitOutcome.DATABASE_ONLY
        try:
            self._overlay_sink.commit(correlation, result)
        except Exception:
            return TranslationCommitOutcome.DATABASE_ONLY
        return TranslationCommitOutcome.COMMITTED


class TranslateStructured:
    """Coordinate correlated streaming, validation, one repair, and final commits."""

    def __init__(
        self,
        provider: StreamingChatProvider,
        codec: StructuredOutputCodec,
        repair_factory: RepairRequestFactory,
        *,
        preview_sink: TranslationPreviewSink | None = None,
        commit_sink: TranslationCommitSink | None = None,
        overlay_sink: TranslationOverlaySink | None = None,
        database_sink: TranslationDatabaseSink | None = None,
        guard: TranslationExecutionGuard | None = None,
    ) -> None:
        self._provider = provider
        self._codec = codec
        self._repair_factory = repair_factory
        self._preview_sink = (
            _NoopPreviewSink() if preview_sink is None else preview_sink
        )
        if commit_sink is not None and (
            overlay_sink is not None or database_sink is not None
        ):
            raise ValueError(
                "commit_sink cannot be combined with overlay_sink or database_sink."
            )
        if commit_sink is None:
            resolved_overlay = _NoopCommitSink() if overlay_sink is None else overlay_sink
            resolved_database = (
                _NoopCommitSink() if database_sink is None else database_sink
            )
            commit_sink = OrderedTranslationCommitSink(
                resolved_database,
                resolved_overlay,
            )
        self._commit_sink = commit_sink
        self._guard = _AlwaysActiveGuard() if guard is None else guard

    def execute(
        self,
        request: ChatCompletionRequest,
        context: Stage1ValidationContext | Stage2ValidationContext,
    ) -> TranslationExecutionResult:
        if not isinstance(request, ChatCompletionRequest):
            raise TypeError("request must be ChatCompletionRequest.")
        if request.repair_attempt != 0:
            raise ValueError("the initial request must have repair_attempt=0.")
        self._validate_context(request, context)

        correlation = request.correlation
        discard_status = self._discard_status(correlation)
        if discard_status is not None:
            self._preview_sink.clear(correlation)
            return TranslationExecutionResult(discard_status, None, 0, 0)

        current_request = request
        preview_update_count = 0
        for attempt_index in range(2):
            raw_output = ""
            discard_status = self._discard_status(correlation)
            if discard_status is not None:
                self._preview_sink.clear(correlation)
                return TranslationExecutionResult(
                    discard_status,
                    None,
                    attempt_index,
                    preview_update_count,
                )
            try:
                raw_output, updates = self._collect_stream(current_request)
                preview_update_count += updates
                discard_status = self._discard_status(correlation)
                if discard_status is not None:
                    self._preview_sink.clear(correlation)
                    return TranslationExecutionResult(
                        discard_status,
                        None,
                        attempt_index + 1,
                        preview_update_count,
                    )
                result = self._parse_and_validate(raw_output, context)
                discard_status = self._discard_status(correlation)
                if discard_status is not None:
                    self._preview_sink.clear(correlation)
                    return TranslationExecutionResult(
                        discard_status,
                        None,
                        attempt_index + 1,
                        preview_update_count,
                    )
            except _DiscardedStream as discarded:
                preview_update_count += discarded.update_count
                self._preview_sink.clear(correlation)
                return TranslationExecutionResult(
                    discarded.status,
                    None,
                    attempt_index + 1,
                    preview_update_count,
                )
            except StreamCorrelationError as error:
                preview_update_count += getattr(error, "update_count", 0)
                self._preview_sink.clear(correlation)
                return TranslationExecutionResult(
                    TranslationExecutionStatus.CORRELATION_ERROR,
                    None,
                    attempt_index + 1,
                    preview_update_count,
                    str(error),
                )
            except (StructuredOutputError, TranslationValidationError) as error:
                self._preview_sink.clear(correlation)
                validation_errors = (
                    error.issues
                    if isinstance(error, TranslationValidationError)
                    else (str(error),)
                )
                if attempt_index == 1:
                    return TranslationExecutionResult(
                        TranslationExecutionStatus.INVALID,
                        None,
                        2,
                        preview_update_count,
                        "; ".join(validation_errors),
                    )
                discard_status = self._discard_status(correlation)
                if discard_status is not None:
                    return TranslationExecutionResult(
                        discard_status,
                        None,
                        1,
                        preview_update_count,
                    )
                try:
                    repair_request = self._repair_factory.build(
                        request,
                        invalid_output=raw_output,
                        validation_errors=validation_errors,
                    )
                    self._validate_repair_request(request, repair_request)
                except Exception as repair_error:
                    return TranslationExecutionResult(
                        TranslationExecutionStatus.PROVIDER_ERROR,
                        None,
                        1,
                        preview_update_count,
                        f"repair request failed: {type(repair_error).__name__}",
                    )
                current_request = repair_request
                continue
            except Exception as error:
                self._preview_sink.clear(correlation)
                discard_status = self._discard_status(correlation)
                if discard_status is not None:
                    return TranslationExecutionResult(
                        discard_status,
                        None,
                        attempt_index + 1,
                        preview_update_count,
                    )
                return TranslationExecutionResult(
                    TranslationExecutionStatus.PROVIDER_ERROR,
                    None,
                    attempt_index + 1,
                    preview_update_count,
                    f"provider stream failed: {type(error).__name__}",
                )

            try:
                self._preview_sink.clear(correlation)
            except Exception:
                return TranslationExecutionResult(
                    TranslationExecutionStatus.COMMIT_FAILED,
                    None,
                    attempt_index + 1,
                    preview_update_count,
                    "temporary preview cleanup failed",
                )
            try:
                commit_outcome = self._guard.commit_if_current(
                    correlation,
                    lambda allow_overlay, validated_result=result: self._commit_sink.commit(
                        correlation,
                        validated_result,
                        overlay_allowed=allow_overlay,
                    ),
                )
                if not isinstance(commit_outcome, GuardedCommitOutcome):
                    raise TypeError("commit boundary returned an invalid outcome.")
            except Exception:
                return TranslationExecutionResult(
                    TranslationExecutionStatus.COMMIT_FAILED,
                    None,
                    attempt_index + 1,
                    preview_update_count,
                    "translation commit boundary failed",
                )
            if commit_outcome is GuardedCommitOutcome.CANCELLED:
                return TranslationExecutionResult(
                    TranslationExecutionStatus.CANCELLED,
                    None,
                    attempt_index + 1,
                    preview_update_count,
                )
            if commit_outcome is GuardedCommitOutcome.STALE:
                return TranslationExecutionResult(
                    TranslationExecutionStatus.STALE,
                    None,
                    attempt_index + 1,
                    preview_update_count,
                )
            if commit_outcome is GuardedCommitOutcome.DATABASE_ONLY:
                return TranslationExecutionResult(
                    TranslationExecutionStatus.DATABASE_ONLY,
                    result,
                    attempt_index + 1,
                    preview_update_count,
                )
            if commit_outcome is GuardedCommitOutcome.COMMIT_FAILED:
                return TranslationExecutionResult(
                    TranslationExecutionStatus.COMMIT_FAILED,
                    None,
                    attempt_index + 1,
                    preview_update_count,
                    "translation commit failed",
                )
            return TranslationExecutionResult(
                TranslationExecutionStatus.COMMITTED,
                result,
                attempt_index + 1,
                preview_update_count,
            )

        raise AssertionError("translation attempt loop exited unexpectedly")

    def _collect_stream(
        self,
        request: ChatCompletionRequest,
    ) -> tuple[str, int]:
        correlation = request.correlation
        pieces: list[str] = []
        update_count = 0
        stream = self._provider.stream(
            request,
            is_cancelled=lambda: self._discard_status(correlation) is not None,
        )
        for delta in stream:
            discard_status = self._discard_status(correlation)
            if discard_status is not None:
                raise _DiscardedStream(discard_status, update_count)
            if not isinstance(delta, TextDelta):
                raise TypeError("stream provider must yield TextDelta values.")
            if delta.correlation != correlation:
                raise _StreamCorrelationFailure(
                    "stream delta correlation does not match the active request",
                    update_count,
                )
            pieces.append(delta.text)
            update_count += 1
            self._preview_sink.update(
                correlation,
                "".join(pieces),
                repair_attempt=request.repair_attempt,
            )
        discard_status = self._discard_status(correlation)
        if discard_status is not None:
            raise _DiscardedStream(discard_status, update_count)
        if not pieces:
            raise StructuredOutputError("stream produced no text content")
        return "".join(pieces), update_count

    def _parse_and_validate(
        self,
        raw_output: str,
        context: Stage1ValidationContext | Stage2ValidationContext,
    ) -> TranslationResult:
        if isinstance(context, Stage1ValidationContext):
            result = self._codec.parse_stage1(
                raw_output,
                region_ids=tuple(
                    region.region_id for region in context.correlation.regions
                ),
            )
            validate_stage1(result, context)
            return result
        result = self._codec.parse_stage2(raw_output)
        validate_stage2(result, context)
        return result

    def _discard_status(
        self,
        correlation: TranslationCorrelation,
    ) -> TranslationExecutionStatus | None:
        if self._guard.is_cancelled(correlation):
            return TranslationExecutionStatus.CANCELLED
        if (
            correlation.stage is TranslationStage.STAGE_1
            and not self._guard.is_stage1_current(correlation)
        ):
            return TranslationExecutionStatus.STALE
        if (
            correlation.stage is TranslationStage.STAGE_2
            and not self._guard.is_stage2_correlation_valid(correlation)
        ):
            return TranslationExecutionStatus.STALE
        return None

    @staticmethod
    def _validate_context(
        request: ChatCompletionRequest,
        context: Stage1ValidationContext | Stage2ValidationContext,
    ) -> None:
        if request.correlation.stage is TranslationStage.STAGE_1:
            if not isinstance(context, Stage1ValidationContext):
                raise TypeError("STAGE_1 requires Stage1ValidationContext.")
        elif not isinstance(context, Stage2ValidationContext):
            raise TypeError("STAGE_2 requires Stage2ValidationContext.")
        if request.correlation != context.correlation:
            raise ValueError("request and validation context correlations must match.")

    @staticmethod
    def _validate_repair_request(
        original: ChatCompletionRequest,
        repair: object,
    ) -> None:
        if not isinstance(repair, ChatCompletionRequest):
            raise TypeError("repair factory must return ChatCompletionRequest.")
        if repair.correlation != original.correlation:
            raise ValueError("repair request must preserve the original correlation.")
        if repair.repair_attempt != 1:
            raise ValueError("repair request must have repair_attempt=1.")
        if repair.generation_options != original.generation_options:
            raise ValueError(
                "repair request must preserve the original generation options."
            )


class _DiscardedStream(Exception):
    def __init__(
        self,
        status: TranslationExecutionStatus,
        update_count: int,
    ) -> None:
        self.status = status
        self.update_count = update_count
        super().__init__(status.value)


class _StreamCorrelationFailure(StreamCorrelationError):
    def __init__(self, message: str, update_count: int) -> None:
        self.update_count = update_count
        super().__init__(message)


__all__ = [
    "OrderedTranslationCommitSink",
    "TranslateStructured",
    "TranslationExecutionResult",
    "TranslationExecutionStatus",
]
