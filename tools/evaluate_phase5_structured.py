from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import tempfile
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pydantic

from game_translator.evaluation.phase5_replay import replay_phase5_dialogues

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Replay Phase 5 structured-output contracts without model inference.",
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=Path("tests/fixtures/dialogues.json"),
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("docs/evidence/phase5-structured-synthetic-report.json"),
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


def _read_fixture(path: Path) -> dict[str, object]:
    try:
        value = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as error:
        raise ValueError("Unable to read strict dialogue fixture JSON.") from error
    if not isinstance(value, dict):
        raise ValueError("Dialogue fixture root must be an object.")
    return value


def _implementation_hashes() -> dict[str, str]:
    paths = (
        REPOSITORY_ROOT / "tools" / "evaluate_phase5_structured.py",
        REPOSITORY_ROOT / "src/game_translator/domain/translation.py",
        REPOSITORY_ROOT / "src/game_translator/application/translation_validation.py",
        REPOSITORY_ROOT
        / "src/game_translator/application/use_cases/translate_structured.py",
        REPOSITORY_ROOT
        / "src/game_translator/infrastructure/ai/structured_codec.py",
        REPOSITORY_ROOT / "src/game_translator/evaluation/phase5_replay.py",
    )
    return {
        path.relative_to(REPOSITORY_ROOT).as_posix(): _sha256(path) for path in paths
    }


def build_report(input_path: Path) -> dict[str, object]:
    resolved_input = input_path.resolve(strict=True)
    fixture = _read_fixture(resolved_input)
    summary = replay_phase5_dialogues(fixture)
    schema_path = REPOSITORY_ROOT / "tests/fixtures/schemas/dialogues.schema.json"
    lock_path = REPOSITORY_ROOT / "tests/fixtures/fixture-set.sha256"
    return {
        "schema_version": 1,
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "classification": "SYNTHETIC_NON_GATE",
        "model_inference": False,
        "phase_5_actual_model_gate": "NOT_EVALUATED",
        "environment": {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "pydantic": pydantic.__version__,
            "httpx": httpx.__version__,
        },
        "inputs": {
            "dialogues_path": input_path.as_posix(),
            "dialogues_sha256": _sha256(resolved_input),
            "dialogues_schema_sha256": _sha256(schema_path),
            "fixture_set_lock_sha256": _sha256(lock_path),
            "fixture_set_fingerprint": lock_path.read_text(encoding="utf-8").strip(),
        },
        "implementation_files": _implementation_hashes(),
        "replay_contract": {
            "modes_per_stage": [
                "valid_first_pass",
                "malformed_then_single_repair",
                "malformed_twice_fail_closed",
            ],
            "stream_chunks_per_valid_response_minimum": 3,
            "actual_model_translation_quality_evaluated": False,
        },
        "results": asdict(summary),
    }


def _atomic_write(path: Path, report: dict[str, object]) -> None:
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


def main() -> int:
    args = _parser().parse_args()
    input_path = args.input.resolve(strict=True)
    output_path = args.output.resolve()
    if input_path == output_path or (
        output_path.exists() and os.path.samefile(input_path, output_path)
    ):
        raise ValueError("Report output must not alias the dialogue fixture.")
    report = build_report(args.input)
    _atomic_write(output_path, report)
    results = report["results"]
    print(
        f"cases={results['case_count']}, "
        f"first={results['stage1_first_pass_successes']}+"
        f"{results['stage2_first_pass_successes']}, "
        f"repair={results['stage1_repair_successes']}+"
        f"{results['stage2_repair_successes']}, gate=NOT_EVALUATED"
    )
    print(output_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
