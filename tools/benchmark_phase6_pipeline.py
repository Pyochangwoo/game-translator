from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
import platform
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")

import httpx
from PySide6.QtCore import QEventLoop
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from game_translator.application.use_cases.capture_game_region import CaptureGameRegion
from game_translator.application.use_cases.recognize_text import (
    RecognizeText,
    RecognizeTextResult,
)
from game_translator.application.use_cases.translate_default_region import (
    DefaultRegionTranslationPreview,
    DefaultRegionTranslationRequest,
    DefaultRegionTranslationResult,
    DefaultRegionTranslationStatus,
    TranslateDefaultRegion,
)
from game_translator.application.use_cases.translate_plain import TranslatePlain
from game_translator.domain.models import CapturedFrame, GameWindow, NormalizedRect
from game_translator.domain.ocr import (
    OcrModelVariant,
    OcrPreprocessOptions,
    OcrRecognitionOptions,
)
from game_translator.domain.translation import (
    RegionSentenceCorrelation,
    TranslationCorrelation,
    TranslationStage,
)
from game_translator.evaluation.phase6_pipeline import (
    Phase6BenchmarkSample,
    sample_from_default_region_result,
    summarize_phase6_benchmark,
)
from game_translator.infrastructure.ai.openai_stream import (
    OpenAiCompatibleStreamClient,
)
from game_translator.infrastructure.capture import WindowsGdiCaptureProvider
from game_translator.infrastructure.ocr import OpenCvOcrPreprocessor, PaddleOcrProvider

if __package__:
    from tools.generate_synthetic_dialogue_fixture import (
        CANVAS_HEIGHT,
        CANVAS_WIDTH,
        SyntheticDialogueWindow,
        _force_native_client_size,
    )
else:  # pragma: no cover - direct script execution
    from generate_synthetic_dialogue_fixture import (  # type: ignore[no-redef]
        CANVAS_HEIGHT,
        CANVAS_WIDTH,
        SyntheticDialogueWindow,
        _force_native_client_size,
    )

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
EXPERIMENT_ID = "OR-E-0005"
DEFAULT_MANIFEST = (
    REPOSITORY_ROOT
    / "docs"
    / "openresearch"
    / "experiments"
    / EXPERIMENT_ID
    / "manifest.json"
)
DEFAULT_FIXTURE = REPOSITORY_ROOT / "tests" / "fixtures" / "dialogues.json"
DEFAULT_BACKGROUND = (
    REPOSITORY_ROOT / "tests" / "assets" / "synthetic_dialogue_background.png"
)
DEFAULT_ENDPOINT = "http://127.0.0.1:18080/v1/chat/completions"
DEFAULT_MODEL = "game-translator-rosetta-4b"
DEFAULT_REGION = NormalizedRect(
    x=90 / CANVAS_WIDTH,
    y=470 / CANVAS_HEIGHT,
    width=1100 / CANVAS_WIDTH,
    height=115 / CANVAS_HEIGHT,
)
WARMUP_COUNT = 3
SAMPLE_COUNT = 100


@dataclass(frozen=True, slots=True)
class _BenchmarkCase:
    case_id: str
    source_text: str


@dataclass(slots=True)
class _RenderRequest:
    source_text: str
    ready: threading.Event = field(default_factory=threading.Event)
    error: BaseException | None = None


@dataclass(slots=True)
class _Batch:
    warmups: list[Phase6BenchmarkSample] = field(default_factory=list)
    samples: list[Phase6BenchmarkSample] = field(default_factory=list)
    invalid_commit_count: int = 0
    worker_thread_id: int | None = None
    error: BaseException | None = None


class _BenchmarkPreviewSink:
    def __init__(self) -> None:
        self.update_count = 0
        self.clear_count = 0
        self._latest_correlation: TranslationCorrelation | None = None

    def update(self, preview: DefaultRegionTranslationPreview) -> None:
        if not isinstance(preview, DefaultRegionTranslationPreview):
            raise TypeError("preview must be DefaultRegionTranslationPreview.")
        self.update_count += 1
        self._latest_correlation = preview.correlation

    def clear(self, correlation: TranslationCorrelation) -> None:
        if not isinstance(correlation, TranslationCorrelation):
            raise TypeError("correlation must be TranslationCorrelation.")
        self.clear_count += 1
        self._latest_correlation = None


