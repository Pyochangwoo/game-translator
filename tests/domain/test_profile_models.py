from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from game_translator.domain import (
    GameProfile,
    MelonDsCpu,
    MelonDsEndpoint,
    MelonDsMemoryBinding,
    NormalizedRect,
    OcrRecognitionOptions,
    OcrRegion,
    RegionTextSource,
    RegionType,
    TextSourceKind,
)
from game_translator.domain.window_matcher import WindowMatcher

PROFILE_ID = "11111111-1111-4111-8111-111111111111"
GAME_ID = "22222222-2222-4222-8222-222222222222"
DEFAULT_ID = "33333333-3333-4333-8333-333333333333"
CHOICE_ID = "44444444-4444-4444-8444-444444444444"
BATTLE_ID = "55555555-5555-4555-8555-555555555555"


def _region(region_id: str, name: str, **overrides: object) -> OcrRegion:
    values: dict[str, object] = {
        "id": region_id,
        "name": name,
        "region_type": RegionType.DIALOGUE,
        "rect": NormalizedRect(0.1, 0.2, 0.6, 0.3),
        "enabled": True,
        "is_additional_target": False,
        "ocr_options": OcrRecognitionOptions(),
        "context_enabled": True,
    }
    values.update(overrides)
    return OcrRegion(**values)  # type: ignore[arg-type]


def _profile(
    *regions: OcrRegion,
    default_region_id: str = DEFAULT_ID,
    melon_ds_endpoint: MelonDsEndpoint | None = None,
) -> GameProfile:
    now = datetime(2026, 8, 22, 1, 2, 3, tzinfo=UTC)
    return GameProfile(
        id=PROFILE_ID,
        game_id=GAME_ID,
        game_name="Pokémon Insurgence",
        name="Insurgence",
        matcher=WindowMatcher("Game.exe", "RGSS Player", r"\AInsurgence\Z"),
        default_region_id=default_region_id,
        regions=regions or (_region(DEFAULT_ID, "Dialogue"),),
        created_at=now,
        updated_at=now,
        melon_ds_endpoint=melon_ds_endpoint,
    )


def test_automatic_regions_places_default_first_then_enabled_additional_in_order() -> None:
    choice = _region(
        CHOICE_ID,
        "Choice",
        region_type=RegionType.CHOICE,
        is_additional_target=True,
    )
    default = _region(DEFAULT_ID, "Dialogue")
    disabled_battle = _region(
        BATTLE_ID,
        "Battle",
        region_type=RegionType.BATTLE,
        enabled=False,
        is_additional_target=True,
    )
    profile = _profile(choice, disabled_battle, default)

    assert profile.default_region is default
    assert profile.automatic_regions == (default, choice)
    assert profile.region(CHOICE_ID) is choice


@pytest.mark.parametrize(
    "default_region",
    [
        _region(DEFAULT_ID, "Dialogue", enabled=False),
        _region(DEFAULT_ID, "Dialogue", is_additional_target=True),
    ],
)
def test_default_region_must_be_enabled_and_not_additional(
    default_region: OcrRegion,
) -> None:
    with pytest.raises(ValueError, match="default region"):
        _profile(default_region)


def test_profile_rejects_duplicate_region_identity_and_invalid_matcher() -> None:
    with pytest.raises(ValueError, match="names must be unique"):
        _profile(
            _region(DEFAULT_ID, "Dialogue"),
            _region(CHOICE_ID, "dialogue"),
        )

    with pytest.raises(ValueError, match="regular expression"):
        replace(
            _profile(),
            matcher=WindowMatcher("Game.exe", "RGSS Player", "["),
        )


def test_profile_requires_canonical_uuid_and_utc_timestamps() -> None:
    with pytest.raises(ValueError, match="canonical UUID"):
        replace(_profile(), id="not-a-uuid")
    with pytest.raises(ValueError, match="timezone-aware UTC"):
        replace(_profile(), updated_at=datetime(2026, 8, 22))


def test_profile_keeps_ocr_default_and_requires_endpoint_for_melonds_region() -> None:
    assert _profile().default_region.text_source.kind is TextSourceKind.SCREEN_OCR

    memory_source = RegionTextSource(
        kind=TextSourceKind.MELONDS_GDB,
        melon_ds=MelonDsMemoryBinding(
            cpu=MelonDsCpu.ARM9,
            address=0x02001000,
        ),
    )
    region = _region(DEFAULT_ID, "Dialogue", text_source=memory_source)

    with pytest.raises(ValueError, match="require a Profile melonDS endpoint"):
        _profile(region)

    with pytest.raises(ValueError, match="exact four-character NDS game code"):
        _profile(region, melon_ds_endpoint=MelonDsEndpoint())

    endpoint = MelonDsEndpoint(expected_game_identity="AB12")
    profile = _profile(region, melon_ds_endpoint=endpoint)
    assert profile.melon_ds_endpoint is endpoint
    assert profile.default_region.text_source is memory_source
