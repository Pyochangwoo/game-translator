from __future__ import annotations

import json
import math
from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
from typing import TYPE_CHECKING, Protocol

from game_translator.application.plain_translation import validate_plain_translation
from game_translator.domain.context import ContextSelection, normalize_context_text
from game_translator.domain.glossary import GlossarySelection
from game_translator.domain.models import RegionType, RelatedRelation
from game_translator.domain.translation import (
    LearningItemKind,
    RelatedItem,
    Stage1Item,
    Stage1RegionResult,
    Stage1Result,
    Stage2Detail,
    Stage2Result,
    TranslationCorrelation,
    TranslationResult,
    TranslationStage,
)

if TYPE_CHECKING:
    from game_translator.application.progressive_enrichment import (
        StructuredEnrichmentWork,
    )

CACHE_KEY_VERSION = "translation-cache-key-v1"
FAST_PROMPT_VERSION = "rosetta-plain-v1"
FAST_SCHEMA_VERSION = "plain-v1"
STAGE1_PROMPT_VERSION = "structured-stage1-v1"
STAGE1_SCHEMA_VERSION = "stage1-v1"
STAGE2_PROMPT_VERSION = "structured-stage2-v1"
STAGE2_SCHEMA_VERSION = "stage2-v1"


class TranslationCacheKind(StrEnum):
    FAST = "FAST"
    DETAIL_STAGE_1 = "DETAIL_STAGE_1"
    DETAIL_STAGE_2 = "DETAIL_STAGE_2"


@dataclass(frozen=True, slots=True)
class FastCacheScope:
    profile_id: str
    region_type: RegionType
    provider: str
    model: str
    temperature: float = 0.7
    max_new_tokens: int = 64

    def __post_init__(self) -> None:
        for field_name in ("profile_id", "provider", "model"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} must be non-empty text.")
        if not isinstance(self.region_type, RegionType):
            raise TypeError("region_type must be RegionType.")
        if (
            isinstance(self.temperature, bool)
            or not isinstance(self.temperature, (int, float))
            or not math.isfinite(self.temperature)
            or not 0 <= self.temperature <= 2
        ):
            raise ValueError("temperature must be finite and between 0 and 2.")
        if (
            isinstance(self.max_new_tokens, bool)
            or not isinstance(self.max_new_tokens, int)
            or self.max_new_tokens < 1
        ):
            raise ValueError("max_new_tokens must be positive.")


@dataclass(frozen=True, slots=True)
class CacheWrite:
    cache_key: str
    cache_kind: TranslationCacheKind
    result_json: str
    provider: str
    model: str
    prompt_version: str
    schema_version: str
    glossary_id: str | None = None
    glossary_version: int | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.cache_key, str)
            or len(self.cache_key) != 64
            or any(character not in "0123456789abcdef" for character in self.cache_key)
        ):
            raise ValueError("cache_key must be a lowercase SHA-256 digest.")
        if not isinstance(self.cache_kind, TranslationCacheKind):
            raise TypeError("cache_kind must be TranslationCacheKind.")
        for field_name in (
            "result_json",
            "provider",
            "model",
            "prompt_version",
            "schema_version",
        ):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} must be non-empty text.")
        if (self.glossary_id is None) != (self.glossary_version is None):
            raise ValueError("glossary_id and glossary_version must appear together.")
        if self.glossary_id is not None and not self.glossary_id.strip():
            raise ValueError("glossary_id must be non-empty when provided.")
        if self.glossary_version is not None and self.glossary_version < 1:
            raise ValueError("glossary_version must be positive.")


