from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import sys
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic

from PySide6.QtCore import QEventLoop, QRect, QRectF, Qt, qVersion
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPixmap,
)
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from game_translator.application.use_cases import CaptureGameRegion, CaptureResult
from game_translator.domain.models import (
    GameWindow,
    NormalizedRect,
    PixelFormat,
    PixelRect,
)
from game_translator.infrastructure.capture import WindowsGdiCaptureProvider

CANVAS_WIDTH = 1280
CANVAS_HEIGHT = 720
WARM_UP_COUNT = 3
SAMPLE_COUNT = 100
CAPTURE_P95_TARGET_MS = 70.0

SPEAKER = "ARCHIVIST MYRA"
DIALOGUE_LINES = (
    "The moonlit trail to Astra Grove is sealed tonight.",
    "Take the lantern path, and keep your compass close.",
)
CHOICES = (
    "Ask about the observatory",
    "Follow the lantern path",
    "Leave",
)

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BACKGROUND = REPOSITORY_ROOT / "tests" / "assets" / "synthetic_dialogue_background.png"

REGIONS = {
    "speaker": QRect(88, 410, 330, 54),
    "dialogue_panel": QRect(64, 438, 1152, 218),
    "dialogue_line_1": QRect(104, 480, 1072, 48),
    "dialogue_line_2": QRect(104, 528, 1072, 48),
    "choices_panel": QRect(748, 54, 468, 286),
    "choice_1": QRect(776, 82, 412, 64),
    "choice_2": QRect(776, 162, 412, 64),
    "choice_3": QRect(776, 242, 412, 64),
}

TEXT_DRAW_RECTS = {
    "speaker": REGIONS["speaker"].adjusted(20, 0, -16, 0),
    "dialogue_line_1": REGIONS["dialogue_line_1"],
    "dialogue_line_2": REGIONS["dialogue_line_2"],
    "choice_1": REGIONS["choice_1"].adjusted(20, 0, -18, 0),
    "choice_2": REGIONS["choice_2"].adjusted(20, 0, -18, 0),
    "choice_3": REGIONS["choice_3"].adjusted(20, 0, -18, 0),
}

TEXT_DRAW_CONTRACT = (
    ("choice_1", "choices", CHOICES[0]),
    ("choice_2", "choices", CHOICES[1]),
    ("choice_3", "choices", CHOICES[2]),
    ("speaker", "speaker", SPEAKER),
    ("dialogue_line_1", "dialogue_lines", DIALOGUE_LINES[0]),
    ("dialogue_line_2", "dialogue_lines", DIALOGUE_LINES[1]),
)

SMOKE_CROPS = {
    "dialogue_text": NormalizedRect(x=0.05, y=0.60, width=0.90, height=0.30),
    "choices": NormalizedRect(x=0.575, y=0.05, width=0.375, height=0.45),
}

EXPECTED_CROP_RECTS = {
    "dialogue_text": PixelRect(x=64, y=432, width=1152, height=216),
    "choices": PixelRect(x=736, y=36, width=480, height=324),
}


