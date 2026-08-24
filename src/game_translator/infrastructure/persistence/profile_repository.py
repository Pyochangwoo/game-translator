from __future__ import annotations

import json
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import Engine, delete, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from game_translator.domain.auto_translation import AutoTranslationSettings
from game_translator.domain.models import NormalizedRect, RegionType
from game_translator.domain.ocr import (
    OcrModelVariant,
    OcrPreprocessOptions,
    OcrRecognitionOptions,
)
from game_translator.domain.profile import GameProfile, OcrRegion
from game_translator.domain.text_source import (
    MelonDsCpu,
    MelonDsEndpoint,
    MelonDsMemoryBinding,
    RegionTextSource,
    TextSourceKind,
)
from game_translator.domain.window_matcher import WindowMatcher
from game_translator.infrastructure.persistence.models import (
    AppMetadata,
    AutoTranslationSettingsRecord,
    GameProfileRecord,
    GameRecord,
    OcrRegionRecord,
    ProfileTextSourceRecord,
    RegionTextSourceRecord,
)

ACTIVE_PROFILE_METADATA_KEY = "active_game_profile_id"


def _profile_id(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("profile_id must be a string UUID.")
    try:
        parsed = UUID(value)
    except (AttributeError, ValueError):
        raise ValueError("profile_id must be a canonical UUID.") from None
    if parsed.int == 0 or str(parsed) != value:
        raise ValueError("profile_id must be a non-nil canonical UUID.")
    return value


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class SqlAlchemyProfileRepository:
    def __init__(self, engine: Engine) -> None:
        if not isinstance(engine, Engine):
            raise TypeError("engine must be a SQLAlchemy Engine.")
        self._engine = engine

    def list(self) -> tuple[GameProfile, ...]:
        with Session(self._engine) as session:
            records = session.scalars(
                select(GameProfileRecord).order_by(
                    GameProfileRecord.name,
                    GameProfileRecord.id,
                )
            ).all()
            return tuple(self._load_record(session, record) for record in records)

    def get(self, profile_id: str) -> GameProfile | None:
        resolved_id = _profile_id(profile_id)
        with Session(self._engine) as session:
            record = session.get(GameProfileRecord, resolved_id)
            return None if record is None else self._load_record(session, record)

    def save(self, profile: GameProfile, *, make_active: bool = False) -> None:
        if not isinstance(profile, GameProfile):
            raise TypeError("profile must be GameProfile.")
        if not isinstance(make_active, bool):
            raise TypeError("make_active must be a boolean.")
        region_ids = tuple(region.id for region in profile.regions)
        with self._engine.begin() as connection:
            connection.exec_driver_sql("PRAGMA defer_foreign_keys=ON")
            previous_game_id = connection.execute(
                select(GameProfileRecord.game_id).where(
                    GameProfileRecord.id == profile.id
                )
            ).scalar_one_or_none()
            collision = connection.execute(
                select(OcrRegionRecord.id, OcrRegionRecord.game_profile_id)
                .where(OcrRegionRecord.id.in_(region_ids))
                .where(OcrRegionRecord.game_profile_id != profile.id)
                .limit(1)
            ).first()
            if collision is not None:
                raise ValueError("A Region ID already belongs to another Profile.")

            game_insert = sqlite_insert(GameRecord).values(
                id=profile.game_id,
                name=profile.game_name,
                created_at=profile.created_at,
            )
            connection.execute(
                game_insert.on_conflict_do_update(
                    index_elements=[GameRecord.id],
                    set_={"name": game_insert.excluded.name},
                )
            )

            profile_insert = sqlite_insert(GameProfileRecord).values(
                id=profile.id,
                game_id=profile.game_id,
                name=profile.name,
                process_name=profile.matcher.process_name,
                window_class=profile.matcher.window_class,
                title_pattern=profile.matcher.title_pattern,
                default_region_id=profile.default_region_id,
                created_at=profile.created_at,
                updated_at=profile.updated_at,
            )
            connection.execute(
                profile_insert.on_conflict_do_update(
                    index_elements=[GameProfileRecord.id],
                    set_={
                        "game_id": profile_insert.excluded.game_id,
                        "name": profile_insert.excluded.name,
                        "process_name": profile_insert.excluded.process_name,
                        "window_class": profile_insert.excluded.window_class,
                        "title_pattern": profile_insert.excluded.title_pattern,
                        "default_region_id": profile_insert.excluded.default_region_id,
                        "updated_at": profile_insert.excluded.updated_at,
                    },
                )
            )
            self._save_profile_text_source(connection, profile)
            self._save_auto_translation_settings(connection, profile)

            region_values = [
                _region_values(profile, region, display_order)
                for display_order, region in enumerate(profile.regions)
            ]
            region_insert = sqlite_insert(OcrRegionRecord).values(region_values)
            connection.execute(
                region_insert.on_conflict_do_update(
                    index_elements=[OcrRegionRecord.id],
                    set_={
                        "game_profile_id": region_insert.excluded.game_profile_id,
                        "name": region_insert.excluded.name,
                        "type": region_insert.excluded.type,
                        "normalized_x": region_insert.excluded.normalized_x,
                        "normalized_y": region_insert.excluded.normalized_y,
                        "normalized_width": region_insert.excluded.normalized_width,
                        "normalized_height": region_insert.excluded.normalized_height,
                        "enabled": region_insert.excluded.enabled,
                        "is_additional_target": (
                            region_insert.excluded.is_additional_target
                        ),
                        "ocr_model": region_insert.excluded.ocr_model,
                        "ocr_confidence_threshold": (
                            region_insert.excluded.ocr_confidence_threshold
                        ),
                        "ocr_scale": region_insert.excluded.ocr_scale,
                        "ocr_grayscale": (
                            region_insert.excluded.ocr_grayscale
                        ),
                        "ocr_contrast": (
                            region_insert.excluded.ocr_contrast
                        ),
                        "ocr_threshold": (
                            region_insert.excluded.ocr_threshold
                        ),
                        "ocr_sharpen": (
                            region_insert.excluded.ocr_sharpen
                        ),
                        "context_enabled": region_insert.excluded.context_enabled,
                        "overlay_anchor": region_insert.excluded.overlay_anchor,
                        "display_order": region_insert.excluded.display_order,
                        "updated_at": region_insert.excluded.updated_at,
                    },
                )
            )
            self._save_region_text_sources(connection, profile)
            connection.execute(
                delete(OcrRegionRecord)
                .where(OcrRegionRecord.game_profile_id == profile.id)
                .where(OcrRegionRecord.id.not_in(region_ids))
            )
            if previous_game_id is not None and previous_game_id != profile.game_id:
                self._delete_orphan_game(connection, previous_game_id)
            if make_active:
                self._write_active_profile_id(connection, profile.id)

    def delete(self, profile_id: str) -> bool:
        resolved_id = _profile_id(profile_id)
        with self._engine.begin() as connection:
            connection.exec_driver_sql("PRAGMA defer_foreign_keys=ON")
            game_id = connection.execute(
                select(GameProfileRecord.game_id).where(
                    GameProfileRecord.id == resolved_id
                )
            ).scalar_one_or_none()
            if game_id is None:
                return False
            active_id = connection.execute(
                select(AppMetadata.value).where(
                    AppMetadata.key == ACTIVE_PROFILE_METADATA_KEY
                )
            ).scalar_one_or_none()
            if active_id == resolved_id:
                connection.execute(
                    AppMetadata.__table__.update()
                    .where(AppMetadata.key == ACTIVE_PROFILE_METADATA_KEY)
                    .values(value="")
                )
            result = connection.execute(
                delete(GameProfileRecord).where(GameProfileRecord.id == resolved_id)
            )
            self._delete_orphan_game(connection, game_id)
            return result.rowcount == 1

    def get_active_profile_id(self) -> str | None:
        with self._engine.connect() as connection:
            value = connection.execute(
                select(AppMetadata.value).where(
                    AppMetadata.key == ACTIVE_PROFILE_METADATA_KEY
                )
            ).scalar_one_or_none()
        return None if not value else _profile_id(value)

    def set_active_profile_id(self, profile_id: str | None) -> None:
        resolved_id = None if profile_id is None else _profile_id(profile_id)
        with self._engine.begin() as connection:
            if resolved_id is not None:
                exists = connection.execute(
                    select(GameProfileRecord.id).where(
                        GameProfileRecord.id == resolved_id
                    )
                ).scalar_one_or_none()
                if exists is None:
                    raise ValueError("The active Profile must already exist.")
            self._write_active_profile_id(connection, resolved_id)

    @staticmethod
    def _load_record(
        session: Session,
        record: GameProfileRecord,
    ) -> GameProfile:
        game = session.get(GameRecord, record.game_id)
        if game is None:
            raise ValueError("Stored Profile refers to a missing Game.")
        region_records = session.scalars(
            select(OcrRegionRecord)
            .where(OcrRegionRecord.game_profile_id == record.id)
            .order_by(OcrRegionRecord.display_order, OcrRegionRecord.id)
        ).all()
        source_records = session.scalars(
            select(RegionTextSourceRecord).where(
                RegionTextSourceRecord.region_id.in_(
                    tuple(region.id for region in region_records)
                )
            )
        ).all()
        source_by_region_id = {
            source.region_id: source for source in source_records
        }
        endpoint_record = session.get(ProfileTextSourceRecord, record.id)
        auto_record = session.get(AutoTranslationSettingsRecord, record.id)
        return GameProfile(
            id=record.id,
            game_id=record.game_id,
            game_name=game.name,
            name=record.name,
            matcher=WindowMatcher(
                process_name=record.process_name,
                window_class=record.window_class,
                title_pattern=record.title_pattern,
            ),
            default_region_id=record.default_region_id,
            regions=tuple(
                _region_from_record(region, source_by_region_id.get(region.id))
                for region in region_records
            ),
            created_at=_utc(record.created_at),
            updated_at=_utc(record.updated_at),
            melon_ds_endpoint=(
                None
                if endpoint_record is None
                else _endpoint_from_record(endpoint_record)
            ),
            auto_translation=(
                AutoTranslationSettings()
                if auto_record is None
                else AutoTranslationSettings(
                    enabled=auto_record.enabled,
                    poll_interval_ms=auto_record.poll_interval_ms,
                    stability_ms=auto_record.stability_ms,
                    max_ocr_interval_ms=auto_record.max_ocr_interval_ms,
                )
            ),
        )

    @staticmethod
    def _save_auto_translation_settings(
        connection: Connection,
        profile: GameProfile,
    ) -> None:
        settings = profile.auto_translation
        settings_insert = sqlite_insert(AutoTranslationSettingsRecord).values(
            game_profile_id=profile.id,
            enabled=settings.enabled,
            poll_interval_ms=settings.poll_interval_ms,
            stability_ms=settings.stability_ms,
            max_ocr_interval_ms=settings.max_ocr_interval_ms,
            created_at=profile.created_at,
            updated_at=profile.updated_at,
        )
        connection.execute(
            settings_insert.on_conflict_do_update(
                index_elements=[AutoTranslationSettingsRecord.game_profile_id],
                set_={
                    "enabled": settings_insert.excluded.enabled,
                    "poll_interval_ms": settings_insert.excluded.poll_interval_ms,
                    "stability_ms": settings_insert.excluded.stability_ms,
                    "max_ocr_interval_ms": (
                        settings_insert.excluded.max_ocr_interval_ms
                    ),
                    "updated_at": settings_insert.excluded.updated_at,
                },
            )
        )

    @staticmethod
    def _save_profile_text_source(
        connection: Connection,
        profile: GameProfile,
    ) -> None:
        endpoint = profile.melon_ds_endpoint
        if endpoint is None:
            connection.execute(
                delete(ProfileTextSourceRecord).where(
                    ProfileTextSourceRecord.game_profile_id == profile.id
                )
            )
            return
        endpoint_insert = sqlite_insert(ProfileTextSourceRecord).values(
            game_profile_id=profile.id,
            kind=TextSourceKind.MELONDS_GDB.value,
            arm9_port=endpoint.arm9_port,
            arm7_port=endpoint.arm7_port,
            timeout_ms=endpoint.timeout_ms,
            expected_game_identity=endpoint.expected_game_identity,
            created_at=profile.created_at,
            updated_at=profile.updated_at,
        )
        connection.execute(
            endpoint_insert.on_conflict_do_update(
                index_elements=[ProfileTextSourceRecord.game_profile_id],
                set_={
                    "kind": endpoint_insert.excluded.kind,
                    "arm9_port": endpoint_insert.excluded.arm9_port,
                    "arm7_port": endpoint_insert.excluded.arm7_port,
                    "timeout_ms": endpoint_insert.excluded.timeout_ms,
                    "expected_game_identity": (
                        endpoint_insert.excluded.expected_game_identity
                    ),
                    "updated_at": endpoint_insert.excluded.updated_at,
                },
            )
        )

    @staticmethod
    def _save_region_text_sources(
        connection: Connection,
        profile: GameProfile,
    ) -> None:
        configured_regions = tuple(
            region
            for region in profile.regions
            if region.text_source.kind is TextSourceKind.MELONDS_GDB
        )
        configured_ids = tuple(region.id for region in configured_regions)
        for region in configured_regions:
            binding = region.text_source.melon_ds
            if binding is None:
                raise ValueError("MELONDS_GDB source is missing its memory binding.")
            source_insert = sqlite_insert(RegionTextSourceRecord).values(
                region_id=region.id,
                kind=TextSourceKind.MELONDS_GDB.value,
                cpu=binding.cpu.value,
                address=binding.address,
                pointer_offsets=json.dumps(
                    binding.pointer_offsets,
                    separators=(",", ":"),
                ),
                max_bytes=binding.max_bytes,
                decoder_id=binding.decoder_id,
                terminator=binding.terminator,
                fallback_to_ocr=region.text_source.fallback_to_ocr,
                created_at=profile.created_at,
                updated_at=profile.updated_at,
            )
            connection.execute(
                source_insert.on_conflict_do_update(
                    index_elements=[RegionTextSourceRecord.region_id],
                    set_={
                        "kind": source_insert.excluded.kind,
                        "cpu": source_insert.excluded.cpu,
                        "address": source_insert.excluded.address,
                        "pointer_offsets": source_insert.excluded.pointer_offsets,
                        "max_bytes": source_insert.excluded.max_bytes,
                        "decoder_id": source_insert.excluded.decoder_id,
                        "terminator": source_insert.excluded.terminator,
                        "fallback_to_ocr": source_insert.excluded.fallback_to_ocr,
                        "updated_at": source_insert.excluded.updated_at,
                    },
                )
            )
        delete_unconfigured = delete(RegionTextSourceRecord).where(
            RegionTextSourceRecord.region_id.in_(
                tuple(region.id for region in profile.regions)
            )
        )
        if configured_ids:
            delete_unconfigured = delete_unconfigured.where(
                RegionTextSourceRecord.region_id.not_in(configured_ids)
            )
        connection.execute(delete_unconfigured)

    @staticmethod
    def _delete_orphan_game(connection: Connection, game_id: str) -> None:
        connection.execute(
            delete(GameRecord)
            .where(GameRecord.id == game_id)
            .where(
                ~select(GameProfileRecord.id)
                .where(GameProfileRecord.game_id == game_id)
                .exists()
            )
        )

    @staticmethod
    def _write_active_profile_id(
        connection: Connection,
        profile_id: str | None,
    ) -> None:
        metadata_insert = sqlite_insert(AppMetadata).values(
            key=ACTIVE_PROFILE_METADATA_KEY,
            value="" if profile_id is None else profile_id,
        )
        connection.execute(
            metadata_insert.on_conflict_do_update(
                index_elements=[AppMetadata.key],
                set_={"value": metadata_insert.excluded.value},
            )
        )


def _region_values(
    profile: GameProfile,
    region: OcrRegion,
    display_order: int,
) -> dict[str, object]:
    preprocess = region.ocr_options.preprocess
    return {
        "id": region.id,
        "game_profile_id": profile.id,
        "name": region.name,
        "type": region.region_type.value,
        "normalized_x": region.rect.x,
        "normalized_y": region.rect.y,
        "normalized_width": region.rect.width,
        "normalized_height": region.rect.height,
        "enabled": region.enabled,
        "is_additional_target": region.is_additional_target,
        "ocr_model": region.ocr_options.model.value,
        "ocr_confidence_threshold": region.ocr_options.confidence_threshold,
        "ocr_scale": preprocess.scale,
        "ocr_grayscale": preprocess.grayscale,
        "ocr_contrast": preprocess.contrast,
        "ocr_threshold": preprocess.threshold,
        "ocr_sharpen": preprocess.sharpen,
        "context_enabled": region.context_enabled,
        "overlay_anchor": region.overlay_anchor,
        "display_order": display_order,
        "created_at": profile.created_at,
        "updated_at": profile.updated_at,
    }


def _endpoint_from_record(record: ProfileTextSourceRecord) -> MelonDsEndpoint:
    if record.kind != TextSourceKind.MELONDS_GDB.value:
        raise ValueError("Stored Profile text source kind is unsupported.")
    return MelonDsEndpoint(
        arm9_port=record.arm9_port,
        arm7_port=record.arm7_port,
        timeout_ms=record.timeout_ms,
        expected_game_identity=record.expected_game_identity,
    )


def _region_from_record(
    record: OcrRegionRecord,
    source_record: RegionTextSourceRecord | None,
) -> OcrRegion:
    return OcrRegion(
        id=record.id,
        name=record.name,
        region_type=RegionType(record.region_type),
        rect=NormalizedRect(
            x=record.normalized_x,
            y=record.normalized_y,
            width=record.normalized_width,
            height=record.normalized_height,
        ),
        enabled=record.enabled,
        is_additional_target=record.is_additional_target,
        ocr_options=OcrRecognitionOptions(
            model=OcrModelVariant(record.ocr_model),
            confidence_threshold=record.confidence_threshold,
            preprocess=OcrPreprocessOptions(
                scale=record.preprocess_scale,
                grayscale=record.preprocess_grayscale,
                contrast=record.preprocess_contrast,
                threshold=record.preprocess_threshold,
                sharpen=record.preprocess_sharpen,
            ),
        ),
        context_enabled=record.context_enabled,
        overlay_anchor=record.overlay_anchor,
        text_source=_region_text_source_from_record(source_record),
    )


def _region_text_source_from_record(
    record: RegionTextSourceRecord | None,
) -> RegionTextSource:
    if record is None:
        return RegionTextSource()
    if record.kind != TextSourceKind.MELONDS_GDB.value:
        raise ValueError("Stored Region text source kind is unsupported.")
    try:
        decoded_offsets = json.loads(record.pointer_offsets_json)
    except (TypeError, json.JSONDecodeError) as error:
        raise ValueError("Stored pointer offsets are not valid JSON.") from error
    if not isinstance(decoded_offsets, list):
        raise ValueError("Stored pointer offsets must be a JSON list.")
    return RegionTextSource(
        kind=TextSourceKind.MELONDS_GDB,
        melon_ds=MelonDsMemoryBinding(
            cpu=MelonDsCpu(record.cpu),
            address=record.address,
            pointer_offsets=tuple(decoded_offsets),
            max_bytes=record.max_bytes,
            decoder_id=record.decoder_id,
            terminator=bytes(record.terminator),
        ),
        fallback_to_ocr=record.fallback_to_ocr,
    )


__all__ = ["ACTIVE_PROFILE_METADATA_KEY", "SqlAlchemyProfileRepository"]
