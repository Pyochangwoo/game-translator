from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID, uuid4

from game_translator.application.ports.profile_repository import ProfileRepository
from game_translator.domain.models import GameWindow, NormalizedRect, RegionType
from game_translator.domain.ocr import (
    OcrModelVariant,
    OcrPreprocessOptions,
    OcrRecognitionOptions,
)
from game_translator.domain.profile import GameProfile, OcrRegion
from game_translator.domain.window_matcher import WindowMatcher

Clock = Callable[[], datetime]
UuidFactory = Callable[[], UUID]


class ProfileNotFoundError(LookupError):
    pass


def _utc_now() -> datetime:
    return datetime.now(UTC)


class ManageGameProfiles:
    def __init__(
        self,
        repository: ProfileRepository,
        *,
        clock: Clock = _utc_now,
        uuid_factory: UuidFactory = uuid4,
    ) -> None:
        self._repository = repository
        self._clock = clock
        self._uuid_factory = uuid_factory

    def create_from_window(
        self,
        window: GameWindow,
        *,
        game_name: str | None = None,
        profile_name: str | None = None,
        default_region_name: str = "Dialogue",
    ) -> GameProfile:
        return self.save(
            self.new_from_window(
                window,
                game_name=game_name,
                profile_name=profile_name,
                default_region_name=default_region_name,
            )
        )

    def new_from_window(
        self,
        window: GameWindow,
        *,
        game_name: str | None = None,
        profile_name: str | None = None,
        default_region_name: str = "Dialogue",
    ) -> GameProfile:
        if not isinstance(window, GameWindow):
            raise TypeError("window must be GameWindow.")
        resolved_game_name = window.title if game_name is None else game_name
        resolved_profile_name = (
            resolved_game_name if profile_name is None else profile_name
        )
        now = self._clock()
        default_region_id = str(self._uuid_factory())
        profile = GameProfile(
            id=str(self._uuid_factory()),
            game_id=str(self._uuid_factory()),
            game_name=resolved_game_name,
            name=resolved_profile_name,
            matcher=WindowMatcher.from_window(window),
            default_region_id=default_region_id,
            regions=(
                OcrRegion(
                    id=default_region_id,
                    name=default_region_name,
                    region_type=RegionType.DIALOGUE,
                    rect=NormalizedRect(x=0, y=0, width=1, height=1),
                    enabled=True,
                    is_additional_target=False,
                    ocr_options=OcrRecognitionOptions(
                        model=OcrModelVariant.TINY,
                        confidence_threshold=0.5,
                        preprocess=OcrPreprocessOptions(
                            scale=1.5,
                            grayscale=False,
                        ),
                    ),
                    context_enabled=True,
                ),
            ),
            created_at=now,
            updated_at=now,
        )
        return profile

    def list(self) -> tuple[GameProfile, ...]:
        return self._repository.list()

    def get(self, profile_id: str) -> GameProfile | None:
        return self._repository.get(profile_id)

    def get_active(self) -> GameProfile | None:
        profile_id = self._repository.get_active_profile_id()
        if profile_id is None:
            return None
        profile = self._repository.get(profile_id)
        if profile is None:
            self._repository.set_active_profile_id(None)
        return profile

    def save(self, profile: GameProfile, *, make_active: bool = True) -> GameProfile:
        if not isinstance(profile, GameProfile):
            raise TypeError("profile must be GameProfile.")
        existing = self._repository.get(profile.id)
        created_at = profile.created_at if existing is None else existing.created_at
        previous_updated_at = (
            profile.updated_at if existing is None else existing.updated_at
        )
        saved_profile = replace(
            profile,
            created_at=created_at,
            updated_at=max(self._clock(), previous_updated_at),
        )
        self._repository.save(saved_profile, make_active=make_active)
        return saved_profile

    def delete(self, profile_id: str) -> bool:
        # The repository owns deletion of the aggregate and its active marker
        # in one transaction. A follow-up read/write here would reintroduce a
        # partial-success window after the durable delete.
        return self._repository.delete(profile_id)

    def set_active(self, profile_id: str | None) -> None:
        if profile_id is not None and self._repository.get(profile_id) is None:
            raise ProfileNotFoundError(f"Profile does not exist: {profile_id}")
        self._repository.set_active_profile_id(profile_id)


__all__ = ["ManageGameProfiles", "ProfileNotFoundError"]
