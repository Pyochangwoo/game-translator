from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
BACKGROUND_PATH = REPOSITORY_ROOT / "tests" / "assets" / "synthetic_dialogue_background.png"
BACKGROUND_SHA256 = "af39af5c5955743d964fa82452d37c54dc267ea447dbf94edf2841a2e2713de3"


def _crop_bgra(
    frame: bytes,
    *,
    frame_width: int,
    x: int,
    y: int,
    width: int,
    height: int,
) -> bytes:
    frame_stride = frame_width * 4
    crop_stride = width * 4
    return b"".join(
        frame[(row * frame_stride) + (x * 4) : (row * frame_stride) + (x * 4) + crop_stride]
        for row in range(y, y + height)
    )


def _bright_pixel_count(image: Image.Image, rect: dict[str, int]) -> int:
    crop = image.crop(
        (
            rect["x"],
            rect["y"],
            rect["x"] + rect["width"],
            rect["y"] + rect["height"],
        )
    ).convert("RGB")
    pixels = crop.tobytes()
    return sum(
        red + green + blue > 630
        for red, green, blue in zip(pixels[0::3], pixels[1::3], pixels[2::3], strict=True)
    )


@pytest.mark.windows
@pytest.mark.skipif(sys.platform != "win32", reason="Windows GDI가 필요합니다.")
def test_synthetic_dialogue_scene_runs_through_real_gdi_capture(
    tmp_path: Path,
) -> None:
    output_image = tmp_path / "synthetic-dialogue.png"
    output_report = tmp_path / "synthetic-dialogue.json"
    environment = os.environ.copy()
    environment.pop("QT_QPA_PLATFORM", None)

    completed = subprocess.run(
        [
            sys.executable,
            str(REPOSITORY_ROOT / "tools" / "generate_synthetic_dialogue_fixture.py"),
            "--output-image",
            str(output_image),
            "--output-report",
            str(output_report),
        ],
        cwd=REPOSITORY_ROOT,
        capture_output=True,
        check=False,
        env=environment,
        text=True,
        timeout=45,
    )

    assert completed.returncode == 0, completed.stderr
    summary = json.loads(completed.stdout.strip().splitlines()[-1])
    report = json.loads(output_report.read_text(encoding="utf-8"))

    assert summary["gate"] == "SYNTHETIC_NON_GATE"
    assert report["gate"] == {
        "classification": "SYNTHETIC_NON_GATE",
        "generic_windows_gdi_smoke": "PASS",
        "phase_0_actual_fixture_gate": "NOT_EVALUATED",
        "phase_3_target_game_gate": "NOT_EVALUATED",
        "reason": (
            "Qt가 렌더링한 합성 창은 실제 Pokemon 게임 캡처 또는 번역 품질 "
            "Gate 증거가 아닙니다."
        ),
    }
    expected_text = {
        "speaker": "ARCHIVIST MYRA",
        "dialogue_lines": [
            "The moonlit trail to Astra Grove is sealed tonight.",
            "Take the lantern path, and keep your compass close.",
        ],
        "choices": [
            "Ask about the observatory",
            "Follow the lantern path",
            "Leave",
        ],
    }
    assert report["text"]["expected"] == expected_text
    assert report["text"]["rendered"] == expected_text
    assert report["text"]["exact_match"] is True
    expected_paint_trace = [
        {
            "region_id": "choice_1",
            "group": "choices",
            "rect": {"x": 796, "y": 82, "width": 374, "height": 64},
            "text": "Ask about the observatory",
        },
        {
            "region_id": "choice_2",
            "group": "choices",
            "rect": {"x": 796, "y": 162, "width": 374, "height": 64},
            "text": "Follow the lantern path",
        },
        {
            "region_id": "choice_3",
            "group": "choices",
            "rect": {"x": 796, "y": 242, "width": 374, "height": 64},
            "text": "Leave",
        },
        {
            "region_id": "speaker",
            "group": "speaker",
            "rect": {"x": 108, "y": 410, "width": 294, "height": 54},
            "text": "ARCHIVIST MYRA",
        },
        {
            "region_id": "dialogue_line_1",
            "group": "dialogue_lines",
            "rect": {"x": 104, "y": 480, "width": 1072, "height": 48},
            "text": "The moonlit trail to Astra Grove is sealed tonight.",
        },
        {
            "region_id": "dialogue_line_2",
            "group": "dialogue_lines",
            "rect": {"x": 104, "y": 528, "width": 1072, "height": 48},
            "text": "Take the lantern path, and keep your compass close.",
        },
    ]
    assert report["text"]["expected_paint_trace"] == expected_paint_trace
    assert report["text"]["paint_trace"] == expected_paint_trace
    assert report["text"]["paint_trace_exact_match"] is True
    assert all(report["text"]["fits_regions"].values())
    assert report["environment"]["ui_thread_id"] != report["environment"][
        "capture_thread_id"
    ]

    capture = report["capture"]
    assert capture["provider"] == "WindowsGdiCaptureProvider"
    assert (capture["width"], capture["height"], capture["stride"]) == (
        1280,
        720,
        5120,
    )
    assert capture["pixel_format"] == "BGRA8"
    assert capture["warm_up_count"] == 3
    assert capture["sample_count"] == 100
    assert len(capture["raw_capture_ms"]) == 100
    assert all(math.isfinite(value) and value >= 0 for value in capture["raw_capture_ms"])
    assert math.isfinite(capture["nearest_rank_p95_ms"])
    assert capture["nearest_rank_p95_ms"] <= capture["p95_target_ms"] == 70.0
    assert capture["black_frame"] is False
    assert capture["all_samples_non_black"] is True
    assert capture["region_crops"]["dialogue_text"]["pixel"] == {
        "x": 64,
        "y": 432,
        "width": 1152,
        "height": 216,
    }
    assert capture["region_crops"]["dialogue_text"]["stride"] == 4608
    assert capture["region_crops"]["choices"]["pixel"] == {
        "x": 736,
        "y": 36,
        "width": 480,
        "height": 324,
    }
    assert capture["region_crops"]["choices"]["stride"] == 1920

    assert report["source_background"]["unchanged"] is True
    assert hashlib.sha256(BACKGROUND_PATH.read_bytes()).hexdigest() == BACKGROUND_SHA256
    assert report["source_background"]["sha256_before"] == BACKGROUND_SHA256
    assert report["source_background"]["sha256_before"] == report[
        "source_background"
    ]["sha256_after"]
    assert output_image.is_file()
    with Image.open(output_image) as image:
        assert image.size == (1280, 720)
        image.verify()
    with Image.open(output_image) as image:
        rendered = image.convert("RGB")
        moon = rendered.getpixel((400, 82))
        dialogue_panel = rendered.getpixel((400, 638))
        unselected_choice = rendered.getpixel((800, 100))
        selected_choice = rendered.getpixel((800, 180))
        assert moon[0] > 150 and moon[1] > 180 and moon[2] > 220
        assert max(dialogue_panel) < 60
        assert selected_choice[1] > unselected_choice[1] + 45
        assert selected_choice[2] > unselected_choice[2] + 55

        minimum_bright_pixels = {
            "speaker": 400,
            "dialogue_line_1": 1_500,
            "dialogue_line_2": 1_500,
            "choice_1": 600,
            "choice_2": 600,
            "choice_3": 120,
        }
        for region_name, minimum in minimum_bright_pixels.items():
            rect = report["ui_regions"][region_name]["pixel"]
            assert _bright_pixel_count(rendered, rect) >= minimum

        frame_bgra = image.convert("RGBA").tobytes("raw", "BGRA")

    assert hashlib.sha256(frame_bgra).hexdigest() == report["artifacts"][
        "frame_bgra_sha256"
    ]
    for crop_name in ("dialogue_text", "choices"):
        crop = report["capture"]["region_crops"][crop_name]
        crop_bgra = _crop_bgra(frame_bgra, frame_width=1280, **crop["pixel"])
        assert hashlib.sha256(crop_bgra).hexdigest() == crop["frame_bgra_sha256"]
    assert hashlib.sha256(output_image.read_bytes()).hexdigest() == report["artifacts"][
        "output_png_sha256"
    ]


@pytest.mark.windows
@pytest.mark.skipif(sys.platform != "win32", reason="Windows 파일 identity 검사가 필요합니다.")
@pytest.mark.parametrize("alias_output", ["image", "report"])
def test_synthetic_dialogue_tool_rejects_hard_linked_output_paths(
    tmp_path: Path,
    alias_output: str,
) -> None:
    background = tmp_path / "background.png"
    output_image = tmp_path / "captured.png"
    output_report = tmp_path / "report.json"
    shutil.copyfile(BACKGROUND_PATH, background)
    alias_path = output_image if alias_output == "image" else output_report
    os.link(background, alias_path)
    before = hashlib.sha256(background.read_bytes()).hexdigest()

    completed = subprocess.run(
        [
            sys.executable,
            str(REPOSITORY_ROOT / "tools" / "generate_synthetic_dialogue_fixture.py"),
            "--background",
            str(background),
            "--output-image",
            str(output_image),
            "--output-report",
            str(output_report),
        ],
        cwd=REPOSITORY_ROOT,
        capture_output=True,
        check=False,
        text=True,
        timeout=10,
    )

    assert completed.returncode != 0
    assert background.samefile(alias_path)
    assert hashlib.sha256(background.read_bytes()).hexdigest() == before
