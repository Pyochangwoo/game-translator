from __future__ import annotations

import json
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox

import game_translator.bootstrap.application as application_module
from game_translator.application.use_cases import ManageGameProfiles
from game_translator.bootstrap.application import build_runtime
from game_translator.domain.hotkey import HotkeyAction, HotkeyInvocation
from game_translator.domain.models import (
    Availability,
    CapabilityReport,
    CapabilityState,
    CapturedFrame,
    GameWindow,
    NormalizedRect,
)
from game_translator.domain.ocr import (
    OcrBounds,
    OcrLine,
    OcrModelVariant,
    OcrPreprocessOptions,
    OcrProviderResult,
    OcrRecognitionOptions,
)
from game_translator.domain.overlay import OverlayMode
from game_translator.domain.translation import TextDelta, TranslationStage
from game_translator.infrastructure.config import (
    AiProviderMode,
    AiSettings,
    AppPaths,
    AppSettings,
    JsonSettingsStore,
)
from game_translator.infrastructure.persistence import (
    SqlAlchemyLearningRepository,
    SqlAlchemyProfileRepository,
    create_sqlite_engine,
    initialize_database,
)


def _scalar(runtime, statement: str) -> int:
    with runtime.engine.connect() as connection:
        return int(connection.exec_driver_sql(statement).scalar_one())


def _rows(runtime, statement: str, parameters: tuple[object, ...]):
    with runtime.engine.connect() as connection:
        return tuple(
            tuple(row)
            for row in connection.exec_driver_sql(statement, parameters).all()
        )