class SyntheticDialogueWindow(QWidget):
    def __init__(self, background_path: Path) -> None:
        window_flags = (
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
        )
        super().__init__(None, window_flags)
        self._background = QPixmap(str(background_path))
        if self._background.isNull():
            raise ValueError(f"배경 이미지를 열 수 없습니다: {background_path}")

        self.speaker = SPEAKER
        self.dialogue_lines = DIALOGUE_LINES
        self.choices = CHOICES
        self._speaker_font = QFont("Segoe UI", 17, QFont.Weight.DemiBold)
        self._dialogue_font = QFont("Segoe UI", 24, QFont.Weight.Medium)
        self._choice_font = QFont("Segoe UI", 18, QFont.Weight.DemiBold)
        self._painted_text: dict[str, list[str]] = {
            "speaker": [],
            "dialogue_lines": [],
            "choices": [],
        }
        self._paint_trace: list[dict[str, object]] = []

        self.setObjectName("syntheticDialogueGame")
        self.setWindowTitle("Synthetic Dialogue Capture Smoke")
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setFixedSize(CANVAS_WIDTH, CANVAS_HEIGHT)

    def rendered_text(self) -> dict[str, object]:
        return {
            "speaker": self._painted_text["speaker"][0]
            if self._painted_text["speaker"]
            else None,
            "dialogue_lines": list(self._painted_text["dialogue_lines"]),
            "choices": list(self._painted_text["choices"]),
        }

    def paint_trace(self) -> list[dict[str, object]]:
        return [dict(entry) for entry in self._paint_trace]

    def _draw_traced_text(
        self,
        painter: QPainter,
        rect: QRect,
        alignment: Qt.AlignmentFlag,
        text: str,
        group: str,
        region_id: str,
    ) -> None:
        self._painted_text[group].append(text)
        self._paint_trace.append(
            {
                "region_id": region_id,
                "group": group,
                "rect": {
                    "x": rect.x(),
                    "y": rect.y(),
                    "width": rect.width(),
                    "height": rect.height(),
                },
                "text": text,
            }
        )
        painter.drawText(rect, alignment, text)

    def text_fit_assertions(self) -> dict[str, bool]:
        entries = (
            ("speaker", self._speaker_font, self.speaker, REGIONS["speaker"]),
            (
                "dialogue_line_1",
                self._dialogue_font,
                self.dialogue_lines[0],
                REGIONS["dialogue_line_1"],
            ),
            (
                "dialogue_line_2",
                self._dialogue_font,
                self.dialogue_lines[1],
                REGIONS["dialogue_line_2"],
            ),
            ("choice_1", self._choice_font, self.choices[0], REGIONS["choice_1"]),
            ("choice_2", self._choice_font, self.choices[1], REGIONS["choice_2"]),
            ("choice_3", self._choice_font, self.choices[2], REGIONS["choice_3"]),
        )
        assertions: dict[str, bool] = {}
        for name, font, text, region in entries:
            metrics = QFontMetrics(font)
            assertions[name] = (
                metrics.horizontalAdvance(text) <= region.width() - 32
                and metrics.height() <= region.height()
            )
        return assertions

    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        self._painted_text = {"speaker": [], "dialogue_lines": [], "choices": []}
        self._paint_trace = []
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )
        painter.scale(self.width() / CANVAS_WIDTH, self.height() / CANVAS_HEIGHT)
        painter.drawPixmap(
            QRect(0, 0, CANVAS_WIDTH, CANVAS_HEIGHT),
            self._background,
            self._background.rect(),
        )

        self._draw_choices(painter)
        self._draw_dialogue(painter)
        painter.end()

    def _draw_dialogue(self, painter: QPainter) -> None:
        panel = QPainterPath()
        panel.addRoundedRect(QRectF(REGIONS["dialogue_panel"]), 22, 22)
        painter.fillPath(panel, QColor(10, 17, 29, 232))
        painter.setPen(QColor(140, 197, 220, 210))
        painter.drawPath(panel)

        speaker = QPainterPath()
        speaker.addRoundedRect(QRectF(REGIONS["speaker"]), 14, 14)
        painter.fillPath(speaker, QColor(24, 64, 79, 248))
        painter.setPen(QColor(169, 230, 244))
        painter.drawPath(speaker)
        painter.setFont(self._speaker_font)
        painter.setPen(QColor(226, 249, 255))
        self._draw_traced_text(
            painter,
            TEXT_DRAW_RECTS["speaker"],
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self.speaker,
            "speaker",
            "speaker",
        )

        painter.setFont(self._dialogue_font)
        painter.setPen(QColor(248, 247, 237))
        for line, region_name in zip(
            self.dialogue_lines,
            ("dialogue_line_1", "dialogue_line_2"),
            strict=True,
        ):
            self._draw_traced_text(
                painter,
                REGIONS[region_name],
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                line,
                "dialogue_lines",
                region_name,
            )

        painter.setPen(QColor(111, 156, 174, 150))
        painter.drawLine(104, 591, 1176, 591)
        painter.setBrush(QColor(139, 214, 232))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(104, 611, 9, 9)

    def _draw_choices(self, painter: QPainter) -> None:
        panel = QPainterPath()
        panel.addRoundedRect(QRectF(REGIONS["choices_panel"]), 22, 22)
        painter.fillPath(panel, QColor(8, 15, 25, 218))
        painter.setPen(QColor(113, 154, 173, 190))
        painter.drawPath(panel)

        painter.setFont(self._choice_font)
        for index, choice in enumerate(self.choices, start=1):
            region = REGIONS[f"choice_{index}"]
            item = QPainterPath()
            item.addRoundedRect(QRectF(region), 13, 13)
            if index == 2:
                painter.fillPath(item, QColor(44, 101, 118, 242))
                painter.setPen(QColor(174, 236, 246))
            else:
                painter.fillPath(item, QColor(18, 30, 43, 236))
                painter.setPen(QColor(87, 121, 137, 210))
            painter.drawPath(item)
            painter.setPen(QColor(244, 247, 242))
            self._draw_traced_text(
                painter,
                TEXT_DRAW_RECTS[f"choice_{index}"],
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                choice,
                "choices",
                f"choice_{index}",
            )