class _BenchmarkCommitSink:
    """In-memory benchmark sink; this is deliberately not the Phase 9 Overlay."""

    def __init__(self) -> None:
        self.commit_count = 0
        self.output_sha256: str | None = None

    def commit(self, result: DefaultRegionTranslationResult) -> None:
        if result.status is not DefaultRegionTranslationStatus.SUCCEEDED:
            raise ValueError("only a successful runner result may be committed.")
        if result.translation is None:
            raise ValueError("a successful result must provide a translation.")
        self.output_sha256 = _sha256_text(result.translation)
        self.commit_count += 1


class _AuditedRecognizeText(RecognizeText):
    """Keep one OCR result in memory long enough to verify the frozen fixture."""

    def __init__(self, preprocessor: OpenCvOcrPreprocessor, provider: PaddleOcrProvider) -> None:
        super().__init__(preprocessor, provider)
        self.observed_text: str | None = None

    def reset_observation(self) -> None:
        self.observed_text = None

    def execute(
        self,
        frame: CapturedFrame,
        options: OcrRecognitionOptions | None = None,
    ) -> RecognizeTextResult:
        self.observed_text = None
        result = super().execute(frame, options)
        self.observed_text = result.text
        return result


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run the prospectively frozen synthetic Phase 6 GDI -> Tiny OCR -> Rosetta "
            "benchmark. This never evaluates the actual-game or Phase 9 Overlay Gate."
        )
    )
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    parser.add_argument("--background", type=Path, default=DEFAULT_BACKGROUND)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--timeout-seconds", type=float, default=60.0)
    parser.add_argument("--model-sha256", required=True)
    parser.add_argument("--server-sha256", required=True)
    parser.add_argument("--server-version", required=True)
    return parser


def _strict_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_constant(value: str) -> object:
    raise ValueError(f"non-finite JSON number: {value}")


