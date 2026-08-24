from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import tempfile
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pydantic

from game_translator.evaluation.phase5_actual import (
    CaseRunEvidence,
    Phase5ActualEvaluation,
    evaluate_actual_model_cases,
)
from game_translator.infrastructure.ai.openai_stream import (
    OpenAiCompatibleStreamClient,
)

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ENDPOINT = "http://127.0.0.1:18080/v1/chat/completions"
DEFAULT_MODEL = "game-translator-eeve-10.8b"
DEFAULT_OUTPUT = Path("docs/evidence/phase5-eeve-actual-synthetic-report.json")

_MODEL_METADATA = {
    "path": "/KO_trans/eeve-korean-instruct-10.8b-v1.0.Q5_K_M.gguf",
    "size_bytes": 7_653_486_272,
    "sha256": "b9e3d1ad5e8aa6db09610d4051820f06a5257b7d7f0b06c00630e376abcfa4c1",
}
_SERVER_METADATA = {
    "path": "/usr/local/bin/llama-server",
    "version": "b1-e3546c7",
    "sha256": "8dde7d26da74334a28d0b449d841af0d3789dd392c38ca003a074a0ef7f5fc48",
    "environment": {"CUDA_VISIBLE_DEVICES": "0"},
    "device_mapping": "WSL CUDA device 0 = physical RTX 4070 SUPER",
    "arguments": [
        "--model",
        "/KO_trans/eeve-korean-instruct-10.8b-v1.0.Q5_K_M.gguf",
        "--alias",
        DEFAULT_MODEL,
        "--host",
        "127.0.0.1",
        "--port",
        "18080",
        "--ctx-size",
        "4096",
        "--parallel",
        "1",
        "--gpu-layers",
        "99",
        "--split-mode",
        "layer",
        "--flash-attn",
        "on",
        "--no-jinja",
        "--chat-template",
        "chatml",
        "--reasoning",
        "off",
        "--no-webui",
    ],
}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Evaluate actual EEVE model inference against synthetic Phase 5 structured "
            "contracts without persisting prompts or model responses."
        ),
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=Path("tests/fixtures/dialogues.json"),
    )
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--case-limit", type=int)
    parser.add_argument("--timeout-seconds", type=float, default=120.0)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run one to three cases, print timing, and do not write evidence.",
    )
    return parser


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_constant(value: str) -> object:
    raise ValueError(f"non-finite JSON number: {value}")


def _read_fixture(path: Path) -> Mapping[str, object]:
    try:
        payload = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as error:
        raise ValueError("Unable to read strict dialogue fixture JSON.") from error
    if not isinstance(payload, Mapping):
        raise ValueError("Dialogue fixture root must be an object.")
    return payload


def _endpoint_base(endpoint: str) -> str:
    suffix = "/v1/chat/completions"
    if not isinstance(endpoint, str) or not endpoint.endswith(suffix):
        raise ValueError(f"endpoint must end with {suffix}.")
    return endpoint[: -len(suffix)]


def _preflight(endpoint: str, model: str) -> dict[str, object]:
    base_url = _endpoint_base(endpoint)
    with httpx.Client(trust_env=False, timeout=5.0) as client:
        health = client.get(base_url + "/health")
        health.raise_for_status()
        health_payload = health.json()
        if not isinstance(health_payload, Mapping) or health_payload.get("status") != "ok":
            raise RuntimeError("External llama-server is not ready.")
        models = client.get(base_url + "/v1/models")
        models.raise_for_status()
        models_payload = models.json()
    if not isinstance(models_payload, Mapping):
        raise RuntimeError("External llama-server returned an invalid model list.")
    aliases: set[str] = set()
    for key in ("data", "models"):
        entries = models_payload.get(key, [])
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, Mapping):
                continue
            for field in ("id", "name", "model"):
                value = entry.get(field)
                if isinstance(value, str):
                    aliases.add(value)
    if model not in aliases:
        raise RuntimeError("Requested model alias is not served by the endpoint.")
    return {
        "health_ready": True,
        "model_alias_verified": True,
    }


def _implementation_hashes() -> dict[str, str]:
    paths = (
        REPOSITORY_ROOT / "tools/evaluate_phase5_actual_model.py",
        REPOSITORY_ROOT / "src/game_translator/evaluation/phase5_actual.py",
        REPOSITORY_ROOT / "src/game_translator/infrastructure/ai/openai_stream.py",
        REPOSITORY_ROOT / "src/game_translator/infrastructure/ai/structured_codec.py",
        REPOSITORY_ROOT / "src/game_translator/application/translation_validation.py",
        REPOSITORY_ROOT
        / "src/game_translator/application/use_cases/translate_structured.py",
    )
    return {
        path.relative_to(REPOSITORY_ROOT).as_posix(): _sha256(path) for path in paths
    }


