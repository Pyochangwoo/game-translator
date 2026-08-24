from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, replace

from game_translator.application.ports.translation import (
    ChatCompletionRequest,
    ChatMessage,
    ChatRole,
)
from game_translator.application.translation_validation import (
    Stage1RegionInput,
    Stage1ValidationContext,
    Stage2ValidationContext,
)
from game_translator.application.use_cases.translate_structured import (
    TranslateStructured,
    TranslationExecutionStatus,
)
from game_translator.domain.translation import (
    RegionSentenceCorrelation,
    TextDelta,
    TranslationCorrelation,
    TranslationStage,
)
from game_translator.infrastructure.ai.structured_codec import (
    PydanticStructuredOutputCodec,
)

_INVALID_OUTPUT = '{"unexpected":true}'


@dataclass(frozen=True, slots=True)
class Phase5ReplaySummary:
    classification: str
    model_inference: bool
    phase_5_actual_model_gate: str
    case_count: int
    stage1_first_pass_successes: int
    stage2_first_pass_successes: int
    stage1_repair_successes: int
    stage2_repair_successes: int
    stage1_final_invalid: int
    stage2_final_invalid: int
    invalid_overlay_commits: int
    invalid_database_commits: int
    gate_eligible: bool
    phase_gate_passed: bool | None


