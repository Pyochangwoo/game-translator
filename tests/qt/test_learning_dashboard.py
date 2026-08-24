from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHeaderView

from game_translator.application.dashboard import (
    DashboardCalendarDay,
    DashboardDayRange,
    DashboardPerformance,
    DashboardSessionEntry,
    DashboardSnapshot,
    DashboardSummary,
    DashboardTranscriptEntry,
    DashboardVocabularyEntry,
    DashboardVocabularyOrigin,
)
from game_translator.domain.models import RelatedRelation
from game_translator.domain.translation import LearningItemKind
from game_translator.presentation.qt.learning_dashboard import (
    LearningDashboardWidget,
)

SELECTED_DATE = date(2026, 8, 24)
START = datetime(2026, 8, 24, tzinfo=UTC)


def _snapshot() -> DashboardSnapshot:
    day = DashboardDayRange(SELECTED_DATE, START, START + timedelta(days=1))
    first = DashboardTranscriptEntry(
        "sentence-1",
        "session-1",
        "Pokémon Insurgence",
        "This is a deliberately long English sentence that must wrap inside the table.",
        "이 문장은 표 안에서 줄바꿈되어야 합니다.",
        START + timedelta(hours=1),
        False,
    )
    difficult = DashboardTranscriptEntry(
        "sentence-2",
        "session-1",
        "삭제된 창 설정",
        "The gate will not yield to brute force.",
        "그 문은 완력으로 열리지 않을 것이다.",
        START + timedelta(hours=2),
        True,
    )
    direct = DashboardVocabularyEntry(
        "sentence-item-1",
        first.sentence_id,
        "item-1",
        LearningItemKind.WORD,
        "deliberately",
        "의도적으로",
        None,
        DashboardVocabularyOrigin.DIRECT,
        True,
        None,
        None,
        first.created_at,
    )
    related = DashboardVocabularyEntry(
        "sentence-item-2",
        difficult.sentence_id,
        "item-2",
        LearningItemKind.EXPRESSION,
        "give way",
        "굴복하다",
        "압력이나 설득 때문에 저항을 멈춘다는 뜻입니다.",
        DashboardVocabularyOrigin.RELATED,
        False,
        RelatedRelation.ALTERNATIVE_EXPRESSION,
        "yield보다 일상적인 표현입니다.",
        difficult.created_at,
    )
    return DashboardSnapshot(
        day,
        DashboardSummary(2, 1, 1, 1),
        DashboardPerformance(512.5, 680.0, 0.5, 2),
        (
            DashboardCalendarDay(SELECTED_DATE - timedelta(days=1), 3, 1, 0),
            DashboardCalendarDay(SELECTED_DATE, 2, 1, 1),
        ),
        (
            DashboardSessionEntry(
                "session-1",
                None,
                "삭제된 창 설정",
                START,
                START + timedelta(hours=3),
                2,
            ),
        ),
        (difficult, first),
        (direct, related),
        (difficult,),
    )


def _empty_snapshot() -> DashboardSnapshot:
    return DashboardSnapshot(
        DashboardDayRange(SELECTED_DATE, START, START + timedelta(days=1)),
        DashboardSummary(0, 0, 0, 0),
        DashboardPerformance(None, None, None, 0),
        (),
        (),
        (),
        (),
        (),
    )