@dataclass(slots=True)
class CaptureBatch:
    warmup_count: int = 0
    sample_count: int = 0
    sample_capture_ms: list[float] = field(default_factory=list)
    unique_frame_hashes: set[str] = field(default_factory=set)
    final_result: CaptureResult | None = None
    crops: dict[str, CaptureResult] = field(default_factory=dict)
    worker_thread_id: int | None = None
    error: BaseException | None = None


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _normalized_region(rect: QRect) -> dict[str, object]:
    return {
        "pixel": {
            "x": rect.x(),
            "y": rect.y(),
            "width": rect.width(),
            "height": rect.height(),
        },
        "normalized": {
            "x": round(rect.x() / CANVAS_WIDTH, 8),
            "y": round(rect.y() / CANVAS_HEIGHT, 8),
            "width": round(rect.width() / CANVAS_WIDTH, 8),
            "height": round(rect.height() / CANVAS_HEIGHT, 8),
        },
    }


def _pixel_region(rect: QRect) -> dict[str, int]:
    return {
        "x": rect.x(),
        "y": rect.y(),
        "width": rect.width(),
        "height": rect.height(),
    }


def _expected_paint_trace() -> list[dict[str, object]]:
    return [
        {
            "region_id": region_id,
            "group": group,
            "rect": _pixel_region(TEXT_DRAW_RECTS[region_id]),
            "text": text,
        }
        for region_id, group, text in TEXT_DRAW_CONTRACT
    ]


def _nearest_rank_p95(values: list[float]) -> float:
    if not values:
        raise ValueError("P95를 계산하려면 표본이 필요합니다.")
    ordered = sorted(values)
    return ordered[math.ceil(0.95 * len(ordered)) - 1]


def _validate_full_capture(result: CaptureResult, label: str) -> None:
    frame = result.frame
    if (frame.width, frame.height) != (CANVAS_WIDTH, CANVAS_HEIGHT):
        raise AssertionError(f"{label}: 캡처 크기가 올바르지 않습니다.")
    if frame.pixel_format is not PixelFormat.BGRA8:
        raise AssertionError(f"{label}: BGRA8 프레임이 아닙니다.")
    if frame.stride != CANVAS_WIDTH * PixelFormat.BGRA8.bytes_per_pixel:
        raise AssertionError(f"{label}: stride가 올바르지 않습니다.")
    if result.black_frame:
        raise AssertionError(f"{label}: 검은 프레임으로 판정되었습니다.")