def build_report(
    evaluation: Phase5ActualEvaluation,
    *,
    input_path: Path,
    endpoint: str,
    model: str,
    started_at_utc: datetime,
    elapsed_seconds: float,
    preflight: Mapping[str, object],
) -> dict[str, object]:
    resolved_input = input_path.resolve(strict=True)
    return {
        "schema_version": 1,
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "classification": "ACTUAL_MODEL_SYNTHETIC_CORPUS_STRUCTURED_OUTPUT_EVIDENCE",
        "model_inference": True,
        "structured_output_evaluated": True,
        "actual_game_fixture": False,
        "translation_rubric_evaluated": False,
        "item_selection_quality_evaluated": False,
        "related_expression_generation_evaluated": False,
        "phase_5_full_gate": "NOT_EVALUATED",
        "limitations": [
            "The 100+ source sentences are synthetic and are not actual game captures.",
            "Stage 1 candidate item IDs, kinds, and exact surface spans are preseeded from "
            "the frozen fixture; this does not evaluate item-selection quality.",
            "Stage 2 related_items are schema-locked to an empty array; related-expression "
            "generation and quality are not evaluated.",
            "Translation semantic quality and the two-reviewer rubric are not evaluated.",
            "Artifact hashes and launch metadata are operator supplied; this evaluator "
            "verifies endpoint health and model alias but does not reread WSL artifact files.",
        ],
        "privacy": {
            "raw_prompts_persisted": False,
            "raw_responses_persisted": False,
            "per_case_fields": ["case_id", "status", "timing", "attempts"],
        },
        "environment": {
            "evaluator_platform": platform.platform(),
            "python": platform.python_version(),
            "pydantic": pydantic.__version__,
            "httpx": httpx.__version__,
            "external_server_runtime": "WSL",
        },
        "execution": {
            "started_at_utc": started_at_utc.isoformat(),
            "elapsed_seconds": round(elapsed_seconds, 3),
            "endpoint": endpoint,
            "model_alias": model,
            "stream": True,
            "n": 1,
            "maximum_repair_attempts": 1,
            "transmitted_schema_omits": ["maxLength"],
            "final_codec_and_business_validation_retained": True,
            **dict(preflight),
        },
        "inputs": {
            "dialogues_path": input_path.as_posix(),
            "dialogues_sha256": _sha256(resolved_input),
            "distinct_case_count": len(evaluation.cases),
        },
        "model_artifact": {**_MODEL_METADATA, "metadata_source": "operator_supplied"},
        "llama_server": {**_SERVER_METADATA, "metadata_source": "operator_supplied"},
        "implementation_files": _implementation_hashes(),
        "aggregate": evaluation.aggregate(),
        "cases": [case.to_report() for case in evaluation.cases],
    }


def _atomic_write(path: Path, report: Mapping[str, object]) -> None:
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
            json.dump(report, temporary, ensure_ascii=False, indent=2)
            temporary.write("\n")
            temporary.flush()
            os.fsync(temporary.fileno())
            temporary_path = Path(temporary.name)
        os.replace(temporary_path, path)
        temporary_path = None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _print_progress(evidence: CaseRunEvidence, completed: int, total: int) -> None:
    print(
        f"[{completed}/{total}] {evidence.case_id} "
        f"s1={evidence.stage1.status}/a{evidence.stage1.attempts}/"
        f"{evidence.stage1.total_ms:.1f}ms "
        f"s2={evidence.stage2.status}/a{evidence.stage2.attempts}/"
        f"{evidence.stage2.total_ms:.1f}ms",
        flush=True,
    )


def main() -> int:
    args = _parser().parse_args()
    case_limit = args.case_limit
    if case_limit is None:
        case_limit = 3 if args.dry_run else 100
    if args.dry_run and not 1 <= case_limit <= 3:
        raise ValueError("dry-run case-limit must be between one and three.")
    if not args.dry_run and case_limit < 100:
        raise ValueError("evidence runs require at least 100 distinct cases.")
    input_path = args.input.resolve(strict=True)
    output_path = args.output.resolve()
    if input_path == output_path or (
        output_path.exists() and os.path.samefile(input_path, output_path)
    ):
        raise ValueError("Report output must not alias the dialogue fixture.")
    preflight = _preflight(args.endpoint, args.model)
    fixture = _read_fixture(input_path)
    started_at_utc = datetime.now(UTC)
    started = time.perf_counter()
    with OpenAiCompatibleStreamClient(
        chat_completions_url=args.endpoint,
        model=args.model,
        timeout_seconds=args.timeout_seconds,
    ) as provider:
        evaluation = evaluate_actual_model_cases(
            fixture,
            provider,
            case_limit=case_limit,
            on_case_complete=_print_progress,
        )
    elapsed_seconds = time.perf_counter() - started
    aggregate = evaluation.aggregate()
    estimate_seconds = elapsed_seconds / case_limit * 100
    print(
        f"cases={case_limit} elapsed={elapsed_seconds:.1f}s "
        f"estimated_100_cases={estimate_seconds:.1f}s "
        f"complete_first={aggregate['complete_case_first_pass_successes']} "
        f"complete_after_repair={aggregate['complete_case_after_repair_successes']}",
        flush=True,
    )
    if args.dry_run:
        print("dry-run: evidence not written", flush=True)
        return 0
    report = build_report(
        evaluation,
        input_path=args.input,
        endpoint=args.endpoint,
        model=args.model,
        started_at_utc=started_at_utc,
        elapsed_seconds=elapsed_seconds,
        preflight=preflight,
    )
    _atomic_write(output_path, report)
    print(output_path, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