def _read_json(path: Path) -> Mapping[str, object]:
    try:
        value = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=_strict_object,
            parse_constant=_reject_constant,
        )
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as error:
        raise ValueError(f"Unable to read strict JSON: {path}") from error
    if not isinstance(value, Mapping):
        raise ValueError(f"JSON root must be an object: {path}")
    return value


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _required_mapping(value: object, field_name: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{field_name} must be an object.")
    return value


def _required_sha256(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a SHA-256 string.")
    if len(value) != 64 or any(character not in "0123456789abcdef" for character in value):
        raise ValueError(f"{field_name} must be a lowercase SHA-256 digest.")
    return value


def _implementation_files() -> tuple[Path, ...]:
    return (
        REPOSITORY_ROOT / "tools" / "benchmark_phase6_pipeline.py",
        REPOSITORY_ROOT
        / "src"
        / "game_translator"
        / "evaluation"
        / "phase6_pipeline.py",
        REPOSITORY_ROOT
        / "src"
        / "game_translator"
        / "application"
        / "use_cases"
        / "translate_default_region.py",
        REPOSITORY_ROOT
        / "src"
        / "game_translator"
        / "application"
        / "use_cases"
        / "translate_plain.py",
        REPOSITORY_ROOT
        / "src"
        / "game_translator"
        / "infrastructure"
        / "ai"
        / "openai_stream.py",
        REPOSITORY_ROOT
        / "src"
        / "game_translator"
        / "infrastructure"
        / "capture"
        / "windows_gdi.py",
        REPOSITORY_ROOT
        / "src"
        / "game_translator"
        / "infrastructure"
        / "ocr"
        / "paddle.py",
        REPOSITORY_ROOT
        / "src"
        / "game_translator"
        / "infrastructure"
        / "ocr"
        / "preprocess.py",
        REPOSITORY_ROOT / "tools" / "generate_synthetic_dialogue_fixture.py",
    )


def _current_implementation_hashes() -> dict[str, str]:
    return {
        path.relative_to(REPOSITORY_ROOT).as_posix(): _sha256_file(path)
        for path in _implementation_files()
    }


def _validate_frozen_manifest(
    manifest: Mapping[str, object],
    *,
    fixture_sha256: str,
    model_sha256: str,
    server_sha256: str,
    implementation_hashes: Mapping[str, str],
) -> None:
    registration = _required_mapping(manifest.get("registration"), "registration")
    gate = _required_mapping(manifest.get("gate"), "gate")
    reproducibility = _required_mapping(
        manifest.get("reproducibility"),
        "reproducibility",
    )
    raw = _required_mapping(manifest.get("raw_evidence"), "raw_evidence")
    if manifest.get("experiment_id") != EXPERIMENT_ID:
        raise ValueError(f"manifest must describe {EXPERIMENT_ID}.")
    if manifest.get("status") != "FROZEN":
        raise ValueError("benchmark evidence requires a FROZEN manifest.")
    if manifest.get("evidence_scope") != "SYNTHETIC":
        raise ValueError("benchmark manifest evidence_scope must be SYNTHETIC.")
    if manifest.get("evidence_class") != "PREREGISTERED_EXPERIMENT":
        raise ValueError("benchmark manifest must be PREREGISTERED_EXPERIMENT.")
    if (
        registration.get("timing") != "PROSPECTIVE"
        or registration.get("registered_before_execution") is not True
        or registration.get("manifest_frozen") is not True
    ):
        raise ValueError("benchmark manifest must be prospectively frozen.")
    if gate.get("eligibility") != "NON_GATE" or gate.get("outcome") != "NOT_EVALUATED":
        raise ValueError("synthetic benchmark must remain NON_GATE / NOT_EVALUATED.")
    if (
        raw.get("available") is not False
        or raw.get("seal_status") != "NOT_AVAILABLE"
        or raw.get("artifacts") != []
    ):
        raise ValueError("a new run requires a frozen manifest with no existing raw evidence.")
    expected_fixture = _required_sha256(
        reproducibility.get("fixture_sha256"),
        "reproducibility.fixture_sha256",
    )
    expected_model = _required_sha256(
        reproducibility.get("model_sha256"),
        "reproducibility.model_sha256",
    )
    expected_server = _required_sha256(
        reproducibility.get("executable_sha256"),
        "reproducibility.executable_sha256",
    )
    if expected_fixture != fixture_sha256:
        raise ValueError("fixture SHA-256 differs from the frozen manifest.")
    if expected_model != model_sha256:
        raise ValueError("model SHA-256 differs from the frozen manifest.")
    if expected_server != server_sha256:
        raise ValueError("server SHA-256 differs from the frozen manifest.")
    frozen_hashes = reproducibility.get("implementation_hashes")
    if not isinstance(frozen_hashes, Sequence) or isinstance(frozen_hashes, (str, bytes)):
        raise ValueError("reproducibility.implementation_hashes must be an array.")
    expected_implementation: dict[str, str] = {}
    for index, raw_item in enumerate(frozen_hashes):
        item = _required_mapping(raw_item, f"implementation_hashes[{index}]")
        path = item.get("path")
        if not isinstance(path, str) or not path:
            raise ValueError("implementation hash path must be non-empty text.")
        if path in expected_implementation:
            raise ValueError(f"duplicate implementation hash path: {path}")
        expected_implementation[path] = _required_sha256(
            item.get("sha256"),
            f"implementation hash for {path}",
        )
    if expected_implementation != dict(implementation_hashes):
        raise ValueError("implementation hashes differ from the frozen manifest.")


def _load_cases(path: Path) -> tuple[_BenchmarkCase, ...]:
    fixture = _read_json(path)
    raw_cases = fixture.get("cases")
    if not isinstance(raw_cases, list):
        raise ValueError("dialogue fixture cases must be an array.")
    cases: list[_BenchmarkCase] = []
    case_ids: set[str] = set()
    source_texts: set[str] = set()
    for index, raw_case in enumerate(raw_cases):
        case = _required_mapping(raw_case, f"cases[{index}]")
        case_id = case.get("case_id")
        source_text = case.get("source_text")
        if not isinstance(case_id, str) or not case_id:
            raise ValueError(f"cases[{index}].case_id must be non-empty text.")
        if not isinstance(source_text, str) or not source_text.strip():
            raise ValueError(f"{case_id}.source_text must be non-empty text.")
        if case_id in case_ids:
            raise ValueError(f"duplicate case_id: {case_id}")
        if source_text in source_texts:
            raise ValueError(f"duplicate source_text: {case_id}")
        case_ids.add(case_id)
        source_texts.add(source_text)
        cases.append(_BenchmarkCase(case_id, source_text))
    required = WARMUP_COUNT + SAMPLE_COUNT
    if len(cases) < required:
        raise ValueError(f"fixture needs at least {required} distinct cases.")
    return tuple(cases[:required])


def _split_dialogue_lines(source_text: str) -> tuple[str, str]:
    """Split one sentence at the nearest word boundary for the fixed two-line ROI."""

    words = source_text.split(" ")
    if len(words) < 2 or any(not word for word in words):
        raise ValueError("synthetic source must contain normal single-space word boundaries.")
    candidates: list[tuple[int, int, int, str, str]] = []
    for index in range(1, len(words)):
        first = " ".join(words[:index])
        second = " ".join(words[index:])
        candidates.append(
            (
                max(len(first), len(second)),
                abs(len(first) - len(second)),
                index,
                first,
                second,
            )
        )
    _maximum, _difference, _index, first, second = min(candidates)
    if f"{first} {second}" != source_text:
        raise AssertionError("dialogue line split changed the source text.")
    return first, second


def _endpoint_base(endpoint: str) -> str:
    suffix = "/v1/chat/completions"
    if not endpoint.endswith(suffix):
        raise ValueError(f"endpoint must end with {suffix}.")
    return endpoint[: -len(suffix)]


def _provider_preflight(endpoint: str, model: str) -> dict[str, object]:
    base_url = _endpoint_base(endpoint)
    with httpx.Client(trust_env=False, timeout=5.0) as client:
        health = client.get(base_url + "/health")
        health.raise_for_status()
        health_payload = health.json()
        models = client.get(base_url + "/v1/models")
        models.raise_for_status()
        models_payload = models.json()
        props = client.get(base_url + "/props")
        props.raise_for_status()
        props_payload = props.json()
    if not isinstance(health_payload, Mapping) or health_payload.get("status") != "ok":
        raise RuntimeError("llama-server is not ready.")
    if not isinstance(models_payload, Mapping):
        raise RuntimeError("llama-server returned an invalid model list.")
    aliases = {
        value
        for entry in models_payload.get("data", [])
        if isinstance(entry, Mapping)
        for key in ("id", "name", "model")
        if isinstance((value := entry.get(key)), str)
    }
    if model not in aliases:
        raise RuntimeError("the frozen model alias is not served by the endpoint.")
    if not isinstance(props_payload, Mapping):
        raise RuntimeError("llama-server returned invalid props metadata.")
    return {
        "health": "ready",
        "model_alias_verified": True,
        "props_sha256": _sha256_text(
            json.dumps(props_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        ),
    }


def _make_correlation(case: _BenchmarkCase, ordinal: int) -> TranslationCorrelation:
    return TranslationCorrelation(
        request_id=f"phase6-{ordinal:03d}",
        capture_group_id=f"phase6-capture-{ordinal:03d}",
        session_id="phase6-synthetic-benchmark",
        stage=TranslationStage.STAGE_1,
        regions=(
            RegionSentenceCorrelation(
                region_id="synthetic-dialogue-default",
                sentence_id=f"phase6-sentence-{ordinal:03d}",
            ),
        ),
    )


def _execute_case(
    runner: TranslateDefaultRegion,
    recognize: _AuditedRecognizeText,
    window: GameWindow,
    case: _BenchmarkCase,
    *,
    ordinal: int,
    stop_requested: threading.Event,
) -> tuple[DefaultRegionTranslationResult, Phase6BenchmarkSample]:
    correlation = _make_correlation(case, ordinal)
    request = DefaultRegionTranslationRequest(
        window=window,
        region=DEFAULT_REGION,
        correlation=correlation,
        ocr_options=OcrRecognitionOptions(
            model=OcrModelVariant.TINY,
            confidence_threshold=0.2,
            preprocess=OcrPreprocessOptions(scale=1.5, grayscale=False),
        ),
    )
    preview = _BenchmarkPreviewSink()
    commit = _BenchmarkCommitSink()
    recognize.reset_observation()
    started_ns = time.perf_counter_ns()
    result = runner.execute(
        request,
        is_cancelled=stop_requested.is_set,
        is_current=lambda candidate: candidate == correlation,
        preview_sink=preview,
    )
    exact_match = (
        result.status is DefaultRegionTranslationStatus.SUCCEEDED
        and recognize.observed_text == case.source_text
    )
    commit_ms: float | None = None
    if exact_match:
        commit_started_ns = time.perf_counter_ns()
        commit.commit(result)
        commit_ms = (time.perf_counter_ns() - commit_started_ns) / 1_000_000
    total_ms = (time.perf_counter_ns() - started_ns) / 1_000_000
    sample = sample_from_default_region_result(
        case_id=case.case_id,
        expected_source_text=case.source_text,
        result=result,
        observed_ocr_text=recognize.observed_text,
        benchmark_commit_ms=commit_ms,
        observed_total_stage1_ms=total_ms,
    )
    if sample.valid_commit and commit.commit_count != 1:
        raise AssertionError("valid sample did not reach exactly one benchmark commit.")
    if not sample.valid_commit and commit.commit_count:
        raise AssertionError("invalid sample reached the benchmark commit sink.")
    return result, sample


def _run_worker(
    *,
    target: GameWindow,
    cases: tuple[_BenchmarkCase, ...],
    render_queue: queue.Queue[_RenderRequest],
    endpoint: str,
    model: str,
    device: str,
    timeout_seconds: float,
    batch: _Batch,
    finished: threading.Event,
    stop_requested: threading.Event,
) -> None:
    batch.worker_thread_id = threading.get_ident()
    try:
        ocr_provider = PaddleOcrProvider(engine_options={"device": device})
        recognize = _AuditedRecognizeText(OpenCvOcrPreprocessor(), ocr_provider)
        capture = CaptureGameRegion(WindowsGdiCaptureProvider())
        with OpenAiCompatibleStreamClient(
            chat_completions_url=endpoint,
            model=model,
            timeout_seconds=timeout_seconds,
        ) as provider:
            runner = TranslateDefaultRegion(
                capture,
                recognize,
                TranslatePlain(provider),
            )
            for ordinal, case in enumerate(cases):
                if stop_requested.is_set():
                    raise RuntimeError("benchmark was stopped before the next case.")
                render = _RenderRequest(case.source_text)
                render_queue.put(render)
                if not render.ready.wait(timeout=5):
                    raise TimeoutError("synthetic window render timed out.")
                if render.error is not None:
                    raise render.error
                _result, sample = _execute_case(
                    runner,
                    recognize,
                    target,
                    case,
                    ordinal=ordinal,
                    stop_requested=stop_requested,
                )
                if ordinal >= WARMUP_COUNT:
                    batch.samples.append(sample)
                else:
                    if not sample.valid_commit:
                        raise RuntimeError(
                            f"warm-up {case.case_id} did not produce one exact "
                            "validated commit."
                        )
                    batch.warmups.append(sample)
    except BaseException as error:
        batch.error = error
    finally:
        finished.set()


def _service_render_requests(
    *,
    app: QApplication,
    window: SyntheticDialogueWindow,
    render_queue: queue.Queue[_RenderRequest],
    finished: threading.Event,
    worker: threading.Thread,
    stop_requested: threading.Event,
) -> None:
    deadline = time.monotonic() + 30 * 60
    while not finished.wait(0.005):
        try:
            render = render_queue.get_nowait()
        except queue.Empty:
            app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 10)
        else:
            try:
                dialogue_lines = _split_dialogue_lines(render.source_text)
                window.dialogue_lines = dialogue_lines
                window.repaint()
                app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
                QTest.qWait(20)
                if window.rendered_text().get("dialogue_lines") != list(dialogue_lines):
                    raise AssertionError("synthetic source text was not painted exactly.")
                if not all(window.text_fit_assertions().values()):
                    raise AssertionError("synthetic source text exceeds its fixed ROI.")
            except BaseException as error:
                render.error = error
            finally:
                render.ready.set()
        if time.monotonic() >= deadline:
            stop_requested.set()
            worker.join(timeout=2)
            raise TimeoutError("Phase 6 synthetic benchmark exceeded 30 minutes.")
    worker.join(timeout=2)
    app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
    if worker.is_alive():
        raise RuntimeError("Phase 6 benchmark worker did not terminate.")


def _git_head() -> str | None:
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


def _package_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _gpu_inventory() -> list[dict[str, str]]:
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
    return [
        {"raw_inventory": line.strip()}
        for line in result.stdout.splitlines()
        if line.strip()
    ]


def _environment_report(
    *,
    endpoint: str,
    model: str,
    model_sha256: str,
    server_sha256: str,
    server_version: str,
    fixture_path: Path,
    background_path: Path,
    implementation_hashes: Mapping[str, str],
    preflight: Mapping[str, object],
) -> dict[str, object]:
    return {
        "schema_version": 1,
        "experiment_id": EXPERIMENT_ID,
        "captured_at_utc": datetime.now(UTC).isoformat(),
        "platform": platform.platform(),
        "windows": platform.win32_ver(),
        "python": platform.python_version(),
        "python_executable": sys.executable,
        "packages": {
            name: _package_version(name)
            for name in ("httpx", "opencv-contrib-python", "paddleocr", "paddlepaddle", "PySide6")
        },
        "gpus": _gpu_inventory(),
        "git_head": _git_head(),
        "endpoint": endpoint,
        "model_alias": model,
        "model_sha256": model_sha256,
        "server_sha256": server_sha256,
        "server_version": server_version,
        "provider_preflight": dict(preflight),
        "fixture": {
            "path": fixture_path.relative_to(REPOSITORY_ROOT).as_posix(),
            "sha256": _sha256_file(fixture_path),
        },
        "background": {
            "path": background_path.relative_to(REPOSITORY_ROOT).as_posix(),
            "sha256": _sha256_file(background_path),
        },
        "implementation_hashes": dict(implementation_hashes),
    }


def build_artifacts(
    *,
    run_id: str,
    manifest_sha256: str,
    batch: _Batch,
    environment: Mapping[str, object],
) -> dict[str, dict[str, object]]:
    if len(batch.warmups) != WARMUP_COUNT:
        raise ValueError("exactly three successful warm-ups are required.")
    if not all(sample.valid_commit for sample in batch.warmups):
        raise ValueError("all three warm-ups must be exact validated commits.")
    if len(batch.samples) != SAMPLE_COUNT:
        raise ValueError("exactly 100 measured samples are required.")
    if len({sample.case_id for sample in batch.samples}) != SAMPLE_COUNT:
        raise ValueError("all 100 measured sample IDs must be distinct.")
    all_case_ids = [sample.case_id for sample in (*batch.warmups, *batch.samples)]
    if len(set(all_case_ids)) != WARMUP_COUNT + SAMPLE_COUNT:
        raise ValueError("warm-up and measured case IDs must all be distinct.")
    summary = summarize_phase6_benchmark(
        tuple(batch.samples),
        warm_up_count=len(batch.warmups),
        invalid_commit_count=batch.invalid_commit_count,
    )
    raw = {
        "schema_version": 1,
        "experiment_id": EXPERIMENT_ID,
        "run_id": run_id,
        "classification": "SYNTHETIC_NON_GATE",
        "manifest_sha256_at_execution": manifest_sha256,
        "warmups": [sample.to_raw_record() for sample in batch.warmups],
        "samples": [sample.to_raw_record() for sample in batch.samples],
        "exclusions": [],
    }
    derived = {
        "schema_version": 1,
        "experiment_id": EXPERIMENT_ID,
        "run_id": run_id,
        "classification": "SYNTHETIC_NON_GATE",
        "phase_6_actual_game_gate": "NOT_EVALUATED",
        "phase_9_overlay_gate": "NOT_EVALUATED",
        "limitations": [
            "All inputs are repository-owned synthetic dialogue, not either target game.",
            "benchmark_preview and benchmark_commit are in-memory sinks, not the Phase 9 Overlay.",
            "No two-reviewer translation-quality rubric is evaluated.",
            "The current stream port does not expose exact finish_reason or generated-token "
            "telemetry; those fields are not recorded or inferred.",
        ],
        "summary": summary.to_report(),
    }
    return {"raw-samples.json": raw, "summary.json": derived, "environment.json": dict(environment)}


def _write_artifacts_atomic(output_dir: Path, artifacts: Mapping[str, object]) -> None:
    _validate_output_dir(output_dir)
    resolved_output = output_dir.resolve()
    resolved_output.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(
        tempfile.mkdtemp(
            prefix=f".{resolved_output.name}.",
            dir=resolved_output.parent,
        )
    )
    try:
        for name, value in artifacts.items():
            target = temporary / name
            with target.open("w", encoding="utf-8", newline="\n") as stream:
                json.dump(value, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
        os.replace(temporary, resolved_output)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)


def _validate_output_dir(output_dir: Path) -> None:
    if output_dir.exists():
        raise FileExistsError("output-dir already exists; sealed runs are append-only.")
    expected_parent = (
        REPOSITORY_ROOT / "docs" / "openresearch" / "evidence" / EXPERIMENT_ID
    ).resolve()
    resolved_output = output_dir.resolve()
    if resolved_output.parent != expected_parent:
        raise ValueError(
            f"output-dir must be one run directory directly under {expected_parent}."
        )
    if re.fullmatch(r"run-[0-9]{8}-[0-9]{3}", resolved_output.name) is None:
        raise ValueError("output-dir name must match run-YYYYMMDD-NNN.")


def run(args: argparse.Namespace) -> dict[str, dict[str, object]]:
    if sys.platform != "win32":
        raise RuntimeError("Phase 6 GDI benchmark requires a real Windows desktop.")
    fixture_path = args.fixture.resolve(strict=True)
    background_path = args.background.resolve(strict=True)
    manifest_path = args.manifest.resolve(strict=True)
    output_dir = args.output_dir.resolve()
    _validate_output_dir(output_dir)
    model_sha256 = _required_sha256(args.model_sha256, "model_sha256")
    server_sha256 = _required_sha256(args.server_sha256, "server_sha256")
    implementation_hashes = _current_implementation_hashes()
    manifest = _read_json(manifest_path)
    _validate_frozen_manifest(
        manifest,
        fixture_sha256=_sha256_file(fixture_path),
        model_sha256=model_sha256,
        server_sha256=server_sha256,
        implementation_hashes=implementation_hashes,
    )
    preflight = _provider_preflight(args.endpoint, args.model)
    cases = _load_cases(fixture_path)
    background_sha256 = _sha256_file(background_path)

    os.environ.pop("QT_QPA_PLATFORM", None)
    app = QApplication.instance()
    owns_application = app is None
    app = app or QApplication([])
    if app.platformName().lower() in {"offscreen", "minimal"}:
        raise RuntimeError("Phase 6 GDI benchmark requires the Windows Qt platform.")
    ui_thread_id = threading.get_ident()
    window: SyntheticDialogueWindow | None = None
    try:
        import win32gui

        window = SyntheticDialogueWindow(background_path)
        window.move(24, 24)
        window.show()
        window.raise_()
        window.activateWindow()
        app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 100)
        QTest.qWait(300)
        client_width, client_height = _force_native_client_size(window, app, win32gui)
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
        batch = _Batch()
        render_queue: queue.Queue[_RenderRequest] = queue.Queue()
        finished = threading.Event()
        stop_requested = threading.Event()
        worker = threading.Thread(
            target=_run_worker,
            kwargs={
                "target": target,
                "cases": cases,
                "render_queue": render_queue,
                "endpoint": args.endpoint,
                "model": args.model,
                "device": args.device,
                "timeout_seconds": args.timeout_seconds,
                "batch": batch,
                "finished": finished,
                "stop_requested": stop_requested,
            },
            name="phase6-synthetic-benchmark",
            daemon=True,
        )
        worker.start()
        try:
            _service_render_requests(
                app=app,
                window=window,
                render_queue=render_queue,
                finished=finished,
                worker=worker,
                stop_requested=stop_requested,
            )
        except BaseException:
            stop_requested.set()
            worker.join(timeout=2)
            raise
        if batch.worker_thread_id == ui_thread_id:
            raise AssertionError("benchmark pipeline ran on the Qt UI thread.")
        if batch.error is not None:
            raise batch.error
        if _sha256_file(background_path) != background_sha256:
            raise AssertionError("synthetic background changed during the run.")
        environment = _environment_report(
            endpoint=args.endpoint,
            model=args.model,
            model_sha256=model_sha256,
            server_sha256=server_sha256,
            server_version=args.server_version,
            fixture_path=fixture_path,
            background_path=background_path,
            implementation_hashes=implementation_hashes,
            preflight=preflight,
        )
        artifacts = build_artifacts(
            run_id=output_dir.name,
            manifest_sha256=_sha256_file(manifest_path),
            batch=batch,
            environment=environment,
        )
        _write_artifacts_atomic(output_dir, artifacts)
        return artifacts
    finally:
        if window is not None:
            window.close()
        app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
        if owns_application:
            app.quit()


def main() -> int:
    args = _parser().parse_args()
    artifacts = run(args)
    summary = artifacts["summary.json"]["summary"]
    total = summary["latency"]["total_stage1"]
    print(
        f"samples={summary['sample_count']} commits={summary['valid_commit_count']} "
        f"p50={total['nearest_rank_p50_ms']}ms p95={total['nearest_rank_p95_ms']}ms "
        "gate=NOT_EVALUATED",
        flush=True,
    )
    print(args.output_dir.resolve(), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
