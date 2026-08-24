from __future__ import annotations

import math
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from typing import Protocol

from game_translator.application.ports.translation import (
    ChatCompletionRequest,
    ChatMessage,
    ChatRole,
    StreamingChatProvider,
)
from game_translator.application.translation_validation import (
    Stage1RegionInput,
    Stage1ValidationContext,
    Stage2ValidationContext,
)
from game_translator.application.use_cases.probe_ai_connection import (
    make_transport_compatible_json_schema,
)
from game_translator.application.use_cases.translate_structured import (
    TranslateStructured,
    TranslationExecutionResult,
    TranslationExecutionStatus,
)
from game_translator.domain.translation import (
    RegionSentenceCorrelation,
    Stage1Result,
    TranslationCorrelation,
    TranslationResult,
    TranslationStage,
)
from game_translator.infrastructure.ai.structured_codec import (
    PydanticStructuredOutputCodec,
)

_SUCCESS_STATUSES = frozenset(
    {
        TranslationExecutionStatus.COMMITTED.value,
        TranslationExecutionStatus.DATABASE_ONLY.value,
    }
)
_SKIPPED_STAGE_2 = "SKIPPED_STAGE1_FAILED"
_MODEL_REGION_ID = "r1"


@dataclass(frozen=True, slots=True)
class StageRunEvidence:
    status: str
    attempts: int
    first_delta_ms: float | None
    total_ms: float

    def to_report(self) -> dict[str, object]:
        return {
            "status": self.status,
            "attempts": self.attempts,
            "first_delta_ms": (
                None if self.first_delta_ms is None else round(self.first_delta_ms, 3)
            ),
            "total_ms": round(self.total_ms, 3),
        }


@dataclass(frozen=True, slots=True)
class CaseRunEvidence:
    case_id: str
    stage1: StageRunEvidence
    stage2: StageRunEvidence

    def to_report(self) -> dict[str, object]:
        return {
            "case_id": self.case_id,
            "stage1": self.stage1.to_report(),
            "stage2": self.stage2.to_report(),
        }


@dataclass(frozen=True, slots=True)
class Phase5ActualEvaluation:
    cases: tuple[CaseRunEvidence, ...]
    invalid_overlay_commits: int
    invalid_database_commits: int

    def __post_init__(self) -> None:
        if not self.cases:
            raise ValueError("cases must not be empty.")
        case_ids = [case.case_id for case in self.cases]
        if len(case_ids) != len(set(case_ids)):
            raise ValueError("case IDs must be unique.")
        if self.invalid_overlay_commits < 0 or self.invalid_database_commits < 0:
            raise ValueError("invalid commit counts must be non-negative.")

    def aggregate(self) -> dict[str, object]:
        stage1 = _stage_aggregate(tuple(case.stage1 for case in self.cases))
        stage2 = _stage_aggregate(tuple(case.stage2 for case in self.cases))
        complete_first_pass = sum(
            case.stage1.status in _SUCCESS_STATUSES
            and case.stage1.attempts == 1
            and case.stage2.status in _SUCCESS_STATUSES
            and case.stage2.attempts == 1
            for case in self.cases
        )
        complete_after_repair = sum(
            case.stage1.status in _SUCCESS_STATUSES
            and case.stage2.status in _SUCCESS_STATUSES
            for case in self.cases
        )
        case_count = len(self.cases)
        threshold_eligible = case_count >= 100
        threshold_passed = (
            threshold_eligible
            and complete_first_pass / case_count >= 0.95
            and complete_after_repair / case_count >= 0.99
            and self.invalid_overlay_commits == 0
            and self.invalid_database_commits == 0
        )
        return {
            "case_count": case_count,
            "stage1": stage1,
            "stage2": stage2,
            "complete_case_first_pass_successes": complete_first_pass,
            "complete_case_after_repair_successes": complete_after_repair,
            "complete_case_first_pass_rate": round(complete_first_pass / case_count, 6),
            "complete_case_after_repair_rate": round(
                complete_after_repair / case_count,
                6,
            ),
            "invalid_overlay_commits": self.invalid_overlay_commits,
            "invalid_database_commits": self.invalid_database_commits,
            "synthetic_structured_threshold_eligible": threshold_eligible,
            "synthetic_structured_threshold_passed": (
                threshold_passed if threshold_eligible else None
            ),
        }


