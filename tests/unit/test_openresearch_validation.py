from __future__ import annotations

import copy
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from game_translator.openresearch.validation import (
    OpenResearchValidationError,
    _check_internal_references,
    load_and_validate_openresearch,
    main,
)

ROOT = Path(__file__).resolve().parents[2]
OPENRESEARCH_ROOT = ROOT / "docs" / "openresearch"
REQUIREMENTS_PATH = ROOT / "docs" / "requirements-v2.0.md"


def _copy_registry(tmp_path: Path) -> Path:
    destination = tmp_path / "openresearch"
    shutil.copytree(OPENRESEARCH_ROOT, destination)
    return destination


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, payload: dict) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _git(repository: Path, *arguments: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-C", str(repository), *arguments],
        check=True,
        capture_output=True,
    )


def _refresh_index_hash(registry: Path, section: str, identifier: str) -> None:
    index_path = registry / "index.json"
    index = _read_json(index_path)
    id_key = {
        "questions": "question_id",
        "experiments": "experiment_id",
        "decisions": "decision_id",
    }[section]
    record = next(item for item in index[section] if item[id_key] == identifier)
    record["sha256"] = _sha256(registry / record["path"])
    _write_json(index_path, index)


def _refresh_schema_hash(registry: Path, schema_kind: str) -> None:
    index_path = registry / "index.json"
    index = _read_json(index_path)
    record = next(item for item in index["schemas"] if item["schema_kind"] == schema_kind)
    record["sha256"] = _sha256(registry / record["path"])
    _write_json(index_path, index)


def _promote_to_fake_gate(registry: Path, *, artifact: dict) -> None:
    manifest_path = registry / "experiments" / "OR-E-0002" / "manifest.json"
    manifest = _read_json(manifest_path)
    manifest["status"] = "RUNNING"
    manifest["evidence_scope"] = "ACTUAL_GAME"
    manifest["evidence_class"] = "PREREGISTERED_EXPERIMENT"
    manifest["registration"].update(
        {
            "timing": "PROSPECTIVE",
            "registered_before_execution": True,
            "manifest_frozen": True,
        }
    )
    manifest["gate"].update(
        {
            "eligibility": "ELIGIBLE",
            "outcome": "PASS",
            "target": None,
            "decision_id": "OR-D-0001",
        }
    )
    manifest["raw_evidence"] = {
        "available": True,
        "seal_status": "SEALED",
        "artifacts": [artifact],
        "unavailability_reason": None,
    }
    manifest["reported_observation"] = None
    manifest["conclusion"]["experiment_outcome"] = "REFUTES"
    _write_json(manifest_path, manifest)
    _refresh_index_hash(registry, "experiments", "OR-E-0002")

    decision_path = registry / "decisions" / "OR-D-0001.json"
    decision = _read_json(decision_path)
    decision["status"] = "PROPOSED"
    decision["experiment_ids"] = ["OR-E-0002"]
    decision["gate_effect"] = "NONE"
    decision["gate_target"] = None
    decision["gate_outcome"] = None
    _write_json(decision_path, decision)
    _refresh_index_hash(registry, "decisions", "OR-D-0001")


def _validate(registry: Path):
    return load_and_validate_openresearch(
        registry,
        requirements_path=REQUIREMENTS_PATH,
        repository_root=ROOT,
    )