def test_phase16_synthetic_mvp_wires_learning_and_cache_replay(
    tmp_path,
    qtbot,
    monkeypatch,
) -> None:
    paths = AppPaths.from_root(tmp_path / "phase16-mvp")
    paths.ensure()
    JsonSettingsStore(paths.config / "settings.json").save(
        AppSettings(
            minimize_to_tray=False,
            ai=AiSettings(
                provider_mode=AiProviderMode.OPENAI_COMPATIBLE_EXTERNAL,
                chat_completions_url=(
                    "http://127.0.0.1:18080/v1/chat/completions"
                ),
                model="phase16-rosetta",
                timeout_seconds=5.0,
            ),
        )
    )
    candidate = GameWindow(
        window_id=16_001,
        process_id=16_002,
        process_name="Phase16Game.exe",
        window_class="Phase16 Game Window",
        title="Phase 16 Synthetic Game",
        client_x=40,
        client_y=60,
        client_width=640,
        client_height=480,
        minimized=False,
    )
    engine = create_sqlite_engine(paths.data / AppSettings().database_filename)
    initialize_database(engine)
    profiles = ManageGameProfiles(SqlAlchemyProfileRepository(engine))
    draft = profiles.new_from_window(candidate, profile_name="Phase 16 Profile")
    saved = profiles.save(
        replace(
            draft,
            regions=(
                replace(
                    draft.default_region,
                    name="Dialogue",
                    rect=NormalizedRect(0, 0, 1, 1),
                    ocr_options=OcrRecognitionOptions(
                        model=OcrModelVariant.SMALL,
                        confidence_threshold=0.4,
                        preprocess=OcrPreprocessOptions(scale=1, grayscale=True),
                    ),
                ),
            ),
        )
    )
    engine.dispose()

    available = Availability(CapabilityState.AVAILABLE)
    unavailable = Availability(
        CapabilityState.UNAVAILABLE,
        "disabled for the synthetic integration scenario",
    )
    capabilities = CapabilityReport(available, available, unavailable, unavailable)
    capture_threads: list[int] = []
    ocr_threads: list[int] = []
    ai_threads: list[int] = []
    db_threads: list[int] = []
    requests: list[object] = []
    stage1_started = threading.Event()
    release_stage1 = threading.Event()
    stage2_started = threading.Event()
    release_stage2 = threading.Event()
    repository_clock = [datetime(2026, 8, 24, 12, tzinfo=UTC)]

    class RuntimeCatalog:
        def list_visible(self) -> tuple[GameWindow, ...]:
            return (candidate,)

    class RuntimeCaptureProvider:
        def capture_client(self, window: GameWindow) -> CapturedFrame:
            assert window == candidate
            capture_threads.append(threading.get_ident())
            return CapturedFrame(
                width=8,
                height=8,
                stride=32,
                data=b"\x10\x20\x30\xff" * 64,
                capture_ms=1,
            )

    class RuntimeOcrProvider:
        def recognize(self, _image, model: OcrModelVariant) -> OcrProviderResult:
            assert model is OcrModelVariant.SMALL
            ocr_threads.append(threading.get_ident())
            return OcrProviderResult(
                lines=(
                    OcrLine(
                        text="Open the gate.",
                        confidence=0.98,
                        bounds=OcrBounds(left=0, top=0, right=7, bottom=7),
                    ),
                ),
                ocr_ms=2,
            )

    class RuntimeStreamClient:
        def __init__(self, **_options: object) -> None:
            self.closed = False

        def stream(self, request, *, is_cancelled):
            assert not is_cancelled()
            requests.append(request)
            ai_threads.append(threading.get_ident())
            if request.json_schema is None:
                content = "문을 열어."
            elif request.correlation.stage is TranslationStage.STAGE_1:
                stage1_started.set()
                assert release_stage1.wait(timeout=5)
                item_id = request.correlation.regions[0].item_ids[0]
                content = json.dumps(
                    {
                        "regions": [
                            {
                                "translation": "문을 열어.",
                                "items": [
                                    {
                                        "item_id": item_id,
                                        "kind": "expression",
                                        "surface_text": "Open the gate",
                                        "meaning": "문을 열다",
                                    }
                                ],
                            }
                        ]
                    },
                    ensure_ascii=False,
                )
            else:
                stage2_started.set()
                assert release_stage2.wait(timeout=5)
                item_id = request.correlation.regions[0].item_ids[0]
                content = json.dumps(
                    {
                        "details": [
                            {
                                "item_id": item_id,
                                "surface_text": "Open the gate",
                                "explanation": "막혀 있는 문이나 통로를 열라는 표현이다.",
                                "related_items": [
                                    {
                                        "surface_text": "Unlock the gate",
                                        "meaning": "문의 잠금을 풀다",
                                        "relation": "ALTERNATIVE_EXPRESSION",
                                        "difference": "잠금 해제 동작을 더 분명히 말한다.",
                                    }
                                ],
                            }
                        ]
                    },
                    ensure_ascii=False,
                )
            yield TextDelta(request.correlation, content)

        def close(self) -> None:
            self.closed = True

        def __enter__(self):
            return self

        def __exit__(self, _exc_type, _exc_value, _traceback) -> None:
            self.close()

    class RuntimeOverlayStyleAdapter:
        def apply(self, _window_id: int, *, click_through: bool) -> None:
            assert isinstance(click_through, bool)

        def show_no_activate(self, _window_id: int) -> None:
            return None

    class RuntimeSelectorInput:
        def start(self) -> None:
            return None

        def activate(self, _handler) -> None:
            return None

        def deactivate(self) -> None:
            return None

        def close(self) -> None:
            return None

    class RuntimeTrayController:
        def __init__(self, *_args) -> None:
            return None

        def start(self) -> bool:
            return False

        def stop(self) -> None:
            return None

    def build_learning_repository(runtime_engine):
        repository = SqlAlchemyLearningRepository(
            runtime_engine,
            clock=lambda: repository_clock[0],
        )
        for method_name in (
            "record_fast",
            "commit_enrichment",
            "append_event",
            "lookup_cache",
            "store_cache",
            "lookup_detail_cache",
            "store_detail_cache",
        ):
            operation = getattr(repository, method_name)

            def observed_operation(*args, _operation=operation, **kwargs):
                db_threads.append(threading.get_ident())
                return _operation(*args, **kwargs)

            setattr(repository, method_name, observed_operation)
        return repository

    monkeypatch.setattr(
        application_module.SystemNativeCapabilities,
        "inspect",
        lambda _self: capabilities,
    )
    monkeypatch.setattr(
        application_module,
        "create_window_catalog",
        lambda _capabilities: RuntimeCatalog(),
    )
    monkeypatch.setattr(
        application_module,
        "create_capture_provider",
        lambda _capabilities: RuntimeCaptureProvider(),
    )
    monkeypatch.setattr(
        application_module,
        "_phase6_ocr_modules_available",
        lambda: (True, ""),
    )
    monkeypatch.setattr(
        application_module.PaddleOcrCapabilities,
        "inspect",
        lambda _self: available,
    )
    monkeypatch.setattr(
        application_module,
        "create_ocr_provider",
        lambda _availability, **_kwargs: RuntimeOcrProvider(),
    )
    monkeypatch.setattr(
        application_module,
        "OpenAiCompatibleStreamClient",
        RuntimeStreamClient,
    )
    monkeypatch.setattr(
        application_module,
        "WindowsOverlayStyleAdapter",
        RuntimeOverlayStyleAdapter,
    )
    monkeypatch.setattr(
        application_module,
        "WindowsRegionSelectorInputSource",
        RuntimeSelectorInput,
    )
    monkeypatch.setattr(
        application_module,
        "TrayController",
        RuntimeTrayController,
    )
    monkeypatch.setattr(
        application_module,
        "SqlAlchemyLearningRepository",
        build_learning_repository,
    )

    runtime = build_runtime(paths)
    try:
        qtbot.waitUntil(
            lambda: runtime.presenter._active_profile == saved
            and runtime.presenter._tracker.current == candidate
            and runtime.presenter._active_task is None
            and runtime.window.translate_test_button.isEnabled()
        )
        runtime.presenter._poll_timer.stop()

        def overlay_card():
            view = runtime.window.translation_overlay.view
            if view is None or len(view.cards) != 1:
                return None
            return view.cards[0]

        def plain_overlay_ready() -> bool:
            card = overlay_card()
            return (
                stage1_started.is_set()
                and card is not None
                and card.translation == "문을 열어."
                and not card.provisional
                and not card.stage1_items
                and not card.stage2_details
            )

        runtime.window.translate_test_button.click()
        assert runtime.presenter._active_task is not None
        first_task = runtime.presenter._active_task
        qtbot.waitUntil(
            lambda: not first_task.is_alive
            and runtime.presenter._active_task is None
            and runtime.window.translate_test_button.isEnabled()
            and _scalar(
                runtime,
                "SELECT COUNT(*) FROM translation_requests "
                "WHERE request_type = 'FAST' AND status = 'SUCCEEDED'",
            )
            == 1
            and plain_overlay_ready(),
            timeout=5_000,
        )
        assert not runtime.presenter._overlay_runtime_failed
        plain_card = overlay_card()
        assert plain_card is not None
        assert plain_card.source_text == "Open the gate."

        release_stage1.set()
        qtbot.waitUntil(
            lambda: overlay_card() is not None
            and len(overlay_card().stage1_items) == 1
            and not overlay_card().stage2_details,
            timeout=5_000,
        )
        qtbot.waitUntil(stage2_started.is_set, timeout=5_000)
        first_card = overlay_card()
        assert first_card is not None
        first_item_id = first_card.stage1_items[0].item_id
        first_sentence_id = first_card.correlation.regions[0].sentence_id

        if runtime.presenter._overlay_settings.mode is OverlayMode.HIDDEN:
            runtime.presenter.toggle_overlay_visibility()
        if runtime.presenter._overlay_settings.mode is not OverlayMode.INTERACTIVE:
            runtime.presenter.toggle_overlay_interaction()
        qtbot.waitUntil(
            lambda: runtime.presenter._overlay_settings.mode
            is OverlayMode.INTERACTIVE
        )
        checkbox = runtime.window.translation_overlay.findChild(
            QCheckBox,
            "learningItemCheck",
        )
        assert checkbox is not None
        qtbot.mouseClick(checkbox, Qt.MouseButton.LeftButton)

        release_stage2.set()
        qtbot.waitUntil(
            lambda: overlay_card() is not None
            and len(overlay_card().stage2_details) == 1,
            timeout=5_000,
        )
        qtbot.waitUntil(
            lambda: _scalar(
                runtime,
                "SELECT COUNT(*) FROM learning_events "
                "WHERE event_type = 'MARKED_UNKNOWN'",
            )
            == 1
            and _scalar(runtime, "SELECT COUNT(*) FROM learning_item_relations") == 1,
            timeout=5_000,
        )
        assert _rows(
            runtime,
            "SELECT direct.id, direct.sentence_id, marked.sentence_learning_item_id, "
            "relation.source_sentence_id "
            "FROM sentence_learning_items AS direct "
            "JOIN learning_events AS marked "
            "ON marked.sentence_learning_item_id = direct.id "
            "AND marked.event_type = 'MARKED_UNKNOWN' "
            "JOIN learning_item_relations AS relation "
            "ON relation.source_learning_item_id = direct.learning_item_id "
            "AND relation.source_sentence_id = direct.sentence_id "
            "WHERE direct.id = ?",
            (first_item_id,),
        ) == (
            (
                first_item_id,
                first_sentence_id,
                first_item_id,
                first_sentence_id,
            ),
        )

        first_request_count = len(requests)
        repository_clock[0] += timedelta(seconds=2)
        runtime.presenter.dispatch_hotkey(
            HotkeyInvocation(HotkeyAction.RESET_CONTEXT)
        )
        qtbot.waitUntil(
            lambda: runtime.presenter._active_task is None
            and runtime.window.translate_test_button.isEnabled()
        )
        runtime.presenter.translate_connected_game()
        assert runtime.presenter._active_task is not None
        second_task = runtime.presenter._active_task
        qtbot.waitUntil(
            lambda: not second_task.is_alive
            and runtime.presenter._active_task is None
            and runtime.window.translate_test_button.isEnabled()
            and _scalar(
                runtime,
                "SELECT COUNT(*) FROM performance_metrics WHERE cache_hit = 1",
            )
            >= 1,
            timeout=5_000,
        )
        qtbot.waitUntil(
            lambda: overlay_card() is not None
            and len(overlay_card().stage2_details) == 1
            and overlay_card().stage1_items[0].item_id != first_item_id,
            timeout=5_000,
        )
        second_card = overlay_card()
        assert second_card is not None
        second_item_id = second_card.stage1_items[0].item_id
        second_sentence_id = second_card.correlation.regions[0].sentence_id

        assert len(requests) == first_request_count == 3
        assert second_sentence_id != first_sentence_id
        assert runtime.window.translation_preview_label.text() == "문을 열어."
        assert _scalar(
            runtime,
            "SELECT COUNT(*) FROM translation_requests "
            "WHERE request_type = 'STRUCTURED_STAGE_1' AND status = 'SUCCEEDED'",
        ) == 2
        assert _scalar(
            runtime,
            "SELECT COUNT(*) FROM translation_requests "
            "WHERE request_type = 'STRUCTURED_STAGE_2' AND status = 'SUCCEEDED'",
        ) == 2
        assert _scalar(runtime, "SELECT COUNT(*) FROM learning_item_relations") == 2
        assert _rows(
            runtime,
            "SELECT direct.id, direct.sentence_id, relation.source_sentence_id "
            "FROM sentence_learning_items AS direct "
            "JOIN learning_item_relations AS relation "
            "ON relation.source_learning_item_id = direct.learning_item_id "
            "AND relation.source_sentence_id = direct.sentence_id "
            "WHERE direct.id = ?",
            (second_item_id,),
        ) == ((second_item_id, second_sentence_id, second_sentence_id),)
        assert len(capture_threads) == len(ocr_threads) == 2
        assert capture_threads and ocr_threads and ai_threads and db_threads
        ui_thread = threading.get_ident()
        assert all(thread_id != ui_thread for thread_id in capture_threads)
        assert all(thread_id != ui_thread for thread_id in ocr_threads)
        assert all(thread_id != ui_thread for thread_id in ai_threads)
        assert all(thread_id != ui_thread for thread_id in db_threads)
    finally:
        release_stage1.set()
        release_stage2.set()
        runtime.close()