def _force_native_client_size(
    window: SyntheticDialogueWindow,
    app: QApplication,
    win32gui: object,
) -> tuple[int, int]:
    for _ in range(5):
        left, top, right, bottom = win32gui.GetClientRect(int(window.winId()))
        width = int(right - left)
        height = int(bottom - top)
        if (width, height) == (CANVAS_WIDTH, CANVAS_HEIGHT):
            return width, height
        if width <= 0 or height <= 0:
            raise RuntimeError("합성 창의 Client Area 크기를 읽을 수 없습니다.")
        logical_width = max(1, round(window.width() * CANVAS_WIDTH / width))
        logical_height = max(1, round(window.height() * CANVAS_HEIGHT / height))
        window.setFixedSize(logical_width, logical_height)
        window.repaint()
        app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
        QTest.qWait(50)
    left, top, right, bottom = win32gui.GetClientRect(int(window.winId()))
    actual = (int(right - left), int(bottom - top))
    raise RuntimeError(
        f"Client Area를 {CANVAS_WIDTH}x{CANVAS_HEIGHT}로 맞추지 못했습니다: {actual}"
    )


def _capture_batch_off_ui_thread(
    window: GameWindow,
    app: QApplication,
) -> CaptureBatch:
    batch = CaptureBatch()
    finished = threading.Event()

    def capture() -> None:
        batch.worker_thread_id = threading.get_ident()
        try:
            use_case = CaptureGameRegion(WindowsGdiCaptureProvider())
            for index in range(WARM_UP_COUNT):
                result = use_case.execute(window)
                _validate_full_capture(result, f"warm-up {index}")
                batch.warmup_count += 1
            for index in range(SAMPLE_COUNT):
                result = use_case.execute(window)
                _validate_full_capture(result, f"표본 {index}")
                batch.sample_count += 1
                batch.sample_capture_ms.append(result.capture_ms)
                batch.unique_frame_hashes.add(hashlib.sha256(result.frame.data).hexdigest())
                batch.final_result = result
            for name, region in SMOKE_CROPS.items():
                batch.crops[name] = use_case.execute(window, region)
        except BaseException as error:  # propagated after the UI loop keeps repainting
            batch.error = error
        finally:
            finished.set()

    worker = threading.Thread(
        target=capture,
        name="synthetic-dialogue-capture",
        daemon=True,
    )
    worker.start()
    deadline = monotonic() + 60
    while not finished.wait(0.01):
        app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 10)
        if monotonic() >= deadline:
            raise TimeoutError("합성 화면 캡처가 60초 안에 끝나지 않았습니다.")
    worker.join(timeout=1)
    app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
    if batch.error is not None:
        raise batch.error
    if worker.is_alive():
        raise RuntimeError("합성 화면 캡처 작업이 종료되지 않았습니다.")
    return batch


def _save_frame_png(frame: CaptureResult, output_path: Path) -> None:
    captured = frame.frame
    image = QImage(
        captured.data,
        captured.width,
        captured.height,
        captured.stride,
        QImage.Format.Format_ARGB32,
    ).copy()
    image = image.convertToFormat(QImage.Format.Format_RGB32)
    with NamedTemporaryFile(
        dir=output_path.parent,
        prefix=f".{output_path.stem}-",
        suffix=".png",
        delete=False,
    ) as temporary:
        temporary_path = Path(temporary.name)
    try:
        if not image.save(str(temporary_path), "PNG"):
            raise OSError(f"PNG를 저장하지 못했습니다: {output_path}")
        reopened = QImage(str(temporary_path))
        if reopened.isNull() or (reopened.width(), reopened.height()) != (
            CANVAS_WIDTH,
            CANVAS_HEIGHT,
        ):
            raise RuntimeError("저장된 PNG의 크기 검증에 실패했습니다.")
        temporary_path.replace(output_path)
    finally:
        temporary_path.unlink(missing_ok=True)