class _ProgressCallback(Protocol):
    def __call__(self, evidence: CaseRunEvidence, completed: int, total: int) -> None: ...


class _RepairFactory:
    def build(
        self,
        original: ChatCompletionRequest,
        *,
        invalid_output: str,
        validation_errors: tuple[str, ...],
    ) -> ChatCompletionRequest:
        del invalid_output, validation_errors
        repair_instruction = (
            "The previous response failed strict validation. Try once more. Follow the "
            "response schema exactly, preserve every schema-constrained value, keep all "
            "required entries unique, and return no markdown or commentary."
        )
        return replace(
            original,
            messages=(
                *original.messages,
                ChatMessage(ChatRole.USER, repair_instruction),
            ),
            repair_attempt=1,
        )


class _TimingPreviewSink:
    def __init__(self, *, started_at: float, monotonic: Callable[[], float]) -> None:
        self._started_at = started_at
        self._monotonic = monotonic
        self.first_delta_ms: float | None = None

    def update(
        self,
        correlation: TranslationCorrelation,
        text: str,
        *,
        repair_attempt: int,
    ) -> None:
        del correlation, text, repair_attempt
        if self.first_delta_ms is None:
            self.first_delta_ms = (self._monotonic() - self._started_at) * 1000.0

    def clear(self, correlation: TranslationCorrelation) -> None:
        del correlation


class _CommitSink:
    def __init__(self) -> None:
        self.count = 0

    def commit(
        self,
        correlation: TranslationCorrelation,
        result: TranslationResult,
    ) -> None:
        del correlation, result
        self.count += 1


schema_without_max_length = make_transport_compatible_json_schema


def _schema_object_at(root: dict[str, object], *path: str) -> dict[str, object]:
    current = root
    for key in path:
        child = current.get(key)
        if not isinstance(child, dict):
            joined_path = ".".join(path)
            raise ValueError(f"structured schema is missing object path {joined_path}.")
        current = child
    return current


def _stage1_case_schema(
    schema: Mapping[str, object],
    candidates: tuple[dict[str, str], ...],
) -> dict[str, object]:
    restricted = deepcopy(dict(schema))
    region_properties = _schema_object_at(
        restricted,
        "$defs",
        "_Stage1RegionModel",
        "properties",
    )
    items = _schema_object_at(region_properties, "items")
    items["minItems"] = len(candidates)
    items["maxItems"] = len(candidates)
    item_properties = _schema_object_at(
        restricted,
        "$defs",
        "_Stage1ItemModel",
        "properties",
    )
    _schema_object_at(item_properties, "item_id")["enum"] = [
        candidate["item_id"] for candidate in candidates
    ]
    _schema_object_at(item_properties, "kind")["enum"] = sorted(
        {candidate["kind"] for candidate in candidates}
    )
    _schema_object_at(item_properties, "surface_text")["enum"] = [
        candidate["surface_text"] for candidate in candidates
    ]
    item_template = _schema_object_at(
        restricted,
        "$defs",
        "_Stage1ItemModel",
    )
    locked_item_schemas: list[dict[str, object]] = []
    for candidate in candidates:
        locked_item = deepcopy(item_template)
        locked_properties = _schema_object_at(locked_item, "properties")
        _schema_object_at(locked_properties, "item_id")["enum"] = [
            candidate["item_id"]
        ]
        _schema_object_at(locked_properties, "kind")["enum"] = [candidate["kind"]]
        _schema_object_at(locked_properties, "surface_text")["enum"] = [
            candidate["surface_text"]
        ]
        locked_item_schemas.append(locked_item)
    items["items"] = {"oneOf": locked_item_schemas}
    regions = _schema_object_at(restricted, "properties", "regions")
    regions["minItems"] = 1
    regions["maxItems"] = 1
    return restricted


