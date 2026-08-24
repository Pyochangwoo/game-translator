from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from game_translator.application.overlay import (
    OverlayTarget,
    OverlayTranslationCard,
    OverlayView,
    next_interaction_mode,
    next_overlay_mode,
    overlay_screen_rect,
)
from game_translator.domain.models import GameWindow, NormalizedRect, RelatedRelation
from game_translator.domain.overlay import OverlayMode, OverlaySettings
from game_translator.domain.translation import (
    LearningItemKind,
    RegionSentenceCorrelation,
    RelatedItem,
    Stage1Item,
    Stage2Detail,
    TranslationCorrelation,
    TranslationStage,
)


def _settings(*, mode: OverlayMode = OverlayMode.VISIBLE) -> OverlaySettings:
    return OverlaySettings(
        id=str(uuid4()),
        profile_id=str(uuid4()),
        mode=mode,
        rect=NormalizedRect(x=0.1, y=0.6, width=0.8, height=0.3),
    )


def _window() -> GameWindow:
    return GameWindow(
        window_id=10,
        process_id=20,
        process_name="Game.exe",
        window_class="GameWindow",
        title="Game",
        client_x=-100,
        client_y=50,
        client_width=1000,
        client_height=600,
        minimized=False,
        dpi=144,
    )


def _card(
    region_id: str = "dialogue",
    *,
    item_ids: tuple[str, ...] = (),
    stage: TranslationStage = TranslationStage.STAGE_1,
) -> OverlayTranslationCard:
    correlation = TranslationCorrelation(
        request_id=f"request-{region_id}",
        capture_group_id="capture",
        session_id="session",
        stage=stage,
        regions=(
            RegionSentenceCorrelation(
                region_id,
                f"sentence-{region_id}",
                item_ids,
            ),
        ),
    )
    return OverlayTranslationCard(
        correlation=correlation,
        region_name="Dialogue",
        source_text="The lantern flickers.",
        translation="등불이 깜빡인다.",
    )


def test_overlay_geometry_is_relative_to_client_screen_rect() -> None:
    rect = overlay_screen_rect(_window(), _settings())

    assert (rect.x, rect.y, rect.width, rect.height) == (0, 410, 800, 180)


def test_overlay_modes_keep_visible_passive_and_interactive_distinct() -> None:
    assert next_overlay_mode(OverlayMode.HIDDEN) is OverlayMode.VISIBLE
    assert next_overlay_mode(OverlayMode.VISIBLE) is OverlayMode.HIDDEN
    assert next_interaction_mode(OverlayMode.VISIBLE) is OverlayMode.INTERACTIVE
    assert next_interaction_mode(OverlayMode.INTERACTIVE) is OverlayMode.VISIBLE
    assert next_overlay_mode(OverlayMode.DISABLED) is OverlayMode.VISIBLE


def test_overlay_view_rejects_duplicate_region_cards() -> None:
    card = _card()

    with pytest.raises(ValueError, match="unique Region IDs"):
        settings = _settings()
        target = OverlayTarget(
            settings.profile_id,
            datetime(2026, 8, 22, tzinfo=UTC),
            10,
            20,
            -100,
            50,
            1000,
            600,
            144,
        )
        OverlayView(settings, target, (card, card))


def test_overlay_card_rejects_control_text() -> None:
    card = _card()

    with pytest.raises(ValueError, match="control"):
        OverlayTranslationCard(
            card.correlation,
            card.region_name,
            card.source_text,
            "번역\x00누출",
        )


def test_overlay_target_rejects_moved_resized_or_dpi_changed_window() -> None:
    settings = _settings()
    target = OverlayTarget(
        settings.profile_id,
        datetime(2026, 8, 22, tzinfo=UTC),
        10,
        20,
        -100,
        50,
        1000,
        600,
        144,
    )

    assert target.matches_window(_window())
    assert not target.matches_window(replace(_window(), client_x=-99))
    assert not target.matches_window(replace(_window(), client_width=999))
    assert not target.matches_window(replace(_window(), dpi=96))


def test_overlay_card_allows_plain_multiline_translation() -> None:
    card = _card()

    multiline = OverlayTranslationCard(
        card.correlation,
        card.region_name,
        card.source_text,
        "첫 줄\n둘째 줄",
    )

    assert multiline.translation == "첫 줄\n둘째 줄"


