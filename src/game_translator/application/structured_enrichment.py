from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, replace
from uuid import uuid4

from game_translator.application.context import render_context_block
from game_translator.application.ports.translation import (
    ChatCompletionRequest,
    ChatGenerationOptions,
    ChatMessage,
    ChatRole,
    ContextRequestProvenance,
    GlossaryRequestProvenance,
    StructuredOutputCodec,
)
from game_translator.application.progressive_enrichment import StructuredEnrichmentWork
from game_translator.application.translation_validation import (
    MAX_RELATED_ITEMS,
    MAX_STAGE1_ITEMS,
    PROPER_NOUN_ENTRY_TYPES,
    Stage1RegionInput,
    Stage1ValidationContext,
    Stage2ValidationContext,
    validate_stage1,
)
from game_translator.application.use_cases.translate_default_region import (
    DefaultRegionTranslationResult,
    DefaultRegionTranslationStatus,
)
from game_translator.domain.context import ContextSelection
from game_translator.domain.glossary import GlossarySelection
from game_translator.domain.profile import OcrRegion
from game_translator.domain.translation import (
    RegionSentenceCorrelation,
    Stage1Item,
    Stage1Result,
    TranslationCorrelation,
    TranslationStage,
)
from game_translator.domain.translation_settings import PromptProfile

IdFactory = Callable[[], str]
PromptProfileProvider = Callable[[OcrRegion], PromptProfile]
GenerationOptionsProvider = Callable[[OcrRegion], ChatGenerationOptions]

_MODEL_ENTITY_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_STAGE1_SYSTEM_MESSAGE = (
    "Prepare Stage 1 data for an English game-learning overlay. Return one strict "
    "object matching the supplied response schema. Copy the validated Korean "
    "translation exactly. Choose zero to four unique English words or expressions "
    "from the source and give each a short Korean meaning. Prefer a complete "
    "expression when several words share one meaning. Exclude proper nouns, rare or "
    "irrelevant terms, details, examples, levels, frequency, related expressions, "
    "markdown, and commentary."
)
_STAGE2_SYSTEM_MESSAGE = (
    "Prepare Stage 2 details for an English game-learning overlay. Return one strict "
    "object matching the supplied response schema. Explain every validated learning "
    "span exactly once and in order without changing it. Use one or two short Korean "
    "sentences for each explanation. Add at most two useful related English "
    "expressions with a short Korean meaning and one Korean sentence describing the "
    "difference. Exclude proper nouns, examples, markdown, and commentary."
)
_SAFE_REPAIR_MESSAGE = (
    "The previous response did not pass validation. Retry the same task once. Follow "
    "the supplied response schema and all original instructions exactly. Return no "
    "markdown or commentary."
)
_CUSTOM_PROMPT_HEADER = "User learning preference:"


@dataclass(frozen=True, slots=True)
class PromptPreview:
    stage1_system: str
    stage2_system: str

    def __post_init__(self) -> None:
        if not self.stage1_system or not self.stage2_system:
            raise ValueError("prompt preview messages must be non-empty.")


def _new_uuid_text() -> str:
    return str(uuid4())


def _required_generated_text(factory: IdFactory, field_name: str) -> str:
    value = factory()
    if not isinstance(value, str):
        raise TypeError(f"{field_name} factory must return a string.")
    if not value.strip():
        raise ValueError(f"{field_name} factory must return non-empty text.")
    return value


def _new_model_item_ids(factory: IdFactory) -> tuple[str, ...]:
    item_ids = tuple(_required_generated_text(factory, "item_id") for _ in range(MAX_STAGE1_ITEMS))
    if len(item_ids) != len(set(item_ids)):
        raise ValueError("item_id factory must return unique values.")
    if any(_MODEL_ENTITY_ID_PATTERN.fullmatch(item_id) is None for item_id in item_ids):
        raise ValueError("item_id factory returned a value outside the wire schema.")
    return item_ids


def _copied_schema(schema: Mapping[str, object], stage_name: str) -> dict[str, object]:
    if not isinstance(schema, Mapping):
        raise TypeError(f"{stage_name} schema must be a mapping.")
    copied = deepcopy(dict(schema))
    if not isinstance(copied, dict):
        raise TypeError(f"{stage_name} schema must produce an object.")
    return copied