@dataclass(frozen=True, slots=True)
class DetailCacheDescriptor:
    correlation: TranslationCorrelation
    cache_kind: TranslationCacheKind
    temperature: float | None
    max_new_tokens: int | None
    prompt_version: str
    schema_version: str

    def __post_init__(self) -> None:
        if not isinstance(self.correlation, TranslationCorrelation):
            raise TypeError("correlation must be TranslationCorrelation.")
        expected_kind = (
            TranslationCacheKind.DETAIL_STAGE_1
            if self.correlation.stage is TranslationStage.STAGE_1
            else TranslationCacheKind.DETAIL_STAGE_2
        )
        if self.cache_kind is not expected_kind:
            raise ValueError("cache_kind must match the correlation stage.")
        if self.temperature is not None and (
            isinstance(self.temperature, bool)
            or not isinstance(self.temperature, (int, float))
            or not math.isfinite(self.temperature)
        ):
            raise ValueError("temperature must be finite or None.")
        if self.max_new_tokens is not None and (
            isinstance(self.max_new_tokens, bool)
            or not isinstance(self.max_new_tokens, int)
            or self.max_new_tokens < 1
        ):
            raise ValueError("max_new_tokens must be positive or None.")
        for field_name in ("prompt_version", "schema_version"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} must be non-empty text.")


class TranslationCacheBackend(Protocol):
    def lookup_cache(
        self,
        cache_kind: TranslationCacheKind,
        cache_key: str,
    ) -> str | None: ...

    def store_cache(self, write: CacheWrite) -> bool: ...

    def lookup_detail_cache(self, descriptor: DetailCacheDescriptor) -> str | None: ...

    def store_detail_cache(
        self,
        descriptor: DetailCacheDescriptor,
        result_json: str,
    ) -> bool: ...


def _canonical_digest(payload: dict[str, object]) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return sha256(encoded).hexdigest()