def _write_report_atomic(output_path: Path, report: dict[str, object]) -> None:
    with NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        newline="\n",
        dir=output_path.parent,
        prefix=f".{output_path.stem}-",
        suffix=".json",
        delete=False,
    ) as temporary:
        temporary_path = Path(temporary.name)
        json.dump(report, temporary, ensure_ascii=False, indent=2)
        temporary.write("\n")
        temporary.flush()
        os.fsync(temporary.fileno())
    try:
        temporary_path.replace(output_path)
    finally:
        temporary_path.unlink(missing_ok=True)


def _validate_output_paths(background: Path, image: Path, report: Path) -> None:
    pairs = (
        (background, image, "출력 PNG는 원본 배경과 달라야 합니다."),
        (background, report, "출력 JSON은 원본 배경과 달라야 합니다."),
        (image, report, "PNG와 JSON 출력 경로는 서로 달라야 합니다."),
    )
    for left, right, message in pairs:
        if left.resolve() == right.resolve():
            raise ValueError(message)
        try:
            same_existing_file = left.exists() and right.exists() and left.samefile(right)
        except OSError as error:
            raise ValueError(f"출력 경로의 파일 identity를 확인할 수 없습니다: {error}") from error
        if same_existing_file:
            raise ValueError(message)
    if image.suffix.lower() != ".png":
        raise ValueError("--output-image 경로는 .png 확장자여야 합니다.")
    if report.suffix.lower() != ".json":
        raise ValueError("--output-report 경로는 .json 확장자여야 합니다.")