def _walk_json(value):
    yield value
    if isinstance(value, dict):
        for child in value.values():
            yield from _walk_json(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_json(child)


def test_canonical_registry_is_valid_and_rosetta_smoke_is_observation_only() -> None:
    bundle = _validate(OPENRESEARCH_ROOT)

    assert len(bundle.source_ledger["entries"]) == 29
    assert set(bundle.questions) == {
        "OR-Q-0001",
        "OR-Q-0002",
        "OR-Q-0003",
        "OR-Q-0004",
        "OR-Q-0005",
    }
    assert set(bundle.experiments) == {
        "OR-E-0001",
        "OR-E-0002",
        "OR-E-0003",
        "OR-E-0004",
        "OR-E-0005",
        "OR-E-0006",
    }
    assert set(bundle.decisions) == {"OR-D-0001"}

    observation = bundle.experiments["OR-E-0001"]
    assert observation["evidence_class"] == "OBSERVATION_ONLY"
    assert observation["evidence_scope"] == "SYNTHETIC"
    assert observation["gate"] == {
        "eligibility": "NON_GATE",
        "outcome": "NOT_EVALUATED",
        "target": None,
        "reason": observation["gate"]["reason"],
        "decision_id": None,
    }
    assert observation["raw_evidence"]["available"] is False
    assert observation["reported_observation"]["request_count"] == 96
    assert observation["conclusion"]["experiment_outcome"] == "INCONCLUSIVE"

    for experiment_id in (
        "OR-E-0002",
        "OR-E-0003",
        "OR-E-0004",
        "OR-E-0006",
    ):
        planned = bundle.experiments[experiment_id]
        assert planned["status"] == "PLANNED"
        assert planned["evidence_class"] == "PLANNED_EXPERIMENT"
        assert planned["gate"]["eligibility"] == "NON_GATE"
        assert planned["gate"]["outcome"] == "NOT_EVALUATED"
        assert planned["raw_evidence"]["available"] is False
        assert planned["reported_observation"] is None

    actual_game_latency = bundle.experiments["OR-E-0004"]
    assert "700 ms" in actual_game_latency["hypothesis"]["statement"]
    assert "1000 ms" in actual_game_latency["hypothesis"]["statement"]
    assert "maximum" in actual_game_latency["design"]["metrics"][0][
        "success_criterion"
    ]

    completed = bundle.experiments["OR-E-0005"]
    assert completed["status"] == "COMPLETED"
    assert completed["evidence_class"] == "PREREGISTERED_EXPERIMENT"
    assert completed["registration"]["manifest_frozen"] is True
    assert completed["gate"]["eligibility"] == "NON_GATE"
    assert completed["gate"]["outcome"] == "NOT_EVALUATED"
    assert completed["raw_evidence"]["available"] is True
    assert completed["raw_evidence"]["seal_status"] == "SEALED"
    assert len(completed["raw_evidence"]["artifacts"]) == 3
    assert completed["reported_observation"]["request_count"] == 100
    assert completed["conclusion"]["experiment_outcome"] == "REFUTES"


def test_implementation_hash_uses_recorded_commit_and_falls_back_to_worktree(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    implementation = repository / "src" / "example.py"
    implementation.parent.mkdir(parents=True)
    _git(repository.parent, "init", str(repository))
    _git(repository, "config", "user.email", "openresearch@example.invalid")
    _git(repository, "config", "user.name", "OPENRESEARCH Test")
    implementation.write_bytes(b"SEALED = True\n")
    _git(repository, "add", "src/example.py")
    _git(repository, "commit", "-m", "seal implementation")
    git_commit = _git(repository, "rev-parse", "HEAD").stdout.decode().strip()
    sealed_sha256 = _sha256(implementation)
    implementation.write_bytes(b"SEALED = False\n")
    manifest = {
        "internal_references": [],
        "reproducibility": {
            "git_commit": git_commit,
            "implementation_hashes": [
                {
                    "path": "src/example.py",
                    "sha256": sealed_sha256,
                    "verification": "INDEPENDENTLY_VERIFIED",
                }
            ],
        },
    }

    assert (
        _check_internal_references(
            experiments={"OR-E-TEST": manifest},
            repository_root=repository,
        )
        == []
    )

    manifest_without_commit = copy.deepcopy(manifest)
    manifest_without_commit["reproducibility"]["git_commit"] = None
    assert _check_internal_references(
        experiments={"OR-E-TEST": manifest_without_commit},
        repository_root=repository,
    ) == ["experiment OR-E-TEST: implementation SHA-256 mismatch"]


def test_cli_reports_structural_success_without_claiming_a_gate(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert (
        main(
            [
                str(OPENRESEARCH_ROOT),
                "--requirements",
                str(REQUIREMENTS_PATH),
                "--repository-root",
                str(ROOT),
            ]
        )
        == 0
    )
    output = capsys.readouterr().out
    assert "OPENRESEARCH validation passed" in output
    assert "observations=1" in output
    assert "Gate passed" not in output


def test_every_explicit_schema_object_rejects_unknown_fields() -> None:
    for schema_path in sorted((OPENRESEARCH_ROOT / "schemas").glob("*.schema.json")):
        schema = _read_json(schema_path)
        explicit_objects = [
            node
            for node in _walk_json(schema)
            if isinstance(node, dict) and node.get("type") == "object"
        ]
        assert explicit_objects
        assert all(node.get("additionalProperties") is False for node in explicit_objects)


def test_schema_hash_and_external_dynamic_reference_are_rejected(tmp_path: Path) -> None:
    registry = _copy_registry(tmp_path)
    schema_path = registry / "schemas" / "question.schema.json"
    schema = _read_json(schema_path)
    schema["properties"]["title"] = {"$dynamicRef": "data:application/json,true"}
    _write_json(schema_path, schema)

    with pytest.raises(OpenResearchValidationError, match="index SHA-256 mismatch"):
        _validate(registry)

    _refresh_schema_hash(registry, "question")
    with pytest.raises(
        OpenResearchValidationError,
        match=r"unsupported external \$dynamicRef",
    ):
        _validate(registry)

    schema["properties"]["title"] = {"$dynamicRef": "#/$defs/not-present"}
    _write_json(schema_path, schema)
    _refresh_schema_hash(registry, "question")
    with pytest.raises(
        OpenResearchValidationError,
        match=r"missing local \$dynamicRef",
    ):
        _validate(registry)


def test_index_hash_mismatch_is_rejected(tmp_path: Path) -> None:
    registry = _copy_registry(tmp_path)
    question_path = registry / "questions" / "OR-Q-0001.json"
    question = _read_json(question_path)
    question["title"] = "Changed without updating the index"
    _write_json(question_path, question)

    with pytest.raises(OpenResearchValidationError, match="index SHA-256 mismatch"):
        _validate(registry)


def test_duplicate_json_key_and_nan_are_rejected(tmp_path: Path) -> None:
    registry = _copy_registry(tmp_path)
    question_path = registry / "questions" / "OR-Q-0001.json"
    question_path.write_text(
        '{"question_id":"OR-Q-0001","question_id":"OR-Q-0001"}',
        encoding="utf-8",
    )
    with pytest.raises(OpenResearchValidationError, match="duplicate object key"):
        _validate(registry)

    registry = _copy_registry(tmp_path / "nan-case")
    manifest_path = registry / "experiments" / "OR-E-0001" / "manifest.json"
    manifest_path.write_text('{"temperature":NaN}', encoding="utf-8")
    with pytest.raises(OpenResearchValidationError, match="non-standard number"):
        _validate(registry)


def test_observation_only_cannot_be_promoted_to_a_gate(tmp_path: Path) -> None:
    registry = _copy_registry(tmp_path)
    manifest_path = registry / "experiments" / "OR-E-0001" / "manifest.json"
    manifest = _read_json(manifest_path)
    manifest["gate"]["eligibility"] = "ELIGIBLE"
    manifest["gate"]["outcome"] = "PASS"
    manifest["gate"]["decision_id"] = "OR-D-0001"
    _write_json(manifest_path, manifest)
    _refresh_index_hash(registry, "experiments", "OR-E-0001")

    with pytest.raises(OpenResearchValidationError) as caught:
        _validate(registry)

    message = str(caught.value)
    assert "OBSERVATION_ONLY must be NON_GATE / NOT_EVALUATED" in message
    assert "missing raw evidence must be NON_GATE / NOT_EVALUATED" in message


def test_gate_pass_rejects_unverifiable_external_evidence_and_incoherent_state(
    tmp_path: Path,
) -> None:
    registry = _copy_registry(tmp_path)
    _promote_to_fake_gate(
        registry,
        artifact={
            "artifact_id": "OR-A-NOWHERE",
            "storage": "EXTERNAL_IMMUTABLE",
            "path": None,
            "sha256": "a" * 64,
            "size_bytes": 1,
            "media_type": "application/json",
            "verification": "INDEPENDENTLY_VERIFIED",
            "created_at": "2026-08-22T00:00:00Z",
            "contains_sensitive_data": False,
        },
    )

    with pytest.raises(OpenResearchValidationError) as caught:
        _validate(registry)

    message = str(caught.value)
    assert "v0.1 ELIGIBLE evidence permits only REPOSITORY artifacts" in message
    assert "operator-reported-only hashes are NON_GATE" in message
    assert "complete captured reproducibility record" in message
    assert "FINAL / GATE_DECISION" in message
    assert "Gate outcome requires a target" in message
    assert "Gate outcome requires COMPLETED status" in message
    assert "PASS requires SUPPORTS experiment conclusion" in message
    assert "Gate outcome needs reported results" in message


def test_repository_artifact_rejects_windows_ads_path(tmp_path: Path) -> None:
    registry = _copy_registry(tmp_path)
    _promote_to_fake_gate(
        registry,
        artifact={
            "artifact_id": "OR-A-ADS",
            "storage": "REPOSITORY",
            "path": ("docs/openresearch/evidence/OR-E-0002/run-0001/raw.json:sealed"),
            "sha256": "b" * 64,
            "size_bytes": 1,
            "media_type": "application/json",
            "verification": "INDEPENDENTLY_VERIFIED",
            "created_at": "2026-08-22T00:00:00Z",
            "contains_sensitive_data": False,
        },
    )

    with pytest.raises(
        OpenResearchValidationError,
        match="repository artifact path is unsafe or missing",
    ):
        _validate(registry)


def test_unexecuted_plan_cannot_claim_results_or_gate_eligibility(
    tmp_path: Path,
) -> None:
    registry = _copy_registry(tmp_path)
    manifest_path = registry / "experiments" / "OR-E-0002" / "manifest.json"
    manifest = _read_json(manifest_path)
    manifest["gate"]["eligibility"] = "ELIGIBLE"
    manifest["reported_observation"] = copy.deepcopy(
        _read_json(registry / "experiments" / "OR-E-0001" / "manifest.json")
    )["reported_observation"]
    _write_json(manifest_path, manifest)
    _refresh_index_hash(registry, "experiments", "OR-E-0002")

    with pytest.raises(OpenResearchValidationError) as caught:
        _validate(registry)

    message = str(caught.value)
    assert "PLANNED_EXPERIMENT must be NON_GATE / NOT_EVALUATED" in message
    assert "unexecuted plan cannot report observations" in message


def test_synthetic_preregistered_record_is_still_non_gate(tmp_path: Path) -> None:
    registry = _copy_registry(tmp_path)
    manifest_path = registry / "experiments" / "OR-E-0001" / "manifest.json"
    manifest = _read_json(manifest_path)
    manifest["evidence_class"] = "PREREGISTERED_EXPERIMENT"
    manifest["registration"].update(
        {
            "timing": "PROSPECTIVE",
            "registered_before_execution": True,
        }
    )
    manifest["reported_observation"] = None
    manifest["gate"]["eligibility"] = "ELIGIBLE"
    _write_json(manifest_path, manifest)
    _refresh_index_hash(registry, "experiments", "OR-E-0001")

    with pytest.raises(OpenResearchValidationError, match="SYNTHETIC evidence must be"):
        _validate(registry)


def test_unindexed_question_and_unsafe_index_path_are_rejected(tmp_path: Path) -> None:
    registry = _copy_registry(tmp_path)
    extra = registry / "questions" / "OR-Q-9999.json"
    payload = copy.deepcopy(_read_json(registry / "questions" / "OR-Q-0001.json"))
    payload["question_id"] = "OR-Q-9999"
    _write_json(extra, payload)

    with pytest.raises(OpenResearchValidationError, match="unindexed files present"):
        _validate(registry)

    extra.unlink()
    index_path = registry / "index.json"
    index = _read_json(index_path)
    index["questions"][0]["path"] = "questions/../OR-Q-0001.json"
    _write_json(index_path, index)
    with pytest.raises(OpenResearchValidationError, match="unsafe repository-relative path"):
        _validate(registry)


def test_unknown_requirement_and_nonreciprocal_reference_are_rejected(
    tmp_path: Path,
) -> None:
    registry = _copy_registry(tmp_path)
    question_path = registry / "questions" / "OR-Q-0001.json"
    question = _read_json(question_path)
    question["requirement_ids"].append("UNKNOWN-999")
    question["experiment_ids"] = []
    _write_json(question_path, question)
    _refresh_index_hash(registry, "questions", "OR-Q-0001")

    with pytest.raises(OpenResearchValidationError) as caught:
        _validate(registry)

    message = str(caught.value)
    assert "unknown requirement 'UNKNOWN-999'" in message
    assert "reference is not reciprocal" in message


def test_unstored_source_snapshot_cannot_claim_a_hash(tmp_path: Path) -> None:
    registry = _copy_registry(tmp_path)
    ledger_path = registry / "sources" / "ledger.json"
    ledger = _read_json(ledger_path)
    ledger["entries"][0]["snapshot"]["sha256"] = "a" * 64
    _write_json(ledger_path, ledger)
    index_path = registry / "index.json"
    index = _read_json(index_path)
    index["source_ledger"]["sha256"] = _sha256(ledger_path)
    _write_json(index_path, index)

    with pytest.raises(OpenResearchValidationError, match="unstored snapshot"):
        _validate(registry)