def _strict_json(value: str) -> object:
    def reject_duplicate(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, item in pairs:
            if key in result:
                raise ValueError("cache payload contains a duplicate key.")
            result[key] = item
        return result

    return json.loads(
        value,
        object_pairs_hook=reject_duplicate,
        parse_constant=lambda token: (_ for _ in ()).throw(
            ValueError(f"cache payload contains {token}.")
        ),
    )


def _glossary_dimensions(selection: GlossarySelection | None) -> dict[str, object]:
    if selection is None:
        return {
            "id": None,
            "version": None,
            "normalization_version": None,
            "selection_fingerprint": None,
        }
    return {
        "id": selection.glossary_id,
        "version": selection.version,
        "normalization_version": selection.normalization_version,
        "selection_fingerprint": selection.fingerprint,
    }


def build_fast_cache_write(
    scope: FastCacheScope,
    source_text: str,
    translation: str,
    *,
    context_selection: ContextSelection | None,
    glossary_selection: GlossarySelection | None,
) -> CacheWrite:
    cache_key = _fast_cache_key(
        scope,
        source_text,
        context_selection=context_selection,
        glossary_selection=glossary_selection,
    )
    validated_translation = validate_plain_translation(source_text, translation)
    return CacheWrite(
        cache_key=cache_key,
        cache_kind=TranslationCacheKind.FAST,
        result_json=json.dumps(
            {"version": 1, "translation": validated_translation},
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ),
        provider=scope.provider,
        model=scope.model,
        prompt_version=FAST_PROMPT_VERSION,
        schema_version=FAST_SCHEMA_VERSION,
        glossary_id=None if glossary_selection is None else glossary_selection.glossary_id,
        glossary_version=(
            None if glossary_selection is None else glossary_selection.version
        ),
    )


def _fast_cache_key(
    scope: FastCacheScope,
    source_text: str,
    *,
    context_selection: ContextSelection | None,
    glossary_selection: GlossarySelection | None,
) -> str:
    if (
        context_selection is not None
        and context_selection.profile_id != scope.profile_id
    ):
        raise ValueError("context_selection must belong to the cache Profile.")
    if (
        glossary_selection is not None
        and glossary_selection.profile_id != scope.profile_id
    ):
        raise ValueError("glossary_selection must belong to the cache Profile.")
    glossary = _glossary_dimensions(glossary_selection)
    return _canonical_digest(
        {
            "key_version": CACHE_KEY_VERSION,
            "kind": TranslationCacheKind.FAST.value,
            "profile_id": scope.profile_id,
            "source_text": normalize_context_text(source_text),
            "region_type": scope.region_type.value,
            "context_hash": (
                "NO_CONTEXT"
                if context_selection is None
                else context_selection.context_hash
            ),
            "provider": scope.provider,
            "model": scope.model,
            "temperature": scope.temperature,
            "max_new_tokens": scope.max_new_tokens,
            "prompt_version": FAST_PROMPT_VERSION,
            "schema_version": FAST_SCHEMA_VERSION,
            "glossary": glossary,
        }
    )


class TranslationCacheService:
    def __init__(self, backend: TranslationCacheBackend) -> None:
        for method_name in (
            "lookup_cache",
            "store_cache",
            "lookup_detail_cache",
            "store_detail_cache",
        ):
            if not callable(getattr(backend, method_name, None)):
                raise TypeError("backend must implement TranslationCacheBackend.")
        self._backend = backend

    def lookup_fast(
        self,
        scope: FastCacheScope,
        source_text: str,
        *,
        context_selection: ContextSelection | None,
        glossary_selection: GlossarySelection | None,
    ) -> str | None:
        cache_key = _fast_cache_key(
            scope,
            source_text,
            context_selection=context_selection,
            glossary_selection=glossary_selection,
        )
        payload = self._backend.lookup_cache(
            TranslationCacheKind.FAST,
            cache_key,
        )
        if payload is None:
            return None
        decoded = _strict_json(payload)
        if not isinstance(decoded, dict) or set(decoded) != {"version", "translation"}:
            raise ValueError("fast cache payload has an invalid shape.")
        if decoded["version"] != 1 or not isinstance(decoded["translation"], str):
            raise ValueError("fast cache payload has an invalid version or translation.")
        return validate_plain_translation(source_text, decoded["translation"])

    def store_fast(
        self,
        scope: FastCacheScope,
        source_text: str,
        translation: str,
        *,
        context_selection: ContextSelection | None,
        glossary_selection: GlossarySelection | None,
    ) -> bool:
        return self._backend.store_cache(
            build_fast_cache_write(
                scope,
                source_text,
                translation,
                context_selection=context_selection,
                glossary_selection=glossary_selection,
            )
        )

    def lookup(self, work: StructuredEnrichmentWork) -> TranslationResult | None:
        descriptor = _detail_descriptor(work)
        payload = self._backend.lookup_detail_cache(descriptor)
        if payload is None:
            return None
        return _decode_detail(payload, work.correlation)

    def store(
        self,
        work: StructuredEnrichmentWork,
        result: TranslationResult,
    ) -> bool:
        if (work.correlation.stage is TranslationStage.STAGE_1) != isinstance(
            result,
            Stage1Result,
        ):
            raise ValueError("cached result must match the structured work stage.")
        return self._backend.store_detail_cache(
            _detail_descriptor(work),
            _encode_detail(result),
        )


def _detail_descriptor(work: StructuredEnrichmentWork) -> DetailCacheDescriptor:
    options = work.request.generation_options
    stage1 = work.correlation.stage is TranslationStage.STAGE_1
    prompt_profile = work.prompt_profile
    base_prompt_version = STAGE1_PROMPT_VERSION if stage1 else STAGE2_PROMPT_VERSION
    prompt_version = (
        base_prompt_version
        if prompt_profile is None
        else (
            f"{base_prompt_version}:p{prompt_profile.version}:"
            f"{prompt_profile.fingerprint[:16]}"
        )
    )
    return DetailCacheDescriptor(
        correlation=work.correlation,
        cache_kind=(
            TranslationCacheKind.DETAIL_STAGE_1
            if stage1
            else TranslationCacheKind.DETAIL_STAGE_2
        ),
        temperature=None if options is None else options.temperature,
        max_new_tokens=None if options is None else options.max_new_tokens,
        prompt_version=prompt_version,
        schema_version=STAGE1_SCHEMA_VERSION if stage1 else STAGE2_SCHEMA_VERSION,
    )


def _encode_detail(result: TranslationResult) -> str:
    if isinstance(result, Stage1Result):
        payload: dict[str, object] = {
            "version": 1,
            "stage": TranslationStage.STAGE_1.value,
            "regions": [
                {
                    "translation": region.translation,
                    "items": [
                        {
                            "kind": item.kind.value,
                            "surface_text": item.surface_text,
                            "meaning": item.meaning,
                        }
                        for item in region.items
                    ],
                }
                for region in result.regions
            ],
        }
    else:
        payload = {
            "version": 1,
            "stage": TranslationStage.STAGE_2.value,
            "details": [
                {
                    "surface_text": detail.surface_text,
                    "explanation": detail.explanation,
                    "related_items": [
                        {
                            "surface_text": related.surface_text,
                            "meaning": related.meaning,
                            "relation": related.relation.value,
                            "difference": related.difference,
                        }
                        for related in detail.related_items
                    ],
                }
                for detail in result.details
            ],
        }
    return json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _required_mapping(value: object, keys: set[str]) -> dict[str, object]:
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError("cache payload object has an invalid shape.")
    return value


def _required_text(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("cache payload text must be non-empty.")
    return value


def _decode_detail(payload: str, correlation: TranslationCorrelation) -> TranslationResult:
    decoded = _required_mapping(
        _strict_json(payload),
        {"version", "stage", "regions"}
        if correlation.stage is TranslationStage.STAGE_1
        else {"version", "stage", "details"},
    )
    if decoded["version"] != 1 or decoded["stage"] != correlation.stage.value:
        raise ValueError("cache payload version or stage does not match.")
    if correlation.stage is TranslationStage.STAGE_1:
        regions = decoded["regions"]
        if not isinstance(regions, list) or len(regions) != len(correlation.regions):
            raise ValueError("cached Stage 1 Region count does not match.")
        rebound: list[Stage1RegionResult] = []
        for stored, correlated in zip(regions, correlation.regions, strict=True):
            region = _required_mapping(stored, {"translation", "items"})
            items = region["items"]
            if not isinstance(items, list) or len(items) > len(correlated.item_ids):
                raise ValueError("cached Stage 1 item count does not match.")
            rebound_items: list[Stage1Item] = []
            for item_id, stored_item in zip(
                correlated.item_ids,
                items,
                strict=False,
            ):
                item = _required_mapping(
                    stored_item,
                    {"kind", "surface_text", "meaning"},
                )
                rebound_items.append(
                    Stage1Item(
                        item_id,
                        LearningItemKind(_required_text(item["kind"])),
                        _required_text(item["surface_text"]),
                        _required_text(item["meaning"]),
                    )
                )
            rebound.append(
                Stage1RegionResult(
                    correlated.region_id,
                    _required_text(region["translation"]),
                    tuple(rebound_items),
                )
            )
        return Stage1Result(tuple(rebound))

    details = decoded["details"]
    item_ids = tuple(
        item_id for region in correlation.regions for item_id in region.item_ids
    )
    if not isinstance(details, list) or len(details) != len(item_ids):
        raise ValueError("cached Stage 2 detail count does not match.")
    rebound_details: list[Stage2Detail] = []
    for item_id, stored_detail in zip(item_ids, details, strict=True):
        detail = _required_mapping(
            stored_detail,
            {"surface_text", "explanation", "related_items"},
        )
        related_values = detail["related_items"]
        if not isinstance(related_values, list):
            raise ValueError("cached related_items must be a list.")
        related_items: list[RelatedItem] = []
        for stored_related in related_values:
            related = _required_mapping(
                stored_related,
                {"surface_text", "meaning", "relation", "difference"},
            )
            related_items.append(
                RelatedItem(
                    _required_text(related["surface_text"]),
                    _required_text(related["meaning"]),
                    RelatedRelation(_required_text(related["relation"])),
                    _required_text(related["difference"]),
                )
            )
        rebound_details.append(
            Stage2Detail(
                item_id,
                _required_text(detail["surface_text"]),
                _required_text(detail["explanation"]),
                tuple(related_items),
            )
        )
    return Stage2Result(tuple(rebound_details))


__all__ = [
    "CACHE_KEY_VERSION",
    "CacheWrite",
    "DetailCacheDescriptor",
    "FastCacheScope",
    "TranslationCacheBackend",
    "TranslationCacheKind",
    "TranslationCacheService",
    "build_fast_cache_write",
]