def generate(background: Path, output_image: Path, output_report: Path) -> dict[str, object]:
    if sys.platform != "win32":
        raise RuntimeError("이 도구는 실제 Windows 데스크톱의 GDI 캡처 전용입니다.")
    if not background.is_file():
        raise FileNotFoundError(f"원본 배경 이미지가 없습니다: {background}")
    _validate_output_paths(background, output_image, output_report)
    output_image.parent.mkdir(parents=True, exist_ok=True)
    output_report.parent.mkdir(parents=True, exist_ok=True)

    background_sha_before = _sha256_file(background)
    os.environ.pop("QT_QPA_PLATFORM", None)
    app = QApplication.instance()
    owns_application = app is None
    app = app or QApplication([])
    if app.platformName().lower() in {"offscreen", "minimal"}:
        raise RuntimeError("실제 Windows desktop Qt platform이 필요합니다.")
    ui_thread_id = threading.get_ident()

    window: SyntheticDialogueWindow | None = None
    try:
        import win32gui

        window = SyntheticDialogueWindow(background)
        window.move(24, 24)
        window.show()
        window.raise_()
        window.activateWindow()
        app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 100)
        QTest.qWait(300)
        client_width, client_height = _force_native_client_size(window, app, win32gui)
        window.repaint()
        app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 100)
        QTest.qWait(150)

        expected_text = {
            "speaker": SPEAKER,
            "dialogue_lines": list(DIALOGUE_LINES),
            "choices": list(CHOICES),
        }
        rendered_text = window.rendered_text()
        if rendered_text != expected_text:
            raise AssertionError("Qt에 전달된 영어 텍스트가 고정 계약과 다릅니다.")
        expected_paint_trace = _expected_paint_trace()
        paint_trace = window.paint_trace()
        if paint_trace != expected_paint_trace:
            raise AssertionError("Qt drawText의 문자열·영역·개수 계약이 올바르지 않습니다.")
        text_fit = window.text_fit_assertions()
        if not all(text_fit.values()):
            raise AssertionError(f"텍스트가 지정 UI 영역을 벗어납니다: {text_fit}")

        window_id = int(window.winId())
        client_x, client_y = win32gui.ClientToScreen(window_id, (0, 0))
        dpi_reader = getattr(win32gui, "GetDpiForWindow", None)
        dpi = int(dpi_reader(window_id)) if dpi_reader is not None else 96
        target = GameWindow(
            window_id=window_id,
            process_id=os.getpid(),
            process_name=Path(sys.executable).name,
            window_class=str(win32gui.GetClassName(window_id)),
            title=str(win32gui.GetWindowText(window_id)),
            client_x=int(client_x),
            client_y=int(client_y),
            client_width=client_width,
            client_height=client_height,
            minimized=False,
            dpi=dpi,
        )

        batch = _capture_batch_off_ui_thread(target, app)
        if batch.worker_thread_id == ui_thread_id:
            raise AssertionError("GDI 캡처가 Qt UI thread에서 실행되었습니다.")
        if batch.warmup_count != WARM_UP_COUNT or batch.sample_count != SAMPLE_COUNT:
            raise AssertionError("warm-up 또는 측정 표본 수가 올바르지 않습니다.")
        if batch.final_result is None:
            raise AssertionError("최종 캡처 표본이 없습니다.")
        if set(batch.crops) != set(SMOKE_CROPS):
            raise AssertionError("정규화 ROI crop 결과가 누락되었습니다.")

        for name, crop_result in batch.crops.items():
            expected_rect = EXPECTED_CROP_RECTS[name]
            crop_frame = crop_result.frame
            if crop_result.pixel_rect != expected_rect:
                raise AssertionError(
                    f"{name}: pixel crop이 올바르지 않습니다: "
                    f"expected={expected_rect}, actual={crop_result.pixel_rect}"
                )
            if (crop_frame.width, crop_frame.height) != (
                expected_rect.width,
                expected_rect.height,
            ):
                raise AssertionError(f"{name}: crop frame 크기가 올바르지 않습니다.")
            if crop_frame.pixel_format is not PixelFormat.BGRA8:
                raise AssertionError(f"{name}: crop frame이 BGRA8이 아닙니다.")
            if crop_frame.stride != expected_rect.width * PixelFormat.BGRA8.bytes_per_pixel:
                raise AssertionError(f"{name}: crop stride가 올바르지 않습니다.")
            if crop_result.black_frame:
                raise AssertionError(f"{name}: 전체 Client가 검은 프레임으로 오판되었습니다.")

        timings = batch.sample_capture_ms
        p95_ms = _nearest_rank_p95(timings)
        if p95_ms > CAPTURE_P95_TARGET_MS:
            raise AssertionError(
                f"Generic GDI smoke P95가 {CAPTURE_P95_TARGET_MS:.1f}ms를 초과했습니다: "
                f"{p95_ms:.3f}ms"
            )

        final_result = batch.final_result
        frame_sha256 = hashlib.sha256(final_result.frame.data).hexdigest()
        _save_frame_png(final_result, output_image)
        background_sha_after = _sha256_file(background)
        if background_sha_after != background_sha_before:
            raise AssertionError("원본 배경 이미지가 실행 중 변경되었습니다.")

        report: dict[str, object] = {
            "schema_version": 1,
            "generated_at_utc": datetime.now(UTC).isoformat(),
            "artifact_type": "synthetic_dialogue_capture_smoke",
            "gate": {
                "classification": "SYNTHETIC_NON_GATE",
                "generic_windows_gdi_smoke": "PASS",
                "phase_0_actual_fixture_gate": "NOT_EVALUATED",
                "phase_3_target_game_gate": "NOT_EVALUATED",
                "reason": (
                    "Qt가 렌더링한 합성 창은 실제 Pokemon 게임 캡처 또는 번역 품질 "
                    "Gate 증거가 아닙니다."
                ),
            },
            "environment": {
                "platform": platform.platform(),
                "python": platform.python_version(),
                "qt": qVersion(),
                "qt_platform": app.platformName(),
                "ui_thread_id": ui_thread_id,
                "capture_thread_id": batch.worker_thread_id,
            },
            "source_background": {
                "path": str(background.resolve()),
                "sha256_before": background_sha_before,
                "sha256_after": background_sha_after,
                "unchanged": background_sha_before == background_sha_after,
                "source_pixel_size": _background_size(background),
            },
            "window": {
                "hwnd": target.window_id,
                "process_id": target.process_id,
                "process_name": target.process_name,
                "class_name": target.window_class,
                "title": target.title,
                "client_x": target.client_x,
                "client_y": target.client_y,
                "client_width": target.client_width,
                "client_height": target.client_height,
                "dpi": target.dpi,
            },
            "text": {
                "expected": expected_text,
                "rendered": rendered_text,
                "exact_match": rendered_text == expected_text,
                "fits_regions": text_fit,
                "expected_paint_trace": expected_paint_trace,
                "paint_trace": paint_trace,
                "paint_trace_exact_match": paint_trace == expected_paint_trace,
            },
            "ui_regions": {
                name: _normalized_region(rect) for name, rect in REGIONS.items()
            },
            "capture": {
                "provider": "WindowsGdiCaptureProvider",
                "pixel_format": final_result.frame.pixel_format.value,
                "width": final_result.frame.width,
                "height": final_result.frame.height,
                "stride": final_result.frame.stride,
                "warm_up_count": WARM_UP_COUNT,
                "sample_count": SAMPLE_COUNT,
                "raw_capture_ms": timings,
                "p95_method": "nearest-rank",
                "p95_rank": math.ceil(0.95 * len(timings)),
                "nearest_rank_p95_ms": p95_ms,
                "p95_target_ms": CAPTURE_P95_TARGET_MS,
                "black_frame": final_result.black_frame,
                "all_samples_non_black": True,
                "region_crops": {
                    name: {
                        "normalized": {
                            "x": SMOKE_CROPS[name].x,
                            "y": SMOKE_CROPS[name].y,
                            "width": SMOKE_CROPS[name].width,
                            "height": SMOKE_CROPS[name].height,
                        },
                        "pixel": {
                            "x": result.pixel_rect.x,
                            "y": result.pixel_rect.y,
                            "width": result.pixel_rect.width,
                            "height": result.pixel_rect.height,
                        },
                        "stride": result.frame.stride,
                        "crop_ms": result.crop_ms,
                        "frame_bgra_sha256": hashlib.sha256(result.frame.data).hexdigest(),
                    }
                    for name, result in batch.crops.items()
                },
            },
            "artifacts": {
                "output_image": str(output_image.resolve()),
                "output_report": str(output_report.resolve()),
                "frame_bgra_sha256": frame_sha256,
                "unique_sample_frame_sha256_count": len(batch.unique_frame_hashes),
                "output_png_sha256": _sha256_file(output_image),
            },
        }
        _write_report_atomic(output_report, report)
        background_sha_final = _sha256_file(background)
        if background_sha_final != background_sha_before:
            raise AssertionError("보고서 저장 후 원본 배경 이미지가 변경되었습니다.")
        return report
    finally:
        if window is not None:
            window.close()
            window.deleteLater()
            app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
        if owns_application:
            app.quit()


def _background_size(background: Path) -> list[int]:
    image = QImage(str(background))
    if image.isNull():
        raise ValueError(f"배경 이미지 크기를 읽을 수 없습니다: {background}")
    return [image.width(), image.height()]


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Windows 전용: Qt 합성 게임 대화 화면을 실제 GDI로 캡처하고 "
            "PNG와 non-gate smoke JSON을 생성합니다."
        )
    )
    parser.add_argument(
        "--background",
        type=Path,
        default=DEFAULT_BACKGROUND,
        help=f"원본 배경 PNG (기본값: {DEFAULT_BACKGROUND})",
    )
    parser.add_argument("--output-image", type=Path, required=True)
    parser.add_argument("--output-report", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if sys.platform != "win32":
        parser.error("이 도구는 실제 Windows 데스크톱에서만 실행할 수 있습니다.")
    report = generate(args.background, args.output_image, args.output_report)
    summary = {
        "image": report["artifacts"]["output_image"],
        "report": report["artifacts"]["output_report"],
        "samples": report["capture"]["sample_count"],
        "nearest_rank_p95_ms": report["capture"]["nearest_rank_p95_ms"],
        "gate": report["gate"]["classification"],
    }
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
