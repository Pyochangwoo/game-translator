from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import textwrap

import pytest


@pytest.mark.windows
@pytest.mark.skipif(sys.platform != "win32", reason="Windows GDI가 필요합니다.")
def test_real_windows_client_capture_has_top_down_colors_and_reports_generic_smoke() -> None:
    script = textwrap.dedent(
        """
        import json
        import math

        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication, QFrame, QVBoxLayout, QWidget

        from game_translator.domain.models import GameWindow
        from game_translator.infrastructure.capture.windows_gdi import WindowsGdiCaptureProvider

        app = QApplication([])
        window = QWidget()
        layout = QVBoxLayout(window)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        top = QFrame()
        top.setStyleSheet("background-color: rgb(255, 0, 0)")
        bottom = QFrame()
        bottom.setStyleSheet("background-color: rgb(0, 0, 255)")
        layout.addWidget(top, 1)
        layout.addWidget(bottom, 1)
        window.setFixedSize(240, 120)
        window.show()
        QTest.qWait(300)

        hwnd = int(window.winId())
        target = GameWindow(
            window_id=hwnd,
            process_id=0,
            process_name="phase3-smoke.exe",
            window_class="QtWindow",
            title="Phase 3 GDI smoke",
            client_x=0,
            client_y=0,
            client_width=window.width(),
            client_height=window.height(),
            minimized=False,
        )
        provider = WindowsGdiCaptureProvider()

        for _ in range(3):
            provider.capture_client(target)
        frames = [provider.capture_client(target) for _ in range(100)]
        frame = frames[-1]

        def pixel(x, y):
            offset = y * frame.stride + x * 4
            return tuple(frame.data[offset : offset + 4])

        top_bgra = pixel(frame.width // 2, frame.height // 4)
        bottom_bgra = pixel(frame.width // 2, frame.height * 3 // 4)
        assert frame.width == 240
        assert frame.height == 120
        assert top_bgra[2] >= 240 and top_bgra[1] <= 15 and top_bgra[0] <= 15, top_bgra
        assert bottom_bgra[0] >= 240 and bottom_bgra[1] <= 15 and bottom_bgra[2] <= 15, bottom_bgra

        timings = sorted(item.capture_ms for item in frames)
        p95 = timings[math.ceil(0.95 * len(timings)) - 1]
        assert p95 <= 70.0, p95
        print(json.dumps({
            "width": frame.width,
            "height": frame.height,
            "top_bgra": top_bgra,
            "bottom_bgra": bottom_bgra,
            "generic_capture_p95_ms": p95,
            "samples": len(timings),
        }))
        window.close()
        app.processEvents()
        """
    )
    environment = os.environ.copy()
    environment.pop("QT_QPA_PLATFORM", None)

    completed = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        check=False,
        env=environment,
        text=True,
        timeout=30,
    )

    assert completed.returncode == 0, completed.stderr
    report = json.loads(completed.stdout.strip().splitlines()[-1])
    print(json.dumps(report, sort_keys=True))
    assert report["samples"] == 100
    # This protects the generic GDI implementation from a large regression.
    # Formal Phase 3 evidence still requires target-game fixtures and raw data.
    assert report["generic_capture_p95_ms"] <= 70.0
    assert math.isfinite(report["generic_capture_p95_ms"])