def _required_object(value: object, field_name: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError(f"structured schema is missing {field_name}.")
    return value


def _root_array_property(schema: dict[str, object], property_name: str) -> dict[str, object]:
    properties = _required_object(schema.get("properties"), "root properties")
    return _required_object(properties.get(property_name), property_name)


def _object_schema_with_properties(
    schema: dict[str, object],
    required_names: frozenset[str],
    schema_name: str,
) -> dict[str, object]:
    matches: list[dict[str, object]] = []
    visited: set[int] = set()

    def visit(value: object) -> None:
        if isinstance(value, dict):
            identity = id(value)
            if identity in visited:
                return
            visited.add(identity)
            properties = value.get("properties")
            if isinstance(properties, dict) and required_names.issubset(properties):
                matches.append(value)
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(schema)
    if len(matches) != 1:
        raise ValueError(
            f"{schema_name} schema must contain exactly one matching object definition."
        )
    return matches[0]


def _properties(schema: dict[str, object], schema_name: str) -> dict[str, object]:
    return _required_object(schema.get("properties"), f"{schema_name} properties")


def _single_value_enum(
    properties: dict[str, object],
    property_name: str,
    value: str,
) -> None:
    property_schema = _required_object(properties.get(property_name), property_name)
    property_schema.pop("const", None)
    property_schema["enum"] = [value]


def _stage1_schema(
    codec: StructuredOutputCodec,
    *,
    item_ids: tuple[str, ...],
    validated_translation: str,
) -> dict[str, object]:
    restricted = _copied_schema(codec.stage1_json_schema(), "Stage 1")
    regions = _root_array_property(restricted, "regions")
    regions["minItems"] = 1
    regions["maxItems"] = 1

    region_schema = _object_schema_with_properties(
        restricted,
        frozenset({"translation", "items"}),
        "Stage 1 region",
    )
    region_properties = _properties(region_schema, "Stage 1 region")
    _single_value_enum(region_properties, "translation", validated_translation)
    items = _required_object(region_properties.get("items"), "Stage 1 items")
    items["minItems"] = 0
    items["maxItems"] = MAX_STAGE1_ITEMS
    items["uniqueItems"] = True

    item_schema = _object_schema_with_properties(
        restricted,
        frozenset({"item_id", "kind", "surface_text", "meaning"}),
        "Stage 1 item",
    )
    item_properties = _properties(item_schema, "Stage 1 item")
    item_id_schema = _required_object(item_properties.get("item_id"), "item_id")
    item_id_schema.pop("const", None)
    item_id_schema["enum"] = list(item_ids)
    return restricted


def _stage2_schema(
    codec: StructuredOutputCodec,
    items: tuple[Stage1Item, ...],
) -> dict[str, object]:
    restricted = _copied_schema(codec.stage2_json_schema(), "Stage 2")
    details = _root_array_property(restricted, "details")
    details["minItems"] = len(items)
    details["maxItems"] = len(items)
    details["uniqueItems"] = True

    detail_template = _object_schema_with_properties(
        restricted,
        frozenset({"item_id", "surface_text", "explanation", "related_items"}),
        "Stage 2 detail",
    )
    locked_details: list[dict[str, object]] = []
    for item in items:
        locked_detail = deepcopy(detail_template)
        locked_properties = _properties(locked_detail, "Stage 2 detail")
        _single_value_enum(locked_properties, "item_id", item.item_id)
        _single_value_enum(locked_properties, "surface_text", item.surface_text)
        related_items = _required_object(
            locked_properties.get("related_items"),
            "Stage 2 related_items",
        )
        related_items["minItems"] = 0
        related_items["maxItems"] = MAX_RELATED_ITEMS
        related_items["uniqueItems"] = True
        locked_details.append(locked_detail)
    details["items"] = {"oneOf": locked_details}
    return restricted


def _proper_noun_terms(selection: GlossarySelection | None) -> tuple[str, ...]:
    if selection is None:
        return ()
    return tuple(
        entry.source
        for entry in selection.entries
        if entry.entry_type.value in PROPER_NOUN_ENTRY_TYPES
    )


def _glossary_provenance(
    selection: GlossarySelection | None,
) -> GlossaryRequestProvenance | None:
    if selection is None:
        return None
    return GlossaryRequestProvenance(
        glossary_id=selection.glossary_id,
        profile_id=selection.profile_id,
        glossary_version=selection.version,
        normalization_version=selection.normalization_version,
        selection_fingerprint=selection.fingerprint,
        truncated=selection.truncated,
    )


def _context_provenance(
    selection: ContextSelection | None,
) -> ContextRequestProvenance | None:
    if selection is None:
        return None
    return ContextRequestProvenance(
        profile_id=selection.profile_id,
        session_id=selection.session_id,
        policy_version=selection.policy_version,
        context_hash=selection.context_hash,
        selected_sentence_count=selection.selected_sentence_count,
        estimated_tokens=selection.estimated_tokens,
        generation=selection.generation,
        reset_reason=selection.reset_reason,
    )


def _stage1_user_message(source_text: str, translation: str) -> str:
    return (
        f"Source sentence:\n{source_text}\n\n"
        f"Validated Korean translation:\n{translation}\n\n"
        "Learning task:\n"
        "Choose zero to four unique words or expressions from the source. Copy each "
        "English span exactly and write only its kind and short Korean meaning."
    )


def _stage2_user_message(
    stage1: Stage1Result,
    source_by_region: Mapping[str, str],
) -> str:
    sections: list[str] = []
    item_number = 1
    for region in stage1.regions:
        learning_lines: list[str] = []
        for item in region.items:
            learning_lines.append(
                f"{item_number}. English span: {item.surface_text}; "
                f"kind: {item.kind.value}; short Korean meaning: {item.meaning}"
            )
            item_number += 1
        sections.append(
            f"Source sentence:\n{source_by_region[region.region_id]}\n\n"
            f"Validated Korean translation:\n{region.translation}\n\n"
            "Validated learning items:\n" + "\n".join(learning_lines)
        )
    return (
        "\n\n".join(sections) + "\n\nLearning task:\n"
        "Explain every listed span without changing it and add zero to two useful "
        "related expressions."
    )


def _append_custom_prompt(system_message: str, custom_prompt: str) -> str:
    if not custom_prompt:
        return system_message
    return f"{system_message}\n\n{_CUSTOM_PROMPT_HEADER}\n{custom_prompt}"


def build_prompt_preview(profile: PromptProfile) -> PromptPreview:
    """Render system-only previews; source, app IDs, schema and secrets stay absent."""

    if not isinstance(profile, PromptProfile):
        raise TypeError("profile must be PromptProfile.")
    return PromptPreview(
        _append_custom_prompt(_STAGE1_SYSTEM_MESSAGE, profile.stage1_custom_prompt),
        _append_custom_prompt(_STAGE2_SYSTEM_MESSAGE, profile.stage2_custom_prompt),
    )


class StructuredEnrichmentWorkFactory:
    """Build production Stage 1/2 work without exposing app identity in messages."""

    def __init__(
        self,
        codec: StructuredOutputCodec,
        *,
        item_id_factory: IdFactory = _new_uuid_text,
        request_id_factory: IdFactory = _new_uuid_text,
        generation_options: ChatGenerationOptions | None = None,
        prompt_profile_provider: PromptProfileProvider | None = None,
        generation_options_provider: GenerationOptionsProvider | None = None,
    ) -> None:
        if not callable(getattr(codec, "stage1_json_schema", None)) or not callable(
            getattr(codec, "stage2_json_schema", None)
        ):
            raise TypeError("codec must provide Stage 1 and Stage 2 schemas.")
        if not callable(item_id_factory):
            raise TypeError("item_id_factory must be callable.")
        if not callable(request_id_factory):
            raise TypeError("request_id_factory must be callable.")
        if generation_options is not None and not isinstance(
            generation_options,
            ChatGenerationOptions,
        ):
            raise TypeError("generation_options must be ChatGenerationOptions or None.")
        if prompt_profile_provider is not None and not callable(prompt_profile_provider):
            raise TypeError("prompt_profile_provider must be callable or None.")
        if generation_options_provider is not None and not callable(
            generation_options_provider
        ):
            raise TypeError("generation_options_provider must be callable or None.")
        self._codec = codec
        self._item_id_factory = item_id_factory
        self._request_id_factory = request_id_factory
        self._generation_options = generation_options
        self._prompt_profile_provider = prompt_profile_provider
        self._generation_options_provider = generation_options_provider

    def build_stage1(
        self,
        region: OcrRegion,
        fast_result: DefaultRegionTranslationResult,
        context_selection: ContextSelection | None = None,
    ) -> StructuredEnrichmentWork:
        if not isinstance(region, OcrRegion):
            raise TypeError("region must be OcrRegion.")
        if not isinstance(fast_result, DefaultRegionTranslationResult):
            raise TypeError("fast_result must be DefaultRegionTranslationResult.")
        if fast_result.status is not DefaultRegionTranslationStatus.SUCCEEDED:
            raise ValueError("Stage 1 enrichment requires a successful fast result.")
        if fast_result.source_text is None or fast_result.translation is None:
            raise ValueError("successful fast result text is unavailable.")
        if len(fast_result.correlation.regions) != 1:
            raise ValueError("Stage 1 enrichment requires one fast-result region.")
        fast_region = fast_result.correlation.regions[0]
        if fast_region.region_id != region.id:
            raise ValueError("fast-result region must match the requested region.")
        if context_selection is not None:
            if not isinstance(context_selection, ContextSelection):
                raise TypeError(
                    "context_selection must be ContextSelection or None."
                )
            if context_selection.session_id != fast_result.correlation.session_id:
                raise ValueError(
                    "context_selection must match the fast-result session."
                )

        item_ids = _new_model_item_ids(self._item_id_factory)
        correlation = TranslationCorrelation(
            request_id=_required_generated_text(
                self._request_id_factory,
                "request_id",
            ),
            capture_group_id=fast_result.correlation.capture_group_id,
            session_id=fast_result.correlation.session_id,
            stage=TranslationStage.STAGE_1,
            regions=(
                RegionSentenceCorrelation(
                    region.id,
                    fast_region.sentence_id,
                    item_ids,
                ),
            ),
        )
        proper_nouns = _proper_noun_terms(fast_result.glossary_selection)
        prompt_profile = (
            None
            if self._prompt_profile_provider is None
            else self._prompt_profile_provider(region)
        )
        if prompt_profile is not None and not isinstance(prompt_profile, PromptProfile):
            raise TypeError("prompt_profile_provider must return PromptProfile.")
        generation_options = (
            self._generation_options
            if self._generation_options_provider is None
            else self._generation_options_provider(region)
        )
        if generation_options is not None and not isinstance(
            generation_options,
            ChatGenerationOptions,
        ):
            raise TypeError(
                "generation_options_provider must return ChatGenerationOptions."
            )
        system_message = _append_custom_prompt(
            _STAGE1_SYSTEM_MESSAGE,
            "" if prompt_profile is None else prompt_profile.stage1_custom_prompt,
        )
        if context_selection is not None:
            context_block = render_context_block(context_selection)
            if context_block:
                system_message = f"{system_message}\n\n{context_block}"
        request = ChatCompletionRequest(
            correlation=correlation,
            messages=(
                ChatMessage(ChatRole.SYSTEM, system_message),
                ChatMessage(
                    ChatRole.USER,
                    _stage1_user_message(
                        fast_result.source_text,
                        fast_result.translation,
                    ),
                ),
            ),
            json_schema=_stage1_schema(
                self._codec,
                item_ids=item_ids,
                validated_translation=fast_result.translation,
            ),
            generation_options=generation_options,
            glossary_provenance=_glossary_provenance(fast_result.glossary_selection),
            context_provenance=_context_provenance(context_selection),
        )
        context = Stage1ValidationContext(
            correlation=correlation,
            regions=(
                Stage1RegionInput(
                    region_id=region.id,
                    source_text=fast_result.source_text,
                    item_limit=MAX_STAGE1_ITEMS,
                    expected_translation=fast_result.translation,
                ),
            ),
            proper_noun_glossary=proper_nouns,
        )
        return StructuredEnrichmentWork(
            request,
            context,
            context_selection=context_selection,
            prompt_profile=prompt_profile,
        )

    def build_stage2(
        self,
        stage1_work: StructuredEnrichmentWork,
        stage1_result: Stage1Result,
    ) -> StructuredEnrichmentWork | None:
        if not isinstance(stage1_work, StructuredEnrichmentWork):
            raise TypeError("stage1_work must be StructuredEnrichmentWork.")
        if not isinstance(stage1_work.context, Stage1ValidationContext):
            raise TypeError("stage1_work must contain a Stage 1 validation context.")
        if not isinstance(stage1_result, Stage1Result):
            raise TypeError("stage1_result must be Stage1Result.")
        validate_stage1(stage1_result, stage1_work.context)

        result_by_region = {region.region_id: region for region in stage1_result.regions}
        stage2_regions = tuple(
            RegionSentenceCorrelation(
                correlated.region_id,
                correlated.sentence_id,
                tuple(item.item_id for item in result_by_region[correlated.region_id].items),
            )
            for correlated in stage1_work.correlation.regions
        )
        items = tuple(item for region in stage1_result.regions for item in region.items)
        if not items:
            return None

        correlation = TranslationCorrelation(
            request_id=_required_generated_text(
                self._request_id_factory,
                "request_id",
            ),
            capture_group_id=stage1_work.correlation.capture_group_id,
            session_id=stage1_work.correlation.session_id,
            stage=TranslationStage.STAGE_2,
            regions=stage2_regions,
        )
        source_by_region = {
            region.region_id: region.source_text for region in stage1_work.context.regions
        }
        system_message = _append_custom_prompt(
            _STAGE2_SYSTEM_MESSAGE,
            (
                ""
                if stage1_work.prompt_profile is None
                else stage1_work.prompt_profile.stage2_custom_prompt
            ),
        )
        if stage1_work.context_selection is not None:
            context_block = render_context_block(stage1_work.context_selection)
            if context_block:
                system_message = f"{system_message}\n\n{context_block}"
        request = ChatCompletionRequest(
            correlation=correlation,
            messages=(
                ChatMessage(ChatRole.SYSTEM, system_message),
                ChatMessage(
                    ChatRole.USER,
                    _stage2_user_message(stage1_result, source_by_region),
                ),
            ),
            json_schema=_stage2_schema(self._codec, items),
            generation_options=stage1_work.request.generation_options,
            glossary_provenance=stage1_work.request.glossary_provenance,
            context_provenance=stage1_work.request.context_provenance,
        )
        context = Stage2ValidationContext(
            correlation=correlation,
            stage1_correlation=stage1_work.correlation,
            stage1=stage1_result,
            proper_noun_glossary=stage1_work.context.proper_noun_glossary,
        )
        return StructuredEnrichmentWork(
            request,
            context,
            context_selection=stage1_work.context_selection,
            prompt_profile=stage1_work.prompt_profile,
        )


class SafeStructuredRepairFactory:
    """Retry the original task without echoing invalid model output or diagnostics."""

    def build(
        self,
        original: ChatCompletionRequest,
        *,
        invalid_output: str,
        validation_errors: tuple[str, ...],
    ) -> ChatCompletionRequest:
        if not isinstance(original, ChatCompletionRequest):
            raise TypeError("original must be ChatCompletionRequest.")
        if original.repair_attempt != 0:
            raise ValueError("only an initial request can be repaired.")
        if not isinstance(invalid_output, str):
            raise TypeError("invalid_output must be a string.")
        if not isinstance(validation_errors, tuple) or not validation_errors:
            raise ValueError("validation_errors must be a non-empty tuple.")
        if any(
            not isinstance(validation_error, str) or not validation_error.strip()
            for validation_error in validation_errors
        ):
            raise ValueError("validation_errors must contain non-empty strings.")
        return replace(
            original,
            messages=(
                *original.messages,
                ChatMessage(ChatRole.USER, _SAFE_REPAIR_MESSAGE),
            ),
            repair_attempt=1,
        )


SafeRepairRequestFactory = SafeStructuredRepairFactory


__all__ = [
    "PromptPreview",
    "SafeRepairRequestFactory",
    "SafeStructuredRepairFactory",
    "StructuredEnrichmentWorkFactory",
    "build_prompt_preview",
]