def test_overlay_card_preserves_validated_stage1_and_stage2_lineage() -> None:
    base = _card(
        item_ids=("item-lantern",),
        stage=TranslationStage.STAGE_2,
    )
    item = Stage1Item(
        "item-lantern",
        LearningItemKind.WORD,
        "lantern",
        "등불",
    )
    detail = Stage2Detail(
        "item-lantern",
        "lantern",
        "휴대하는 등불을 뜻한다.",
        (
            RelatedItem(
                "lamp",
                "램프",
                RelatedRelation.NEAR_SYNONYM,
                "보다 일반적인 조명을 뜻한다.",
            ),
        ),
    )

    enriched = replace(
        base,
        stage1_items=(item,),
        stage2_details=(detail,),
    )

    assert enriched.stage1_items == (item,)
    assert enriched.stage2_details == (detail,)


def test_overlay_card_keeps_unknown_marks_immutable_and_within_stage1() -> None:
    card = _card(item_ids=("item-lantern",))
    item = Stage1Item(
        "item-lantern",
        LearningItemKind.WORD,
        "lantern",
        "등불",
    )

    marked = replace(
        card,
        stage1_items=(item,),
        marked_unknown_item_ids=frozenset((item.item_id,)),
    )

    assert marked.marked_unknown_item_ids == frozenset((item.item_id,))
    with pytest.raises(ValueError, match="belong to the Stage 1 card"):
        replace(marked, marked_unknown_item_ids=frozenset(("other-item",)))
    with pytest.raises(TypeError, match="frozenset"):
        replace(marked, marked_unknown_item_ids={item.item_id})


def test_overlay_card_allows_stage1_subset_of_allocated_correlation_ids() -> None:
    card = _card(item_ids=("item-lantern", "unused-candidate"))
    item = Stage1Item(
        "item-lantern",
        LearningItemKind.WORD,
        "lantern",
        "등불",
    )

    enriched = replace(card, stage1_items=(item,))

    assert enriched.stage1_items == (item,)


@pytest.mark.parametrize("include_detail", (False, True))
def test_overlay_card_rejects_enrichment_without_correlated_item_ids(
    include_detail: bool,
) -> None:
    card = _card()
    item = Stage1Item(
        "unallocated-item",
        LearningItemKind.WORD,
        "lantern",
        "등불",
    )
    detail = Stage2Detail(
        item.item_id,
        item.surface_text,
        "등불을 뜻한다.",
        (),
    )

    with pytest.raises(ValueError, match="without correlated item IDs"):
        replace(
            card,
            stage1_items=(item,),
            stage2_details=(detail,) if include_detail else (),
        )


def test_overlay_card_rejects_stage2_subset_of_correlation_ids() -> None:
    card = _card(
        item_ids=("item-1", "item-2"),
        stage=TranslationStage.STAGE_2,
    )
    item = Stage1Item(
        "item-1",
        LearningItemKind.WORD,
        "lantern",
        "등불",
    )
    detail = Stage2Detail(
        item.item_id,
        item.surface_text,
        "등불을 뜻한다.",
        (),
    )

    with pytest.raises(ValueError, match="card correlation exactly"):
        replace(card, stage1_items=(item,), stage2_details=(detail,))


@pytest.mark.parametrize(
    ("items", "details", "message"),
    (
        (
            (
                Stage1Item(
                    "item-1",
                    LearningItemKind.WORD,
                    "lantern",
                    "등불",
                ),
            ),
            (
                Stage2Detail("item-1", "lamp", "조명을 뜻한다.", ()),
            ),
            "surface text",
        ),
        (
            (
                Stage1Item(
                    "item-1",
                    LearningItemKind.WORD,
                    "lantern",
                    "등불",
                ),
            ),
            (
                Stage2Detail("item-1", "lantern", "등불을 뜻한다.", ()),
                Stage2Detail("item-1", "lantern", "등불을 뜻한다.", ()),
            ),
            "unique item IDs",
        ),
        (
            (
                Stage1Item(
                    "item-1",
                    LearningItemKind.WORD,
                    "lantern",
                    "등불",
                ),
            ),
            (
                Stage2Detail("item-2", "lantern", "등불을 뜻한다.", ()),
            ),
            "match every Stage 1 item ID",
        ),
    ),
)
def test_overlay_card_rejects_mismatched_or_duplicate_stage2_details(
    items: tuple[Stage1Item, ...],
    details: tuple[Stage2Detail, ...],
    message: str,
) -> None:
    card = _card(item_ids=("item-1",))

    with pytest.raises(ValueError, match=message):
        replace(card, stage1_items=items, stage2_details=details)