def test_dashboard_renders_summary_calendar_and_all_learning_tables(qtbot) -> None:
    widget = LearningDashboardWidget(initial_date=SELECTED_DATE)
    qtbot.addWidget(widget)
    widget.show_snapshot(_snapshot())

    assert widget.selected_date() == SELECTED_DATE
    assert widget.sentence_count_label.text() == "2"
    assert widget.session_count_label.text() == "1"
    assert widget.unknown_count_label.text() == "1"
    assert widget.difficult_count_label.text() == "1"
    assert widget.average_latency_label.text() == "512.5 ms"
    assert widget.p95_latency_label.text() == "680.0 ms"
    assert widget.cache_hit_label.text() == "50.0%"
    assert widget.performance_sample_label.text() == "2건"
    assert "5문장" in widget.calendar_summary_label.text()

    assert widget.sessions_table.rowCount() == 1
    assert widget.sessions_table.horizontalHeaderItem(2).text() == "창 설정"
    assert widget.sessions_table.item(0, 2).text() == "삭제된 창 설정"
    assert widget.transcript_table.rowCount() == 2
    assert "deliberately long" in widget.transcript_table.item(1, 2).text()
    assert widget.vocabulary_table.rowCount() == 2
    assert widget.vocabulary_table.item(0, 1).text() == "직접 등장"
    assert widget.vocabulary_table.item(1, 1).text() == "관련 표현"
    assert "ALTERNATIVE_EXPRESSION" in widget.vocabulary_table.item(1, 5).text()
    assert "일상적인 표현" in widget.vocabulary_table.item(1, 5).text()
    assert widget.difficult_table.rowCount() == 1
    assert widget.difficult_table.item(0, 2).text() == (
        "The gate will not yield to brute force."
    )
    assert widget.transcript_table.wordWrap()
    assert (
        widget.transcript_table.horizontalHeader().sectionResizeMode(2)
        is QHeaderView.ResizeMode.Stretch
    )
    assert not widget.empty_label.isVisible()


def test_dashboard_requests_refresh_and_suppresses_duplicate_difficult_actions(
    qtbot,
) -> None:
    widget = LearningDashboardWidget(initial_date=SELECTED_DATE)
    qtbot.addWidget(widget)
    widget.show_snapshot(_snapshot())
    refreshes: list[date] = []
    difficult_requests: list[str] = []
    widget.bind_refresh(refreshes.append)
    widget.bind_add_difficult(difficult_requests.append)

    qtbot.mouseClick(widget.refresh_button, Qt.MouseButton.LeftButton)
    assert refreshes == [SELECTED_DATE]
    assert "불러오는 중" in widget.state_label.text()
    assert not widget.refresh_button.isEnabled()

    widget.show_snapshot(_snapshot())
    widget.transcript_table.selectRow(1)
    assert widget.add_difficult_button.isEnabled()
    widget.add_difficult_button.click()
    assert difficult_requests == ["sentence-1"]
    assert not widget.add_difficult_button.isEnabled()
    assert "추가하는 중" in widget.add_difficult_button.text()
    widget.add_difficult_button.click()
    assert difficult_requests == ["sentence-1"]

    widget.set_difficult_action_busy("sentence-1", False)
    assert widget.add_difficult_button.isEnabled()
    widget.transcript_table.selectRow(0)
    assert not widget.add_difficult_button.isEnabled()
    assert widget.add_difficult_button.text() == "이미 어려운 문장"


def test_dashboard_exposes_empty_error_and_calendar_selection_states(qtbot) -> None:
    widget = LearningDashboardWidget(initial_date=SELECTED_DATE)
    qtbot.addWidget(widget)
    widget.show()
    widget.show_snapshot(_empty_snapshot())

    assert widget.empty_label.isVisible()
    assert not widget.tabs.isVisible()
    assert widget.average_latency_label.text() == "자료 없음"
    assert widget.p95_latency_label.text() == "자료 없음"
    assert widget.cache_hit_label.text() == "자료 없음"
    assert widget.calendar_summary_label.text() == "이 달에는 학습 기록이 없습니다."

    refreshes: list[date] = []
    widget.refresh_requested.connect(refreshes.append)
    next_date = SELECTED_DATE + timedelta(days=1)
    widget.select_date(next_date, request_refresh=True)
    assert refreshes == [next_date]
    assert "불러오는 중" in widget.state_label.text()

    widget.show_error("DB를 열 수 없습니다.")
    assert "DB를 열 수 없습니다." in widget.state_label.text()
    assert widget.refresh_button.isEnabled()