def _stage2_case_schema(
    schema: Mapping[str, object],
    stage1: Stage1Result,
) -> dict[str, object]:
    restricted = deepcopy(dict(schema))
    stage1_items = tuple(
        item for region in stage1.regions for item in region.items
    )
    detail_properties = _schema_object_at(
        restricted,
        "$defs",
        "_Stage2DetailModel",
        "properties",
    )
    _schema_object_at(detail_properties, "item_id")["enum"] = [
        item.item_id for item in stage1_items
    ]
    _schema_object_at(detail_properties, "surface_text")["enum"] = [
        item.surface_text for item in stage1_items
    ]
    details = _schema_object_at(restricted, "properties", "details")
    details["minItems"] = len(stage1_items)
    details["maxItems"] = len(stage1_items)
    detail_template = _schema_object_at(
        restricted,
        "$defs",
        "_Stage2DetailModel",
    )
    locked_detail_schemas: list[dict[str, object]] = []
    for item in stage1_items:
        locked_detail = deepcopy(detail_template)
        locked_properties = _schema_object_at(locked_detail, "properties")
        _schema_object_at(locked_properties, "item_id")["enum"] = [item.item_id]
        _schema_object_at(locked_properties, "surface_text")["enum"] = [
            item.surface_text
        ]
        related_items = _schema_object_at(locked_properties, "related_items")
        related_items["minItems"] = 0
        related_items["maxItems"] = 0
        locked_detail_schemas.append(locked_detail)
    details["items"] = {"oneOf": locked_detail_schemas}
    return restricted


