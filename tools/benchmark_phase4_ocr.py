from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")

import cv2
import numpy as np
import paddle
import paddleocr
import paddlex
import psutil

from game_translator.application.use_cases.recognize_text import RecognizeText
from game_translator.domain.models import CapturedFrame
from game_translator.domain.ocr import (
    OcrModelVariant,
    OcrPreprocessOptions,
    OcrRecognitionOptions,
)
from game_translator.infrastructure.ocr import OpenCvOcrPreprocessor, PaddleOcrProvider
from game_translator.infrastructure.ocr.benchmark import (
    OcrBenchmarkSample,
    OcrBenchmarkScope,
    summarize_ocr_benchmark,
)
from game_translator.infrastructure.ocr.paddle import PADDLE_MODEL_NAMES

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run a synthetic, non-Gate PP-OCRv6 Small/Tiny benchmark.",
    )
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--region",
        type=int,
        nargs=4,
        metavar=("X", "Y", "WIDTH", "HEIGHT"),
        required=True,
    )
    parser.add_argument("--expected", required=True)
    parser.add_argument(
        "--models",
        nargs="+",
        choices=tuple(model.name.lower() for model in OcrModelVariant),
        default=[model.name.lower() for model in OcrModelVariant],
    )
    parser.add_argument("--samples", type=int, default=100)
    parser.add_argument("--warmups", type=int, default=3)
    parser.add_argument("--scale", type=float, default=1.5)
    parser.add_argument("--confidence", type=float, default=0.2)
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--dpi", type=int, default=96)
    return parser


def _load_frame(path: Path, region: tuple[int, int, int, int]) -> CapturedFrame:
    image = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError(f"Unable to decode input image: {path}")
    x, y, width, height = region
    if min(x, y) < 0 or min(width, height) <= 0:
        raise ValueError("Region coordinates must be non-negative and dimensions positive.")
    if x + width > image.shape[1] or y + height > image.shape[0]:
        raise ValueError("Region extends beyond the input image.")
    bgra = cv2.cvtColor(image[y : y + height, x : x + width], cv2.COLOR_BGR2BGRA)
    bgra = np.ascontiguousarray(bgra, dtype=np.uint8)
    return CapturedFrame(
        width=width,
        height=height,
        stride=width * 4,
        data=bgra.tobytes(),
        capture_ms=0,
    )


def _version(module: object) -> str:
    return str(getattr(module, "__version__", "unknown"))


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sha256_tree(path: Path) -> str:
    if not path.is_dir():
        raise ValueError(f"Model directory is missing: {path}")
    digest = hashlib.sha256()
    files = sorted(candidate for candidate in path.rglob("*") if candidate.is_file())
    if not files:
        raise ValueError(f"Model directory is empty: {path}")
    for candidate in files:
        digest.update(candidate.relative_to(path).as_posix().encode("utf-8"))
        digest.update(b"\0")
        with candidate.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
    return digest.hexdigest()


def _implementation_files() -> dict[str, str]:
    roots = (
        REPOSITORY_ROOT / "tools" / "benchmark_phase4_ocr.py",
        REPOSITORY_ROOT / "src" / "game_translator" / "domain" / "ocr.py",
        REPOSITORY_ROOT / "src" / "game_translator" / "application" / "ocr_text.py",
        REPOSITORY_ROOT
        / "src"
        / "game_translator"
        / "application"
        / "use_cases"
        / "recognize_text.py",
    )
    ocr_root = REPOSITORY_ROOT / "src" / "game_translator" / "infrastructure" / "ocr"
    files = (*roots, *sorted(ocr_root.glob("*.py")))
    return {
        path.relative_to(REPOSITORY_ROOT).as_posix(): _sha256_file(path)
        for path in files
    }


def _git_base_revision() -> str | None:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=REPOSITORY_ROOT,
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() or None


