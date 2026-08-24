from __future__ import annotations

import threading

import game_translator.bootstrap.application as application_module
from game_translator.application.dashboard import (
    DashboardPerformance,
    DashboardSnapshot,
    DashboardSummary,
)
from game_translator.infrastructure.config import AppPaths
from game_translator.presentation.qt.learning_dashboard_controller import (
    LearningDashboardController as RealLearningDashboardController,
)


def test_runtime_loads_dashboard_off_ui_and_stops_it_before_disposal(
    tmp_path,
    qtbot,
    monkeypatch,
) -> None:
    query_threads: list[int] = []
    close_results: list[bool] = []

    class RecordingRepository:
        def __init__(self, _engine) -> None:
            pass

        def load(self, request):
            query_threads.append(threading.get_ident())
            return DashboardSnapshot(
                selected_day=request.selected_day,
                summary=DashboardSummary(0, 0, 0, 0),
                performance=DashboardPerformance(None, None, None, 0),
                calendar_days=(),
                sessions=(),
                transcript=(),
                vocabulary=(),
                difficult_sentences=(),
            )

    class RecordingController(RealLearningDashboardController):
        def close(self) -> bool:
            result = super().close()
            close_results.append(result)
            return result

    monkeypatch.setattr(
        application_module,
        "SqlAlchemyDashboardRepository",
        RecordingRepository,
    )
    monkeypatch.setattr(
        application_module,
        "LearningDashboardController",
        RecordingController,
    )

    runtime = application_module.build_runtime(
        AppPaths.from_root(tmp_path / "phase17-runtime")
    )
    try:
        qtbot.waitUntil(
            lambda: "년" in runtime.window.learning_dashboard.state_label.text(),
            timeout=2_000,
        )
        assert query_threads
        assert all(thread_id != threading.get_ident() for thread_id in query_threads)
        assert runtime.window.learning_dashboard.sentence_count_label.text() == "0"
    finally:
        runtime.close()

    assert close_results == [True]
