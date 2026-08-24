from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from game_translator.application.use_cases import ManageGameProfiles
from game_translator.domain import GameProfile, GameWindow, RegionType
from game_translator.domain.ocr import OcrModelVariant


class FakeProfileRepository:
    def __init__(self) -> None:
        self.profiles: dict[str, GameProfile] = {}
        self.active_id: str | None = None
        self.save_calls: list[tuple[GameProfile, bool]] = []

    def list(self) -> tuple[GameProfile, ...]:
        return tuple(self.profiles.values())

    def get(self, profile_id: str) -> GameProfile | None:
        return self.profiles.get(profile_id)

    def save(self, profile: GameProfile, *, make_active: bool = False) -> None:
        self.save_calls.append((profile, make_active))
        self.profiles[profile.id] = profile
        if make_active:
            self.active_id = profile.id

    def delete(self, profile_id: str) -> bool:
        deleted = self.profiles.pop(profile_id, None) is not None
        if deleted and self.active_id == profile_id:
            self.active_id = None
        return deleted

    def get_active_profile_id(self) -> str | None:
        return self.active_id

    def set_active_profile_id(self, profile_id: str | None) -> None:
        self.active_id = profile_id


def _window() -> GameWindow:
    return GameWindow(
        window_id=1,
        process_id=2,
        process_name="Game.exe",
        window_class="RGSS Player",
        title="Pokémon Insurgence",
        client_x=0,
        client_y=0,
        client_width=1280,
        client_height=720,
        minimized=False,
    )


def test_new_profile_is_a_pure_draft_and_save_updates_timestamp_and_active_id() -> None:
    repository = FakeProfileRepository()
    created = datetime(2026, 8, 22, 1, tzinfo=UTC)
    saved = datetime(2026, 8, 22, 2, tzinfo=UTC)
    clock_values = iter((created, saved))
    ids = iter(
        UUID(value)
        for value in (
            "11111111-1111-4111-8111-111111111111",
            "22222222-2222-4222-8222-222222222222",
            "33333333-3333-4333-8333-333333333333",
        )
    )
    manager = ManageGameProfiles(
        repository,
        clock=lambda: next(clock_values),
        uuid_factory=lambda: next(ids),
    )

    draft = manager.new_from_window(_window())

    assert repository.profiles == {}
    assert draft.created_at == draft.updated_at == created
    assert draft.default_region.region_type is RegionType.DIALOGUE
    assert draft.default_region.rect.width == draft.default_region.rect.height == 1
    assert draft.default_region.ocr_options.model is OcrModelVariant.TINY
    assert draft.default_region.ocr_options.confidence_threshold == 0.5
    assert draft.default_region.ocr_options.preprocess.scale == 1.5

    result = manager.save(draft)

    assert result.created_at == created
    assert result.updated_at == saved
    assert repository.profiles[result.id] == result
    assert repository.active_id == result.id
    assert repository.save_calls == [(result, True)]


def test_save_preserves_stored_creation_and_never_regresses_update_time() -> None:
    repository = FakeProfileRepository()
    draft_clock = datetime(2026, 8, 22, 1, tzinfo=UTC)
    ids = iter(
        UUID(value)
        for value in (
            "11111111-1111-4111-8111-111111111111",
            "22222222-2222-4222-8222-222222222222",
            "33333333-3333-4333-8333-333333333333",
        )
    )
    manager = ManageGameProfiles(
        repository,
        clock=lambda: draft_clock,
        uuid_factory=lambda: next(ids),
    )
    draft = manager.new_from_window(_window())
    existing = GameProfile(
        id=draft.id,
        game_id=draft.game_id,
        game_name=draft.game_name,
        name=draft.name,
        matcher=draft.matcher,
        default_region_id=draft.default_region_id,
        regions=draft.regions,
        created_at=datetime(2026, 8, 20, tzinfo=UTC),
        updated_at=datetime(2026, 8, 23, tzinfo=UTC),
    )
    repository.profiles[existing.id] = existing

    saved = manager.save(draft, make_active=False)

    assert saved.created_at == existing.created_at
    assert saved.updated_at == existing.updated_at
    assert repository.save_calls == [(saved, False)]
    assert repository.active_id is None


def test_delete_relies_on_the_repository_atomic_active_marker_contract() -> None:
    class DeleteOnlyRepository(FakeProfileRepository):
        def get_active_profile_id(self) -> str | None:
            raise AssertionError("delete must not perform a follow-up active read")

        def set_active_profile_id(self, profile_id: str | None) -> None:
            raise AssertionError("delete must not perform a follow-up active write")

    repository = DeleteOnlyRepository()
    manager = ManageGameProfiles(repository)
    profile = manager.new_from_window(_window())
    repository.profiles[profile.id] = profile
    repository.active_id = profile.id

    assert manager.delete(profile.id)
    assert repository.active_id is None
