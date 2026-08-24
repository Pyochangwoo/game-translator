from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime

from PySide6.QtCore import QDate, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor, QFont, QTextCharFormat
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCalendarWidget,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from game_translator.application.dashboard import (
    DashboardSnapshot,
    DashboardTranscriptEntry,
    DashboardVocabularyEntry,
    DashboardVocabularyOrigin,
)
from game_translator.domain.translation import LearningItemKind

_SENTENCE_ID_ROLE = Qt.ItemDataRole.UserRole


class LearningDashboardWidget(QWidget):
    """Read-only Phase 17 dashboard view with explicit background-work signals."""

    refresh_requested = Signal(object)
    difficult_sentence_requested = Signal(str)

    def __init__(
        self,
        *,
        initial_date: date | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        if initial_date is not None and (
            not isinstance(initial_date, date) or isinstance(initial_date, datetime)
        ):
            raise TypeError("initial_date must be a date or None.")
        self._snapshot: DashboardSnapshot | None = None
        self._difficult_sentence_ids: set[str] = set()
        self._pending_difficult_sentence_ids: set[str] = set()
        self._calendar_formats: set[date] = set()

        self.setObjectName("learningDashboard")
        root = QVBoxLayout(self)

        heading = QHBoxLayout()
        title = QLabel("학습 기록", self)
        title.setObjectName("learningDashboardTitle")
        title.setStyleSheet("font-size: 20px; font-weight: 700;")
        heading.addWidget(title)
        heading.addStretch(1)
        self.refresh_button = QPushButton("새로고침", self)
        self.refresh_button.setObjectName("learningDashboardRefreshButton")
        heading.addWidget(self.refresh_button)
        root.addLayout(heading)

        self.state_label = QLabel("학습 기록을 불러올 수 있습니다.", self)
        self.state_label.setObjectName("learningDashboardState")
        self.state_label.setTextFormat(Qt.TextFormat.PlainText)
        self.state_label.setWordWrap(True)
        root.addWidget(self.state_label)

        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        splitter.setObjectName("learningDashboardSplitter")
        root.addWidget(splitter, 1)

        calendar_group = QGroupBox("날짜 선택", splitter)
        calendar_group.setMinimumWidth(280)
        calendar_layout = QVBoxLayout(calendar_group)
        self.calendar = QCalendarWidget(calendar_group)
        self.calendar.setObjectName("learningDashboardCalendar")
        self.calendar.setGridVisible(True)
        if initial_date is not None:
            self.calendar.setSelectedDate(_to_qdate(initial_date))
        calendar_layout.addWidget(self.calendar)
        self.calendar_summary_label = QLabel(
            "표시된 날짜를 선택하면 기록을 조회합니다.",
            calendar_group,
        )
        self.calendar_summary_label.setObjectName("learningCalendarSummary")
        self.calendar_summary_label.setTextFormat(Qt.TextFormat.PlainText)
        self.calendar_summary_label.setWordWrap(True)
        calendar_layout.addWidget(self.calendar_summary_label)

        details = QWidget(splitter)
        details_layout = QVBoxLayout(details)
        details_layout.setContentsMargins(0, 0, 0, 0)

        self.summary_group = QGroupBox("Today 요약", details)
        summary_layout = QGridLayout(self.summary_group)
        self.sentence_count_label = self._add_metric(
            summary_layout,
            0,
            0,
            "문장",
            "learningSentenceCount",
        )
        self.session_count_label = self._add_metric(
            summary_layout,
            0,
            1,
            "세션",
            "learningSessionCount",
        )
        self.unknown_count_label = self._add_metric(
            summary_layout,
            0,
            2,
            "현재 모르는 항목",
            "learningUnknownCount",
        )
        self.difficult_count_label = self._add_metric(
            summary_layout,
            0,
            3,
            "어려운 문장",
            "learningDifficultCount",
        )
        details_layout.addWidget(self.summary_group)

        self.performance_group = QGroupBox("빠른 번역(FAST) 성능", details)
        performance_layout = QGridLayout(self.performance_group)
        self.average_latency_label = self._add_metric(
            performance_layout,
            0,
            0,
            "평균 지연",
            "learningFastAverage",
            initial="자료 없음",
        )
        self.p95_latency_label = self._add_metric(
            performance_layout,
            0,
            1,
            "P95 지연",
            "learningFastP95",
            initial="자료 없음",
        )
        self.cache_hit_label = self._add_metric(
            performance_layout,
            0,
            2,
            "Cache hit",
            "learningFastCacheHit",
            initial="자료 없음",
        )
        self.performance_sample_label = self._add_metric(
            performance_layout,
            0,
            3,
            "표본",
            "learningFastSamples",
            initial="0건",
        )
        details_layout.addWidget(self.performance_group)

        self.empty_label = QLabel(
            "선택한 날짜에 학습 기록이 없습니다.",
            details,
        )
        self.empty_label.setObjectName("learningDashboardEmpty")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setTextFormat(Qt.TextFormat.PlainText)
        self.empty_label.setStyleSheet(
            "background: #f8fafc; color: #475569; "
            "border: 1px solid #cbd5e1; padding: 12px;"
        )
        self.empty_label.setVisible(False)
        details_layout.addWidget(self.empty_label)

        self.tabs = QTabWidget(details)
        self.tabs.setObjectName("learningDashboardTabs")
        details_layout.addWidget(self.tabs, 1)
        self._build_history_tab()
        self._build_vocabulary_tab()
        self._build_difficult_tab()

        splitter.addWidget(calendar_group)
        splitter.addWidget(details)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([300, 760])

        self.refresh_button.clicked.connect(self._request_refresh)
        self.calendar.selectionChanged.connect(self._request_refresh)
        self.transcript_table.itemSelectionChanged.connect(
            self._update_difficult_button
        )
        self.add_difficult_button.clicked.connect(self._request_difficult_sentence)
        self._clear_tables()

    def selected_date(self) -> date:
        return _from_qdate(self.calendar.selectedDate())

    def select_date(self, selected_date: date, *, request_refresh: bool = False) -> None:
        if not isinstance(selected_date, date) or isinstance(selected_date, datetime):
            raise TypeError("selected_date must be a date.")
        with QSignalBlocker(self.calendar):
            self.calendar.setSelectedDate(_to_qdate(selected_date))
        if request_refresh:
            self._request_refresh()

    def bind_refresh(self, callback: Callable[[date], None]) -> None:
        if not callable(callback):
            raise TypeError("callback must be callable.")
        self.refresh_requested.connect(callback)

    def bind_add_difficult(self, callback: Callable[[str], None]) -> None:
        if not callable(callback):
            raise TypeError("callback must be callable.")
        self.difficult_sentence_requested.connect(callback)

    def set_loading(self, loading: bool) -> None:
        if not isinstance(loading, bool):
            raise TypeError("loading must be a boolean.")
        self.refresh_button.setEnabled(not loading)
        self.tabs.setEnabled(not loading)
        self.summary_group.setEnabled(not loading)
        self.performance_group.setEnabled(not loading)
        if loading:
            self.state_label.setStyleSheet("color: #1d4ed8;")
            self.state_label.setText("학습 기록을 불러오는 중입니다…")
        else:
            self.state_label.setStyleSheet("")
        self._update_difficult_button()

    def show_error(self, message: str) -> None:
        if not isinstance(message, str):
            raise TypeError("message must be a string.")
        if not message.strip():
            raise ValueError("message must contain non-whitespace text.")
        self.set_loading(False)
        self._pending_difficult_sentence_ids.clear()
        self.state_label.setStyleSheet("color: #b91c1c; font-weight: 600;")
        self.state_label.setText(f"학습 기록을 불러오지 못했습니다: {message}")
        self._update_difficult_button()

    def show_snapshot(self, snapshot: DashboardSnapshot) -> None:
        if not isinstance(snapshot, DashboardSnapshot):
            raise TypeError("snapshot must be a DashboardSnapshot.")
        self._snapshot = snapshot
        self._pending_difficult_sentence_ids.clear()
        self._difficult_sentence_ids = {
            entry.sentence_id
            for entry in (*snapshot.transcript, *snapshot.difficult_sentences)
            if entry.is_difficult
        }
        self.set_loading(False)
        self.select_date(snapshot.selected_day.local_date)
        self.state_label.setText(
            f"{snapshot.selected_day.local_date:%Y년 %m월 %d일} 학습 기록"
        )
        self._show_summary(snapshot)
        self._show_calendar(snapshot)
        self._show_sessions(snapshot)
        self._show_transcript(snapshot.transcript)
        self._show_vocabulary(snapshot.vocabulary)
        self._show_difficult(snapshot.difficult_sentences)
        has_content = any(
            (
                snapshot.summary.sentence_count,
                snapshot.summary.session_count,
                snapshot.summary.unknown_item_count,
                snapshot.summary.difficult_sentence_count,
                snapshot.performance.sample_count,
                len(snapshot.sessions),
                len(snapshot.transcript),
                len(snapshot.vocabulary),
                len(snapshot.difficult_sentences),
            )
        )
        self.empty_label.setVisible(not has_content)
        self.tabs.setVisible(has_content)
        self._update_difficult_button()

    def set_difficult_action_busy(
        self,
        sentence_id: str | None,
        busy: bool,
    ) -> None:
        if sentence_id is not None and (
            not isinstance(sentence_id, str) or not sentence_id.strip()
        ):
            raise ValueError("sentence_id must be non-empty text or None.")
        if not isinstance(busy, bool):
            raise TypeError("busy must be a boolean.")
        if sentence_id is None:
            if not busy:
                self._pending_difficult_sentence_ids.clear()
        elif busy:
            self._pending_difficult_sentence_ids.add(sentence_id)
        else:
            self._pending_difficult_sentence_ids.discard(sentence_id)
        self._update_difficult_button()

    def _build_history_tab(self) -> None:
        tab = QWidget(self.tabs)
        layout = QVBoxLayout(tab)
        self.sessions_table = _new_table(
            ("시작", "종료", "창 설정", "문장"),
            tab,
            object_name="learningSessionsTable",
            stretch_columns=(2,),
        )
        self.sessions_table.setMaximumHeight(180)
        layout.addWidget(QLabel("세션", tab))
        layout.addWidget(self.sessions_table)
        layout.addWidget(QLabel("대화 기록", tab))
        self.transcript_table = _new_table(
            ("시간", "창 설정", "영어 원문", "한국어 번역", "어려움"),
            tab,
            object_name="learningTranscriptTable",
            stretch_columns=(2, 3),
        )
        self.transcript_table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        layout.addWidget(self.transcript_table, 1)
        actions = QHBoxLayout()
        self.add_difficult_button = QPushButton("어려운 문장에 추가", tab)
        self.add_difficult_button.setObjectName("addDifficultSentenceButton")
        self.add_difficult_button.setEnabled(False)
        actions.addWidget(self.add_difficult_button)
        actions.addStretch(1)
        layout.addLayout(actions)
        self.tabs.addTab(tab, "세션·대화 기록")

    def _build_vocabulary_tab(self) -> None:
        tab = QWidget(self.tabs)
        layout = QVBoxLayout(tab)
        intro = QLabel(
            "직접 등장한 항목과 Stage 2에서 발견한 관련 표현을 구분해 표시합니다.",
            tab,
        )
        intro.setTextFormat(Qt.TextFormat.PlainText)
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.vocabulary_table = _new_table(
            (
                "시간",
                "발견 경로",
                "종류",
                "단어·표현",
                "문맥 뜻",
                "설명·차이",
                "현재 모름",
            ),
            tab,
            object_name="learningVocabularyTable",
            stretch_columns=(3, 4, 5),
        )
        layout.addWidget(self.vocabulary_table, 1)
        self.tabs.addTab(tab, "단어·표현")

    def _build_difficult_tab(self) -> None:
        tab = QWidget(self.tabs)
        layout = QVBoxLayout(tab)
        self.difficult_table = _new_table(
            ("시간", "창 설정", "영어 원문", "한국어 번역"),
            tab,
            object_name="learningDifficultTable",
            stretch_columns=(2, 3),
        )
        layout.addWidget(self.difficult_table, 1)
        self.tabs.addTab(tab, "어려운 문장")

    @staticmethod
    def _add_metric(
        layout: QGridLayout,
        row: int,
        column: int,
        title: str,
        object_name: str,
        *,
        initial: str = "0",
    ) -> QLabel:
        frame = QFrame()
        frame.setFrameShape(QFrame.Shape.StyledPanel)
        frame_layout = QVBoxLayout(frame)
        frame_layout.setContentsMargins(8, 6, 8, 6)
        title_label = QLabel(title, frame)
        title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title_label.setWordWrap(True)
        value_label = QLabel(initial, frame)
        value_label.setObjectName(object_name)
        value_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        value_label.setStyleSheet("font-size: 17px; font-weight: 700;")
        frame_layout.addWidget(title_label)
        frame_layout.addWidget(value_label)
        layout.addWidget(frame, row, column)
        layout.setColumnStretch(column, 1)
        return value_label

    def _request_refresh(self, _checked: bool = False) -> None:
        self.set_loading(True)
        self.refresh_requested.emit(self.selected_date())

    def _request_difficult_sentence(self, _checked: bool = False) -> None:
        sentence_id = self._selected_transcript_sentence_id()
        if sentence_id is None:
            return
        if sentence_id in self._difficult_sentence_ids:
            return
        if sentence_id in self._pending_difficult_sentence_ids:
            return
        self._pending_difficult_sentence_ids.add(sentence_id)
        self._update_difficult_button()
        self.difficult_sentence_requested.emit(sentence_id)

    def _selected_transcript_sentence_id(self) -> str | None:
        row = self.transcript_table.currentRow()
        item = self.transcript_table.item(row, 0) if row >= 0 else None
        if item is None:
            return None
        sentence_id = item.data(_SENTENCE_ID_ROLE)
        return sentence_id if isinstance(sentence_id, str) else None

    def _update_difficult_button(self) -> None:
        sentence_id = self._selected_transcript_sentence_id()
        already_difficult = sentence_id in self._difficult_sentence_ids
        pending = sentence_id in self._pending_difficult_sentence_ids
        enabled = (
            self.tabs.isEnabled()
            and sentence_id is not None
            and not already_difficult
            and not pending
        )
        self.add_difficult_button.setEnabled(enabled)
        if already_difficult:
            self.add_difficult_button.setText("이미 어려운 문장")
        elif pending:
            self.add_difficult_button.setText("추가하는 중…")
        else:
            self.add_difficult_button.setText("어려운 문장에 추가")

    def _show_summary(self, snapshot: DashboardSnapshot) -> None:
        summary = snapshot.summary
        performance = snapshot.performance
        self.sentence_count_label.setText(str(summary.sentence_count))
        self.session_count_label.setText(str(summary.session_count))
        self.unknown_count_label.setText(str(summary.unknown_item_count))
        self.difficult_count_label.setText(str(summary.difficult_sentence_count))
        self.average_latency_label.setText(
            _format_latency(performance.average_total_stage1_ms)
        )
        self.p95_latency_label.setText(
            _format_latency(performance.p95_total_stage1_ms)
        )
        self.cache_hit_label.setText(_format_ratio(performance.cache_hit_ratio))
        self.performance_sample_label.setText(f"{performance.sample_count}건")

    def _show_calendar(self, snapshot: DashboardSnapshot) -> None:
        for local_date in self._calendar_formats:
            self.calendar.setDateTextFormat(_to_qdate(local_date), QTextCharFormat())
        self._calendar_formats.clear()
        active_days = 0
        sentence_count = 0
        session_count = 0
        difficult_count = 0
        for entry in snapshot.calendar_days:
            if entry.sentence_count <= 0:
                continue
            local_date = entry.local_date
            text_format = QTextCharFormat()
            text_format.setFontWeight(QFont.Weight.Bold)
            text_format.setForeground(QColor("#1d4ed8"))
            self.calendar.setDateTextFormat(_to_qdate(local_date), text_format)
            self._calendar_formats.add(local_date)
            active_days += 1
            sentence_count += entry.sentence_count
            session_count += entry.session_count
            difficult_count += entry.difficult_sentence_count
        self.calendar_summary_label.setText(
            (
                f"이 달: 기록 {active_days}일 · {sentence_count}문장 · "
                f"{session_count}세션 · 어려움 {difficult_count}"
            )
            if active_days
            else "이 달에는 학습 기록이 없습니다."
        )

    def _show_sessions(self, snapshot: DashboardSnapshot) -> None:
        rows = [
            (
                _format_datetime(entry.started_at),
                "진행 중"
                if entry.ended_at is None
                else _format_datetime(entry.ended_at),
                entry.profile_name,
                str(entry.sentence_count),
            )
            for entry in snapshot.sessions
        ]
        _fill_table(self.sessions_table, rows)

    def _show_transcript(
        self,
        entries: tuple[DashboardTranscriptEntry, ...],
    ) -> None:
        self.transcript_table.setRowCount(len(entries))
        for row, entry in enumerate(entries):
            values = (
                _format_datetime(entry.created_at),
                entry.profile_name,
                entry.source_text,
                entry.translation,
                "예" if entry.is_difficult else "아니오",
            )
            for column, value in enumerate(values):
                item = _plain_item(value)
                if column == 0:
                    item.setData(_SENTENCE_ID_ROLE, entry.sentence_id)
                self.transcript_table.setItem(row, column, item)
        self.transcript_table.resizeRowsToContents()

    def _show_vocabulary(
        self,
        entries: tuple[DashboardVocabularyEntry, ...],
    ) -> None:
        rows = []
        for entry in entries:
            explanation = entry.explanation_in_context or ""
            if entry.origin is DashboardVocabularyOrigin.RELATED:
                related_parts = [
                    part
                    for part in (entry.relation_type, entry.difference)
                    if part
                ]
                if related_parts:
                    explanation = " · ".join(
                        part for part in (explanation, *related_parts) if part
                    )
            rows.append(
                (
                    _format_datetime(entry.created_at),
                    "직접 등장"
                    if entry.origin is DashboardVocabularyOrigin.DIRECT
                    else "관련 표현",
                    _learning_kind_label(entry.kind),
                    entry.surface_text,
                    entry.meaning_in_context,
                    explanation or "자료 없음",
                    "예" if entry.is_unknown else "아니오",
                )
            )
        _fill_table(self.vocabulary_table, rows)

    def _show_difficult(
        self,
        entries: tuple[DashboardTranscriptEntry, ...],
    ) -> None:
        rows = [
            (
                _format_datetime(entry.created_at),
                entry.profile_name,
                entry.source_text,
                entry.translation,
            )
            for entry in entries
        ]
        _fill_table(self.difficult_table, rows)

    def _clear_tables(self) -> None:
        for table in (
            self.sessions_table,
            self.transcript_table,
            self.vocabulary_table,
            self.difficult_table,
        ):
            table.setRowCount(0)


def _new_table(
    headers: tuple[str, ...],
    parent: QWidget,
    *,
    object_name: str,
    stretch_columns: tuple[int, ...],
) -> QTableWidget:
    table = QTableWidget(0, len(headers), parent)
    table.setObjectName(object_name)
    table.setHorizontalHeaderLabels(headers)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setAlternatingRowColors(True)
    table.setWordWrap(True)
    table.setTextElideMode(Qt.TextElideMode.ElideNone)
    table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
    table.verticalHeader().setVisible(False)
    header = table.horizontalHeader()
    for column in range(len(headers)):
        mode = (
            QHeaderView.ResizeMode.Stretch
            if column in stretch_columns
            else QHeaderView.ResizeMode.ResizeToContents
        )
        header.setSectionResizeMode(column, mode)
    return table


def _fill_table(table: QTableWidget, rows: list[tuple[str, ...]]) -> None:
    table.setRowCount(len(rows))
    for row, values in enumerate(rows):
        for column, value in enumerate(values):
            table.setItem(row, column, _plain_item(value))
    table.resizeRowsToContents()


def _plain_item(value: str) -> QTableWidgetItem:
    item = QTableWidgetItem(value)
    item.setTextAlignment(
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
    )
    return item


def _to_qdate(value: date) -> QDate:
    return QDate(value.year, value.month, value.day)


def _from_qdate(value: QDate) -> date:
    return date(value.year(), value.month(), value.day())


def _format_datetime(value: datetime) -> str:
    return value.astimezone().strftime("%Y-%m-%d %H:%M")


def _format_latency(value: float | None) -> str:
    return "자료 없음" if value is None else f"{value:.1f} ms"


def _format_ratio(value: float | None) -> str:
    return "자료 없음" if value is None else f"{value * 100:.1f}%"


def _learning_kind_label(kind: LearningItemKind) -> str:
    return "단어" if kind is LearningItemKind.WORD else "표현"


__all__ = ["LearningDashboardWidget"]
