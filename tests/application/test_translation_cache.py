from __future__ import annotations

from game_translator.application.ports.translation import (
    ChatCompletionRequest,
    ChatGenerationOptions,
    ChatMessage,
    ChatRole,
)
from game_translator.application.progressive_enrichment import StructuredEnrichmentWork
from game_translator.application.translation_cache import (
    FastCacheScope,
    TranslationCacheKind,
    TranslationCacheService,
    build_fast_cache_write,
)
from game_translator.application.translation_validation import (
    Stage1RegionInput,
    Stage1ValidationContext,
)
from game_translator.domain.context import ContextSelection
from game_translator.domain.models import RegionType
from game_translator.domain.translation import (
    LearningItemKind,
    RegionSentenceCorrelation,
    Stage1Item,
    Stage1RegionResult,
    Stage1Result,
    TranslationCorrelation,
    TranslationStage,
)
from game_translator.domain.translation_settings import PromptProfile


class _Backend:
    def __init__(self) -> None:
        self.fast: dict[tuple[TranslationCacheKind, str], str] = {}
        self.detail: dict[TranslationCacheKind, str] = {}
        self.detail_descriptors = []

    def lookup_cache(self, cache_kind, cache_key):
        return self.fast.get((cache_kind, cache_key))

    def store_cache(self, write) -> bool:
        self.fast[(write.cache_kind, write.cache_key)] = write.result_json
        return True

    def lookup_detail_cache(self, descriptor):
        self.detail_descriptors.append(descriptor)
        return self.detail.get(descriptor.cache_kind)

    def store_detail_cache(self, descriptor, result_json) -> bool:
        self.detail[descriptor.cache_kind] = result_json
        return True


def _scope(*, model: str = "rosetta") -> FastCacheScope:
    return FastCacheScope(
        profile_id="profile-1",
        region_type=RegionType.DIALOGUE,
        provider="OPENAI_COMPATIBLE_EXTERNAL",
        model=model,
    )


def _stage1_work(
    *,
    request_id: str,
    item_id: str,
    prompt_profile: PromptProfile | None = None,
) -> StructuredEnrichmentWork:
    correlation = TranslationCorrelation(
        request_id=request_id,
        capture_group_id="group-1",
        session_id="session-1",
        stage=TranslationStage.STAGE_1,
        regions=(
            RegionSentenceCorrelation("region-1", "sentence-1", (item_id, "spare")),
        ),
    )
    return StructuredEnrichmentWork(
        ChatCompletionRequest(
            correlation,
            (
                ChatMessage(ChatRole.SYSTEM, "Extract learning items."),
                ChatMessage(ChatRole.USER, "Take the lantern."),
            ),
            json_schema={"type": "object"},
            generation_options=ChatGenerationOptions(
                temperature=0.7,
                max_new_tokens=1_024,
            ),
        ),
        Stage1ValidationContext(
            correlation,
            (Stage1RegionInput("region-1", "Take the lantern."),),
        ),
        prompt_profile=prompt_profile,
    )


def test_fast_cache_key_isolated_by_model_and_round_trips() -> None:
    backend = _Backend()
    cache = TranslationCacheService(backend)

    assert cache.lookup_fast(
        _scope(),
        "Mara waits.",
        context_selection=None,
        glossary_selection=None,
    ) is None
    assert cache.store_fast(
        _scope(),
        "Mara waits.",
        "마라는 기다린다.",
        context_selection=None,
        glossary_selection=None,
    )
    assert cache.lookup_fast(
        _scope(),
        "Mara waits.",
        context_selection=None,
        glossary_selection=None,
    ) == "마라는 기다린다."

    first = build_fast_cache_write(
        _scope(),
        "Mara waits.",
        "마라는 기다린다.",
        context_selection=None,
        glossary_selection=None,
    )
    changed_model = build_fast_cache_write(
        _scope(model="rosetta-v2"),
        "Mara waits.",
        "마라는 기다린다.",
        context_selection=None,
        glossary_selection=None,
    )
    assert first.cache_key != changed_model.cache_key
    changed_generation = build_fast_cache_write(
        FastCacheScope(
            profile_id="profile-1",
            region_type=RegionType.DIALOGUE,
            provider="OPENAI_COMPATIBLE_EXTERNAL",
            model="rosetta",
            temperature=0.2,
            max_new_tokens=96,
        ),
        "Mara waits.",
        "마라는 기다린다.",
        context_selection=None,
        glossary_selection=None,
    )
    assert first.cache_key != changed_generation.cache_key
    changed_context = build_fast_cache_write(
        _scope(),
        "Mara waits.",
        "마라는 기다린다.",
        context_selection=ContextSelection(
            "profile-1",
            "session-1",
            (),
            "a" * 64,
            0,
            0,
        ),
        glossary_selection=None,
    )
    assert first.cache_key != changed_context.cache_key


def test_stage1_cache_rebinds_current_item_ids() -> None:
    backend = _Backend()
    cache = TranslationCacheService(backend)
    original_work = _stage1_work(request_id="old-request", item_id="old-item")
    result = Stage1Result(
        (
            Stage1RegionResult(
                "region-1",
                "등불을 가져가.",
                (
                    Stage1Item(
                        "old-item",
                        LearningItemKind.WORD,
                        "lantern",
                        "등불",
                    ),
                ),
            ),
        )
    )
    assert cache.store(original_work, result)

    rebound = cache.lookup(
        _stage1_work(request_id="new-request", item_id="new-item")
    )
    assert isinstance(rebound, Stage1Result)
    assert rebound.regions[0].items[0].item_id == "new-item"
    assert rebound.regions[0].items[0].surface_text == "lantern"


def test_detail_cache_descriptor_isolated_by_prompt_version_and_fingerprint() -> None:
    backend = _Backend()
    cache = TranslationCacheService(backend)
    first = PromptProfile(
        "11111111-1111-4111-8111-111111111111",
        "Prompt",
        1,
        "초급 중심",
        "",
    )
    second = PromptProfile(
        first.id,
        first.name,
        2,
        "중급 중심",
        "",
    )
    cache.lookup(
        _stage1_work(
            request_id="first",
            item_id="item-1",
            prompt_profile=first,
        )
    )
    cache.lookup(
        _stage1_work(
            request_id="second",
            item_id="item-2",
            prompt_profile=second,
        )
    )
    assert len(backend.detail_descriptors) == 2
    assert (
        backend.detail_descriptors[0].prompt_version
        != backend.detail_descriptors[1].prompt_version
    )