class _ScriptedProvider:
    def __init__(self, outputs: tuple[str, ...]) -> None:
        self._outputs = outputs
        self.request_count = 0

    def stream(
        self,
        request: ChatCompletionRequest,
        *,
        is_cancelled: Callable[[], bool],
    ) -> Iterator[TextDelta]:
        if is_cancelled():
            return
        output = self._outputs[request.repair_attempt]
        self.request_count += 1
        split_at = max(1, len(output) // 3)
        for offset in range(0, len(output), split_at):
            if is_cancelled():
                return
            yield TextDelta(request.correlation, output[offset : offset + split_at])


class _RepairFactory:
    def build(
        self,
        original: ChatCompletionRequest,
        *,
        invalid_output: str,
        validation_errors: tuple[str, ...],
    ) -> ChatCompletionRequest:
        del invalid_output, validation_errors
        return replace(
            original,
            messages=(
                *original.messages,
                ChatMessage(
                    ChatRole.USER,
                    "Try once more. Follow the supplied output constraints exactly and "
                    "return no markdown or commentary.",
                ),
            ),
            repair_attempt=1,
        )


class _CommitSink:
    def __init__(self) -> None:
        self.count = 0

    def commit(self, correlation: TranslationCorrelation, result: object) -> None:
        del correlation, result
        self.count += 1


def _mapping(value: object, name: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be an object")
    return value


def _list(value: object, name: str) -> list[object]:
    if not isinstance(value, list):
        raise ValueError(f"{name} must be an array")
    return value


def _text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be non-empty text")
    return value


def _proper_nouns(case: Mapping[str, object]) -> tuple[str, ...]:
    result: list[str] = []
    for value in _list(case.get("glossary", []), "case.glossary"):
        if isinstance(value, str):
            result.append(_text(value, "glossary entry"))
            continue
        entry = _mapping(value, "glossary entry")
        entry_type = entry.get("entry_type", entry.get("type"))
        if entry_type not in {"PROPER_NOUN", "CHARACTER", "LOCATION"}:
            continue
        term = entry.get("source")
        result.append(_text(term, "glossary proper noun"))
    return tuple(result)


def _payloads(case: Mapping[str, object]) -> tuple[str, str, tuple[str, ...]]:
    case_id = _text(case.get("case_id"), "case_id")
    items = _list(case.get("stage1_items"), f"{case_id}.stage1_items")
    item_ids = tuple(
        _text(_mapping(item, "stage1 item").get("item_id"), "stage1 item_id")
        for item in items
    )
    translations = _list(
        case.get("accepted_translations"),
        f"{case_id}.accepted_translations",
    )
    stage2 = _mapping(case.get("stage2"), f"{case_id}.stage2")
    stage1_payload = {
        "regions": [
            {
                "translation": _text(translations[0], "accepted translation"),
                "items": items,
            }
        ]
    }
    stage2_payload = {"details": _list(stage2.get("details"), "stage2.details")}
    return (
        json.dumps(stage1_payload, ensure_ascii=False, separators=(",", ":")),
        json.dumps(stage2_payload, ensure_ascii=False, separators=(",", ":")),
        item_ids,
    )


def _correlation(
    case_id: str,
    stage: TranslationStage,
    item_ids: tuple[str, ...],
    mode: str,
) -> TranslationCorrelation:
    return TranslationCorrelation(
        request_id=f"{case_id}-{stage.value.lower()}-{mode}",
        capture_group_id=f"capture-{case_id}",
        session_id="synthetic-phase5-replay",
        stage=stage,
        regions=(RegionSentenceCorrelation(case_id, f"sentence-{case_id}", item_ids),),
    )


def _request(
    correlation: TranslationCorrelation,
    schema: Mapping[str, object],
) -> ChatCompletionRequest:
    return ChatCompletionRequest(
        correlation=correlation,
        messages=(ChatMessage(ChatRole.USER, "Synthetic non-Gate fixture replay."),),
        json_schema=schema,
    )


def _execute(
    request: ChatCompletionRequest,
    context: Stage1ValidationContext | Stage2ValidationContext,
    codec: PydanticStructuredOutputCodec,
    outputs: tuple[str, ...],
) -> tuple[TranslationExecutionStatus, object | None, int, int]:
    provider = _ScriptedProvider(outputs)
    overlay = _CommitSink()
    database = _CommitSink()
    execution = TranslateStructured(
        provider,
        codec,
        _RepairFactory(),
        overlay_sink=overlay,
        database_sink=database,
    ).execute(request, context)
    return execution.status, execution.result, overlay.count, database.count


def replay_phase5_dialogues(
    fixture: Mapping[str, object],
    *,
    codec: PydanticStructuredOutputCodec | None = None,
) -> Phase5ReplaySummary:
    if not isinstance(fixture, Mapping):
        raise TypeError("fixture must be a mapping")
    cases = _list(fixture.get("cases"), "fixture.cases")
    codec = codec or PydanticStructuredOutputCodec()
    stage1_schema = codec.stage1_json_schema()
    stage2_schema = codec.stage2_json_schema()
    counts = {
        "stage1_first": 0,
        "stage2_first": 0,
        "stage1_repair": 0,
        "stage2_repair": 0,
        "stage1_invalid": 0,
        "stage2_invalid": 0,
        "invalid_overlay": 0,
        "invalid_database": 0,
    }

    for raw_case in cases:
        case = _mapping(raw_case, "fixture case")
        case_id = _text(case.get("case_id"), "case_id")
        source_text = _text(case.get("source_text"), f"{case_id}.source_text")
        proper_nouns = _proper_nouns(case)
        stage1_json, stage2_json, item_ids = _payloads(case)

        stage1_results: dict[str, object] = {}
        for mode, outputs, success_key in (
            ("first", (stage1_json,), "stage1_first"),
            ("repair", (_INVALID_OUTPUT, stage1_json), "stage1_repair"),
            ("invalid", (_INVALID_OUTPUT, _INVALID_OUTPUT), "stage1_invalid"),
        ):
            correlation = _correlation(case_id, TranslationStage.STAGE_1, item_ids, mode)
            context = Stage1ValidationContext(
                correlation,
                (Stage1RegionInput(case_id, source_text),),
                proper_nouns,
            )
            status, result, overlay_count, database_count = _execute(
                _request(correlation, stage1_schema),
                context,
                codec,
                outputs,
            )
            if mode == "invalid":
                if status is not TranslationExecutionStatus.INVALID:
                    raise AssertionError(f"{case_id} Stage 1 invalid replay did not fail")
                counts["stage1_invalid"] += 1
                counts["invalid_overlay"] += overlay_count
                counts["invalid_database"] += database_count
            else:
                if status is not TranslationExecutionStatus.COMMITTED or result is None:
                    raise AssertionError(f"{case_id} Stage 1 {mode} replay failed")
                counts[success_key] += 1
                stage1_results[mode] = result

        stage1_result = stage1_results["first"]
        stage1_correlation = _correlation(
            case_id,
            TranslationStage.STAGE_1,
            item_ids,
            "first",
        )
        for mode, outputs, success_key in (
            ("first", (stage2_json,), "stage2_first"),
            ("repair", (_INVALID_OUTPUT, stage2_json), "stage2_repair"),
            ("invalid", (_INVALID_OUTPUT, _INVALID_OUTPUT), "stage2_invalid"),
        ):
            correlation = _correlation(case_id, TranslationStage.STAGE_2, item_ids, mode)
            context = Stage2ValidationContext(
                correlation,
                stage1_correlation,
                stage1_result,  # type: ignore[arg-type]
                proper_nouns,
            )
            status, result, overlay_count, database_count = _execute(
                _request(correlation, stage2_schema),
                context,
                codec,
                outputs,
            )
            if mode == "invalid":
                if status is not TranslationExecutionStatus.INVALID:
                    raise AssertionError(f"{case_id} Stage 2 invalid replay did not fail")
                counts["stage2_invalid"] += 1
                counts["invalid_overlay"] += overlay_count
                counts["invalid_database"] += database_count
            else:
                if status is not TranslationExecutionStatus.COMMITTED or result is None:
                    raise AssertionError(f"{case_id} Stage 2 {mode} replay failed")
                counts[success_key] += 1

    return Phase5ReplaySummary(
        classification="SYNTHETIC_NON_GATE",
        model_inference=False,
        phase_5_actual_model_gate="NOT_EVALUATED",
        case_count=len(cases),
        stage1_first_pass_successes=counts["stage1_first"],
        stage2_first_pass_successes=counts["stage2_first"],
        stage1_repair_successes=counts["stage1_repair"],
        stage2_repair_successes=counts["stage2_repair"],
        stage1_final_invalid=counts["stage1_invalid"],
        stage2_final_invalid=counts["stage2_invalid"],
        invalid_overlay_commits=counts["invalid_overlay"],
        invalid_database_commits=counts["invalid_database"],
        gate_eligible=False,
        phase_gate_passed=None,
    )


__all__ = ["Phase5ReplaySummary", "replay_phase5_dialogues"]