def _mapping(value: object, field_name: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{field_name} must be an object.")
    return value


def _sequence(value: object, field_name: str) -> Sequence[object]:
    if not isinstance(value, list):
        raise ValueError(f"{field_name} must be an array.")
    return value


def _text(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be non-empty text.")
    return value


def _proper_nouns(case: Mapping[str, object]) -> tuple[str, ...]:
    result: list[str] = []
    for raw_entry in _sequence(case.get("glossary", []), "case.glossary"):
        if isinstance(raw_entry, str):
            result.append(_text(raw_entry, "glossary entry"))
            continue
        entry = _mapping(raw_entry, "glossary entry")
        entry_type = entry.get("entry_type", entry.get("type"))
        if entry_type not in {"PROPER_NOUN", "CHARACTER", "LOCATION"}:
            continue
        term = entry.get("source")
        result.append(_text(term, "glossary proper noun"))
    return tuple(result)


def _candidate_items(case: Mapping[str, object]) -> tuple[dict[str, str], ...]:
    case_id = _text(case.get("case_id"), "case_id")
    candidates: list[dict[str, str]] = []
    for index, raw_item in enumerate(
        _sequence(case.get("stage1_items"), f"{case_id}.stage1_items"),
        start=1,
    ):
        if index > 4:
            raise ValueError(f"{case_id}.stage1_items exceeds four candidates.")
        item = _mapping(raw_item, f"{case_id}.stage1_items[{index - 1}]")
        kind = _text(item.get("kind"), "candidate kind")
        if kind not in {"word", "expression"}:
            raise ValueError(f"{case_id} candidate kind is invalid.")
        candidates.append(
            {
                "item_id": f"i{index}",
                "kind": kind,
                "surface_text": _text(item.get("surface_text"), "candidate surface_text"),
            }
        )
    if not candidates:
        raise ValueError(f"{case_id} must provide at least one Stage 1 candidate.")
    return tuple(candidates)


def _case_correlation(
    *,
    case_index: int,
    stage: TranslationStage,
    item_ids: tuple[str, ...],
) -> TranslationCorrelation:
    stage_token = "s1" if stage is TranslationStage.STAGE_1 else "s2"
    return TranslationCorrelation(
        request_id=f"actual-{case_index:03d}-{stage_token}",
        capture_group_id=f"actual-capture-{case_index:03d}",
        session_id="phase5-eeve-actual-synthetic",
        stage=stage,
        regions=(
            RegionSentenceCorrelation(
                _MODEL_REGION_ID,
                f"actual-sentence-{case_index:03d}",
                item_ids,
            ),
        ),
    )


def _stage1_request_and_context(
    case: Mapping[str, object],
    *,
    case_index: int,
    schema: Mapping[str, object],
) -> tuple[ChatCompletionRequest, Stage1ValidationContext]:
    case_id = _text(case.get("case_id"), "case_id")
    source_text = _text(case.get("source_text"), f"{case_id}.source_text")
    candidates = _candidate_items(case)
    item_ids = tuple(candidate["item_id"] for candidate in candidates)
    correlation = _case_correlation(
        case_index=case_index,
        stage=TranslationStage.STAGE_1,
        item_ids=item_ids,
    )
    previous_context = [
        _text(value, f"{case_id}.previous_context")
        for value in _sequence(case.get("previous_context", []), "previous_context")
    ]
    system_prompt = (
        "You produce Stage 1 data for an English game-learning overlay. Return only one "
        "strict JSON object matching the supplied schema. Translate the source naturally "
        "into Korean. The response schema owns all internal identifiers. Return every "
        "listed English learning span exactly once and in the listed order. Copy each "
        "English span and its kind byte-for-byte; never translate, inflect, quote, or alter "
        "them. Translate only the sentence and short meanings. Do not add candidates, "
        "examples, explanations, markdown, or commentary."
    )
    context_lines = "\n".join(f"- {value}" for value in previous_context) or "- none"
    candidate_lines = "\n".join(
        f'{index}. {candidate["surface_text"]} ({candidate["kind"]})'
        for index, candidate in enumerate(candidates, start=1)
    )
    user_prompt = (
        f"Source text:\n{source_text}\n\n"
        f"Previous context:\n{context_lines}\n\n"
        f"English learning spans to copy exactly:\n{candidate_lines}\n\n"
        "Requirements:\n"
        "- Return exactly one translated region.\n"
        "- Return every listed span exactly once and in order.\n"
        "- Write Korean only for the sentence translation and short meanings."
    )
    return (
        ChatCompletionRequest(
            correlation=correlation,
            messages=(
                ChatMessage(ChatRole.SYSTEM, system_prompt),
                ChatMessage(ChatRole.USER, user_prompt),
            ),
            json_schema=_stage1_case_schema(schema, candidates),
        ),
        Stage1ValidationContext(
            correlation,
            (
                Stage1RegionInput(
                    _MODEL_REGION_ID,
                    source_text,
                    item_limit=len(candidates),
                ),
            ),
            _proper_nouns(case),
        ),
    )


def _stage2_request_and_context(
    case: Mapping[str, object],
    *,
    case_index: int,
    stage1_correlation: TranslationCorrelation,
    stage1: Stage1Result,
    schema: Mapping[str, object],
) -> tuple[ChatCompletionRequest, Stage2ValidationContext]:
    case_id = _text(case.get("case_id"), "case_id")
    item_ids = tuple(item.item_id for region in stage1.regions for item in region.items)
    correlation = _case_correlation(
        case_index=case_index,
        stage=TranslationStage.STAGE_2,
        item_ids=item_ids,
    )
    system_prompt = (
        "You produce Stage 2 learning details. Return only one strict JSON object matching "
        "the supplied schema. The response schema owns all internal identifiers. Return "
        "exactly one detail for every listed English span, in the listed order, and copy "
        "each English span exactly. Each explanation must be one short complete Korean "
        "sentence. For this evaluator return no related expressions. Do not include "
        "examples, markdown, or commentary."
    )
    learning_lines = "\n".join(
        (
            f"{index}. English span: {item.surface_text}; kind: {item.kind.value}; "
            f"short Korean meaning: {item.meaning}"
        )
        for index, item in enumerate(
            (item for region in stage1.regions for item in region.items),
            start=1,
        )
    )
    translated_sentences = "\n".join(
        f"- {region.translation}" for region in stage1.regions
    )
    user_prompt = (
        f"Source text:\n{_text(case.get('source_text'), f'{case_id}.source_text')}\n\n"
        f"Validated Korean translation:\n{translated_sentences}\n\n"
        f"Validated learning spans:\n{learning_lines}\n\n"
        "Requirements:\n"
        "- Explain every listed span exactly once and in order.\n"
        "- Return no related expressions."
    )
    return (
        ChatCompletionRequest(
            correlation=correlation,
            messages=(
                ChatMessage(ChatRole.SYSTEM, system_prompt),
                ChatMessage(ChatRole.USER, user_prompt),
            ),
            json_schema=_stage2_case_schema(schema, stage1),
        ),
        Stage2ValidationContext(
            correlation,
            stage1_correlation,
            stage1,
            _proper_nouns(case),
        ),
    )


def _execute_stage(
    provider: StreamingChatProvider,
    codec: PydanticStructuredOutputCodec,
    request: ChatCompletionRequest,
    context: Stage1ValidationContext | Stage2ValidationContext,
    *,
    monotonic: Callable[[], float],
) -> tuple[
    StageRunEvidence,
    TranslationExecutionResult,
    int,
    int,
]:
    started_at = monotonic()
    preview = _TimingPreviewSink(started_at=started_at, monotonic=monotonic)
    overlay = _CommitSink()
    database = _CommitSink()
    execution = TranslateStructured(
        provider,
        codec,
        _RepairFactory(),
        preview_sink=preview,
        overlay_sink=overlay,
        database_sink=database,
    ).execute(request, context)
    total_ms = (monotonic() - started_at) * 1000.0
    evidence = StageRunEvidence(
        status=execution.status.value,
        attempts=execution.attempts,
        first_delta_ms=preview.first_delta_ms,
        total_ms=total_ms,
    )
    if execution.status.value in _SUCCESS_STATUSES:
        return evidence, execution, 0, 0
    return evidence, execution, overlay.count, database.count


def _selected_cases(
    fixture: Mapping[str, object],
    *,
    case_limit: int,
) -> tuple[Mapping[str, object], ...]:
    if isinstance(case_limit, bool) or not isinstance(case_limit, int):
        raise TypeError("case_limit must be an integer.")
    if case_limit <= 0:
        raise ValueError("case_limit must be positive.")
    raw_cases = _sequence(fixture.get("cases"), "fixture.cases")
    selected: list[Mapping[str, object]] = []
    source_texts: set[str] = set()
    case_ids: set[str] = set()
    for raw_case in raw_cases:
        case = _mapping(raw_case, "fixture case")
        case_id = _text(case.get("case_id"), "case_id")
        source_text = _text(case.get("source_text"), f"{case_id}.source_text")
        if case_id in case_ids:
            raise ValueError(f"duplicate case_id: {case_id}")
        case_ids.add(case_id)
        if source_text in source_texts:
            continue
        source_texts.add(source_text)
        selected.append(case)
        if len(selected) == case_limit:
            break
    if len(selected) != case_limit:
        raise ValueError(
            f"fixture contains only {len(selected)} distinct usable sentences; "
            f"{case_limit} required."
        )
    return tuple(selected)


def evaluate_actual_model_cases(
    fixture: Mapping[str, object],
    provider: StreamingChatProvider,
    *,
    case_limit: int = 100,
    monotonic: Callable[[], float] = time.perf_counter,
    on_case_complete: _ProgressCallback | None = None,
) -> Phase5ActualEvaluation:
    if not isinstance(fixture, Mapping):
        raise TypeError("fixture must be a mapping.")
    if not callable(monotonic):
        raise TypeError("monotonic must be callable.")
    if on_case_complete is not None and not callable(on_case_complete):
        raise TypeError("on_case_complete must be callable or None.")
    cases = _selected_cases(fixture, case_limit=case_limit)
    codec = PydanticStructuredOutputCodec()
    stage1_schema = schema_without_max_length(codec.stage1_json_schema())
    stage2_schema = schema_without_max_length(codec.stage2_json_schema())
    case_evidence: list[CaseRunEvidence] = []
    invalid_overlay_commits = 0
    invalid_database_commits = 0

    for case_index, case in enumerate(cases, start=1):
        stage1_request, stage1_context = _stage1_request_and_context(
            case,
            case_index=case_index,
            schema=stage1_schema,
        )
        stage1_evidence, stage1_execution, invalid_overlay, invalid_database = (
            _execute_stage(
                provider,
                codec,
                stage1_request,
                stage1_context,
                monotonic=monotonic,
            )
        )
        invalid_overlay_commits += invalid_overlay
        invalid_database_commits += invalid_database
        if not isinstance(stage1_execution.result, Stage1Result):
            stage2_evidence = StageRunEvidence(
                status=_SKIPPED_STAGE_2,
                attempts=0,
                first_delta_ms=None,
                total_ms=0.0,
            )
        else:
            stage2_request, stage2_context = _stage2_request_and_context(
                case,
                case_index=case_index,
                stage1_correlation=stage1_request.correlation,
                stage1=stage1_execution.result,
                schema=stage2_schema,
            )
            stage2_evidence, _stage2_execution, invalid_overlay, invalid_database = (
                _execute_stage(
                    provider,
                    codec,
                    stage2_request,
                    stage2_context,
                    monotonic=monotonic,
                )
            )
            invalid_overlay_commits += invalid_overlay
            invalid_database_commits += invalid_database
        evidence = CaseRunEvidence(
            case_id=_text(case.get("case_id"), "case_id"),
            stage1=stage1_evidence,
            stage2=stage2_evidence,
        )
        case_evidence.append(evidence)
        if on_case_complete is not None:
            on_case_complete(evidence, case_index, len(cases))

    return Phase5ActualEvaluation(
        cases=tuple(case_evidence),
        invalid_overlay_commits=invalid_overlay_commits,
        invalid_database_commits=invalid_database_commits,
    )


def _nearest_rank(values: tuple[float, ...], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(percentile * len(ordered)))
    return ordered[rank - 1]


def _latency_aggregate(values: tuple[float, ...]) -> dict[str, object]:
    if not values:
        return {"count": 0, "p50_ms": None, "p95_ms": None, "max_ms": None}
    return {
        "count": len(values),
        "p50_ms": round(_nearest_rank(values, 0.50) or 0.0, 3),
        "p95_ms": round(_nearest_rank(values, 0.95) or 0.0, 3),
        "max_ms": round(max(values), 3),
    }


def _stage_aggregate(stages: tuple[StageRunEvidence, ...]) -> dict[str, object]:
    attempted = tuple(stage for stage in stages if stage.status != _SKIPPED_STAGE_2)
    status_counts = Counter(stage.status for stage in stages)
    first_pass = sum(
        stage.status in _SUCCESS_STATUSES and stage.attempts == 1 for stage in attempted
    )
    repaired = sum(
        stage.status in _SUCCESS_STATUSES and stage.attempts == 2 for stage in attempted
    )
    final_success = first_pass + repaired
    attempted_count = len(attempted)
    return {
        "attempted": attempted_count,
        "status_counts": dict(sorted(status_counts.items())),
        "first_pass_successes": first_pass,
        "repair_successes": repaired,
        "after_repair_successes": final_success,
        "first_pass_rate": (
            None if attempted_count == 0 else round(first_pass / attempted_count, 6)
        ),
        "after_repair_rate": (
            None if attempted_count == 0 else round(final_success / attempted_count, 6)
        ),
        "first_delta_latency": _latency_aggregate(
            tuple(
                stage.first_delta_ms
                for stage in attempted
                if stage.first_delta_ms is not None
            )
        ),
        "total_latency": _latency_aggregate(
            tuple(stage.total_ms for stage in attempted)
        ),
    }


__all__ = [
    "CaseRunEvidence",
    "Phase5ActualEvaluation",
    "StageRunEvidence",
    "evaluate_actual_model_cases",
    "schema_without_max_length",
]