def _gpu_inventory() -> list[dict[str, object]]:
    executable = shutil.which("nvidia-smi")
    if executable is None:
        return []
    try:
        result = subprocess.run(
            [
                executable,
                "--query-gpu=name,memory.total,driver_version",
                "--format=csv,noheader,nounits",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    inventory: list[dict[str, object]] = []
    for line in result.stdout.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) != 3:
            continue
        try:
            memory_mb = int(parts[1])
        except ValueError:
            continue
        inventory.append(
            {"name": parts[0], "memory_mb": memory_mb, "driver": parts[2]}
        )
    return inventory


def _model_evidence(model: OcrModelVariant) -> dict[str, object]:
    detection_name, recognition_name = PADDLE_MODEL_NAMES[model]
    cache_root = Path.home() / ".paddlex" / "official_models"
    return {
        "detection": {
            "name": detection_name,
            "directory_sha256": _sha256_tree(cache_root / detection_name),
        },
        "recognition": {
            "name": recognition_name,
            "directory_sha256": _sha256_tree(cache_root / recognition_name),
        },
    }


def _atomic_write_json(path: Path, report: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            json.dump(report, temporary, indent=2, ensure_ascii=False)
            temporary.write("\n")
            temporary.flush()
            os.fsync(temporary.fileno())
            temporary_path = Path(temporary.name)
        os.replace(temporary_path, path)
        temporary_path = None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def run(args: argparse.Namespace) -> dict[str, object]:
    if args.samples <= 0 or args.warmups < 0:
        raise ValueError("samples must be positive and warmups non-negative.")
    if isinstance(args.dpi, bool) or not isinstance(args.dpi, int) or args.dpi <= 0:
        raise ValueError("dpi must be a positive integer.")
    input_path = args.input.resolve(strict=True)
    output_path = args.output.resolve()
    same_file = input_path == output_path or (
        output_path.exists() and os.path.samefile(input_path, output_path)
    )
    if same_file:
        raise ValueError("The report path must differ from the input image.")
    frame = _load_frame(input_path, tuple(args.region))
    provider = PaddleOcrProvider(engine_options={"device": args.device})
    use_case = RecognizeText(OpenCvOcrPreprocessor(), provider)
    preprocess = OcrPreprocessOptions(scale=args.scale, grayscale=False)
    reports: dict[str, object] = {}

    for model_name in args.models:
        model = OcrModelVariant[model_name.upper()]
        options = OcrRecognitionOptions(
            model=model,
            confidence_threshold=args.confidence,
            preprocess=preprocess,
        )
        warmups = [use_case.execute(frame, options) for _ in range(args.warmups)]
        results = [use_case.execute(frame, options) for _ in range(args.samples)]
        samples = tuple(
            OcrBenchmarkSample(
                sample_id=f"{model.name.lower()}-{index:03d}",
                expected_text=args.expected,
                actual_text=result.text,
                preprocess_ms=result.preprocess_ms,
                ocr_ms=result.ocr_ms,
            )
            for index, result in enumerate(results)
        )
        summary = summarize_ocr_benchmark(
            samples,
            scope=OcrBenchmarkScope.SYNTHETIC_NON_GATE,
            warm_up_count=len(warmups),
        )
        reports[model.name.lower()] = {
            "model": model.value,
            "model_evidence": _model_evidence(model),
            "warmups": [
                {
                    "text": result.text,
                    "preprocess_ms": result.preprocess_ms,
                    "ocr_ms": result.ocr_ms,
                    "model_load_ms": result.model_load_ms,
                }
                for result in warmups
            ],
            "summary": asdict(summary),
            "samples": [asdict(sample) for sample in samples],
        }

    return {
        "schema_version": 1,
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "classification": "SYNTHETIC_NON_GATE",
        "model_inference": True,
        "phase_4_actual_game_gate": "NOT_EVALUATED",
        "environment": {
            "platform": platform.platform(),
            "windows": platform.win32_ver(),
            "cpu": platform.processor() or os.environ.get("PROCESSOR_IDENTIFIER", "unknown"),
            "system_ram_bytes": psutil.virtual_memory().total,
            "gpus": _gpu_inventory(),
            "python": platform.python_version(),
            "paddle": _version(paddle),
            "paddleocr": _version(paddleocr),
            "paddlex": _version(paddlex),
            "opencv": _version(cv2),
            "numpy": _version(np),
            "device": args.device,
            "cuda": None,
            "cudnn": None,
        },
        "implementation": {
            "repository_base_revision": _git_base_revision(),
            "files": _implementation_files(),
            "python_executable": sys.executable,
        },
        "input": {
            "path": args.input.as_posix(),
            "sha256": _sha256_file(input_path),
            "client_size": {
                "width": int(cv2.imread(str(input_path), cv2.IMREAD_COLOR).shape[1]),
                "height": int(cv2.imread(str(input_path), cv2.IMREAD_COLOR).shape[0]),
            },
            "dpi": args.dpi,
            "region": list(args.region),
            "expected_text": args.expected,
        },
        "configuration": {
            "samples": args.samples,
            "warmups": args.warmups,
            "preprocess": {
                "scale": args.scale,
                "grayscale": False,
                "confidence_threshold": args.confidence,
            },
            "provider": {
                "engine": "paddle_static",
                "device": args.device,
                "enable_mkldnn": False,
            },
            "fixture_binding": {
                "applicable": False,
                "reason": "synthetic input is not a frozen actual-game fixture",
                "fixture_set_sha256": None,
                "schema_sha256": None,
            },
        },
        "benchmark": reports,
    }


def main() -> int:
    args = _parser().parse_args()
    report = run(args)
    output = args.output.resolve()
    _atomic_write_json(output, report)
    for model, result in report["benchmark"].items():
        summary = result["summary"]
        print(
            f"{model}: exact={summary['exact_match_rate']:.3f}, "
            f"p95={summary['nearest_rank_p95_ms']:.3f}ms, gate=NOT_EVALUATED"
        )
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
