from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, NoReturn

from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import SchemaError

REQUIREMENT_ID_PATTERN = re.compile(r"\b[A-Z][A-Z0-9]*-\d{3}\b")
SYNTHETIC_NON_GATE_SCOPES = frozenset(
    {"ACTUAL_MODEL_SYNTHETIC", "SYNTHETIC", "TRANSPORT_SMOKE", "DOCUMENTARY"}
)
SCHEMA_BY_DOCUMENT_KIND = {
    "index": "index.schema.json",
    "source_ledger": "source-ledger.schema.json",
    "question": "question.schema.json",
    "experiment": "experiment-manifest.schema.json",
    "decision": "decision.schema.json",
}


@dataclass(frozen=True, slots=True)
class OpenResearchBundle:
    root: Path
    index: dict[str, Any]
    source_ledger: dict[str, Any]
    questions: dict[str, dict[str, Any]]
    experiments: dict[str, dict[str, Any]]
    decisions: dict[str, dict[str, Any]]


class OpenResearchValidationError(ValueError):
    def __init__(self, issues: list[str] | tuple[str, ...]) -> None:
        self.issues = tuple(issues)
        super().__init__("\n".join(self.issues))


def _reject_json_constant(value: str) -> NoReturn:
    raise ValueError(f"non-standard number {value!r}")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    for key, value in pairs:
        if key in payload:
            raise ValueError(f"duplicate object key {key!r}")
        payload[key] = value
    return payload


def _walk_values(value: Any):
    yield value
    if isinstance(value, dict):
        for child in value.values():
            yield from _walk_values(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_values(child)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(
            path.read_text(encoding="utf-8"),
            parse_constant=_reject_json_constant,
            object_pairs_hook=_reject_duplicate_keys,
        )
    except FileNotFoundError as error:
        raise OpenResearchValidationError([f"{path}: file does not exist"]) from error
    except (OSError, UnicodeError, ValueError) as error:
        raise OpenResearchValidationError([f"{path}: cannot read JSON: {error}"]) from error
    if not isinstance(payload, dict):
        raise OpenResearchValidationError([f"{path}: top-level value must be an object"])
    if any(
        isinstance(value, float) and not math.isfinite(value) for value in _walk_values(payload)
    ):
        raise OpenResearchValidationError([f"{path}: non-finite numbers are forbidden"])
    return payload


def _json_path(parts: list[Any]) -> str:
    return "$" + "".join(f"[{part}]" if isinstance(part, int) else f".{part}" for part in parts)


def _check_local_schema_references(schema: dict[str, Any]) -> list[str]:
    issues: list[str] = []
    for node in _walk_values(schema):
        if not isinstance(node, dict):
            continue
        for keyword in ("$ref", "$dynamicRef", "$recursiveRef"):
            if keyword not in node:
                continue
            reference = node[keyword]
            if reference == "#":
                continue
            if not isinstance(reference, str) or not reference.startswith("#/"):
                issues.append(f"unsupported external {keyword} {reference!r}")
                continue
            target: Any = schema
            try:
                for raw_part in reference[2:].split("/"):
                    part = raw_part.replace("~1", "/").replace("~0", "~")
                    if isinstance(target, dict):
                        target = target[part]
                    elif isinstance(target, list):
                        target = target[int(part)]
                    else:
                        raise KeyError(part)
            except (KeyError, IndexError, TypeError, ValueError):
                issues.append(f"missing local {keyword} {reference!r}")
    return issues


def _validate_against_schema(
    *, document_path: Path, payload: dict[str, Any], schema_path: Path
) -> list[str]:
    try:
        schema = _read_json(schema_path)
        Draft202012Validator.check_schema(schema)
    except (OpenResearchValidationError, SchemaError) as error:
        return [f"{schema_path}: invalid schema: {error}"]

    reference_issues = _check_local_schema_references(schema)
    if reference_issues:
        return [f"{schema_path}: {issue}" for issue in reference_issues]

    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    errors = sorted(
        validator.iter_errors(payload),
        key=lambda item: tuple(str(part) for part in item.absolute_path),
    )
    return [
        f"{document_path}:{_json_path(list(error.absolute_path))}: {error.message}"
        for error in errors
    ]


def _safe_relative_path(root: Path, relative_path: str) -> Path | None:
    if "\\" in relative_path or ":" in relative_path:
        return None
    pure_path = PurePosixPath(relative_path)
    if pure_path.is_absolute() or not pure_path.parts or ".." in pure_path.parts:
        return None
    try:
        resolved_root = root.resolve()
        candidate = (resolved_root / Path(*pure_path.parts)).resolve()
        candidate.relative_to(resolved_root)
    except (OSError, RuntimeError, ValueError):
        return None
    return candidate


def _is_git_tracked(repository_root: Path, relative_path: str) -> bool:
    try:
        result = subprocess.run(
            [
                "git",
                "-C",
                str(repository_root),
                "ls-files",
                "--error-unmatch",
                "--",
                relative_path,
            ],
            check=False,
            capture_output=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _git_blob_sha256(
    repository_root: Path,
    git_commit: str,
    relative_path: str,
) -> str | None:
    try:
        result = subprocess.run(
            [
                "git",
                "-C",
                str(repository_root),
                "cat-file",
                "blob",
                f"{git_commit}:{relative_path}",
            ],
            check=False,
            capture_output=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return hashlib.sha256(result.stdout).hexdigest()


def _known_requirement_ids(requirements_path: Path) -> frozenset[str]:
    try:
        contents = requirements_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise OpenResearchValidationError(
            [f"{requirements_path}: cannot read requirements: {error}"]
        ) from error
    return frozenset(REQUIREMENT_ID_PATTERN.findall(contents))


def _check_unique_index_entries(
    entries: list[dict[str, Any]], *, id_key: str, label: str
) -> list[str]:
    issues: list[str] = []
    seen_ids: set[str] = set()
    seen_paths: set[str] = set()
    for index, entry in enumerate(entries):
        identifier = entry.get(id_key)
        path = entry.get("path")
        if identifier in seen_ids:
            issues.append(f"{label}[{index}].{id_key}: duplicate ID {identifier!r}")
        if path in seen_paths:
            issues.append(f"{label}[{index}].path: duplicate path {path!r}")
        if isinstance(identifier, str):
            seen_ids.add(identifier)
        if isinstance(path, str):
            seen_paths.add(path)
    return issues


def _check_schema_registry(*, root: Path, index: dict[str, Any]) -> list[str]:
    issues: list[str] = []
    expected = {kind: f"schemas/{filename}" for kind, filename in SCHEMA_BY_DOCUMENT_KIND.items()}
    records = index.get("schemas")
    if not isinstance(records, list):
        return ["index.schemas: required schema hash registry is missing"]

    seen_kinds: set[str] = set()
    seen_paths: set[str] = set()
    for position, record in enumerate(records):
        if not isinstance(record, dict):
            issues.append(f"index.schemas[{position}]: record must be an object")
            continue
        kind = record.get("schema_kind")
        path_value = record.get("path")
        if kind in seen_kinds:
            issues.append(f"index.schemas[{position}].schema_kind: duplicate {kind!r}")
        if path_value in seen_paths:
            issues.append(f"index.schemas[{position}].path: duplicate {path_value!r}")
        if isinstance(kind, str):
            seen_kinds.add(kind)
        if isinstance(path_value, str):
            seen_paths.add(path_value)
        expected_path = expected.get(kind)
        if expected_path is None or path_value != expected_path:
            issues.append(
                f"index.schemas[{position}]: expected path {expected_path!r} for kind {kind!r}"
            )
            continue
        path = _safe_relative_path(root, path_value)
        if path is None or not path.is_file():
            issues.append(f"index.schemas[{position}]: schema path is unsafe or missing")
        elif _sha256(path) != record.get("sha256"):
            issues.append(f"{path_value}: index SHA-256 mismatch")

    missing = set(expected).difference(seen_kinds)
    if missing:
        issues.append(f"index.schemas: missing schema kinds {sorted(missing)!r}")
    actual_paths = _relative_inventory(root, "schemas/*.schema.json")
    expected_paths = set(expected.values())
    if unexpected := actual_paths.difference(expected_paths):
        issues.append(f"schemas inventory: unregistered files {sorted(unexpected)!r}")
    if absent := expected_paths.difference(actual_paths):
        issues.append(f"schemas inventory: required files missing {sorted(absent)!r}")
    return issues


def _load_indexed_documents(
    *,
    root: Path,
    entries: list[dict[str, Any]],
    id_key: str,
    schema_path: Path,
    label: str,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    documents: dict[str, dict[str, Any]] = {}
    issues = _check_unique_index_entries(entries, id_key=id_key, label=label)
    for index, entry in enumerate(entries):
        identifier = entry.get(id_key)
        relative_path = entry.get("path")
        if not isinstance(identifier, str) or not isinstance(relative_path, str):
            continue
        path = _safe_relative_path(root, relative_path)
        if path is None:
            issues.append(f"{label}[{index}].path: unsafe repository-relative path")
            continue
        try:
            payload = _read_json(path)
        except OpenResearchValidationError as error:
            issues.extend(error.issues)
            continue
        actual_sha256 = _sha256(path)
        if actual_sha256 != entry.get("sha256"):
            issues.append(
                f"{relative_path}: index SHA-256 mismatch "
                f"(expected {entry.get('sha256')}, actual {actual_sha256})"
            )
        issues.extend(
            _validate_against_schema(
                document_path=path,
                payload=payload,
                schema_path=schema_path,
            )
        )
        if payload.get(id_key) != identifier:
            issues.append(
                f"{relative_path}: {id_key} {payload.get(id_key)!r} does not match "
                f"index value {identifier!r}"
            )
        documents[identifier] = payload
    return documents, issues


def _relative_inventory(root: Path, pattern: str) -> set[str]:
    inventory: set[str] = set()
    try:
        resolved_root = root.resolve()
    except (OSError, RuntimeError):
        return inventory
    for path in root.glob(pattern):
        try:
            resolved = path.resolve()
            resolved.relative_to(resolved_root)
            inventory.add(path.relative_to(root).as_posix())
        except (OSError, RuntimeError, ValueError):
            inventory.add(path.relative_to(root).as_posix())
    return inventory


def _check_inventory(
    *, root: Path, entries: list[dict[str, Any]], pattern: str, label: str
) -> list[str]:
    indexed = {entry.get("path") for entry in entries if isinstance(entry.get("path"), str)}
    actual = _relative_inventory(root, pattern)
    issues: list[str] = []
    if missing := indexed.difference(actual):
        issues.append(f"{label}: indexed files missing from inventory {sorted(missing)!r}")
    if unindexed := actual.difference(indexed):
        issues.append(f"{label}: unindexed files present {sorted(unindexed)!r}")
    return issues


def _check_requirement_references(
    payloads: dict[str, dict[str, Any]], *, known_ids: frozenset[str], label: str
) -> list[str]:
    issues: list[str] = []
    for identifier, payload in payloads.items():
        for requirement_id in payload.get("requirement_ids", []):
            if requirement_id not in known_ids:
                issues.append(f"{label} {identifier}: unknown requirement {requirement_id!r}")
    return issues


def _check_source_ledger(*, root: Path, ledger: dict[str, Any]) -> tuple[set[str], list[str]]:
    issues: list[str] = []
    source_ids: set[str] = set()
    for index, entry in enumerate(ledger.get("entries", [])):
        source_id = entry.get("source_id")
        if source_id in source_ids:
            issues.append(f"sources.entries[{index}].source_id: duplicate ID {source_id!r}")
        if isinstance(source_id, str):
            source_ids.add(source_id)

        license_record = entry.get("license", {})
        if (
            license_record.get("status") == "NOASSERTION"
            and license_record.get("spdx_expression") is not None
        ):
            issues.append(f"sources.entries[{index}].license: NOASSERTION cannot claim SPDX terms")

        snapshot = entry.get("snapshot", {})
        stored = snapshot.get("stored")
        path_value = snapshot.get("path")
        sha256 = snapshot.get("sha256")
        if stored is False and (path_value is not None or sha256 is not None):
            issues.append(
                f"sources.entries[{index}].snapshot: an unstored snapshot cannot have path/hash"
            )
        if stored is True:
            if not isinstance(path_value, str) or not isinstance(sha256, str):
                issues.append(f"sources.entries[{index}].snapshot: stored snapshot needs path/hash")
                continue
            path = _safe_relative_path(root, path_value)
            if path is None or not path.is_file():
                issues.append(f"sources.entries[{index}].snapshot: path is unsafe or missing")
            elif _sha256(path) != sha256:
                issues.append(f"sources.entries[{index}].snapshot: SHA-256 mismatch")
    return source_ids, issues


def _check_reference_set(
    *,
    owner_label: str,
    references: list[str],
    known: set[str],
    reference_label: str,
) -> list[str]:
    return [
        f"{owner_label}: unknown {reference_label} {reference!r}"
        for reference in references
        if reference not in known
    ]


def _check_reciprocal_question_experiments(
    *,
    questions: dict[str, dict[str, Any]],
    experiments: dict[str, dict[str, Any]],
) -> list[str]:
    issues: list[str] = []
    for question_id, question in questions.items():
        for experiment_id in question.get("experiment_ids", []):
            experiment = experiments.get(experiment_id)
            if experiment is not None and question_id not in experiment.get("question_ids", []):
                issues.append(
                    f"question {question_id} and experiment {experiment_id}: "
                    "reference is not reciprocal"
                )
    for experiment_id, experiment in experiments.items():
        for question_id in experiment.get("question_ids", []):
            question = questions.get(question_id)
            if question is not None and experiment_id not in question.get("experiment_ids", []):
                issues.append(
                    f"experiment {experiment_id} and question {question_id}: "
                    "reference is not reciprocal"
                )
    return issues


def _check_raw_artifact(
    *,
    artifact: dict[str, Any],
    repository_root: Path,
    experiment_id: str,
    label: str,
) -> list[str]:
    issues: list[str] = []
    storage = artifact.get("storage")
    path_value = artifact.get("path")
    if storage == "REPOSITORY":
        if not isinstance(path_value, str):
            return [f"{label}: REPOSITORY artifact needs a path"]
        parts = PurePosixPath(path_value).parts
        expected_prefix = ("docs", "openresearch", "evidence", experiment_id)
        if len(parts) < 6 or parts[:4] != expected_prefix:
            issues.append(
                f"{label}: REPOSITORY raw evidence must be under "
                f"docs/openresearch/evidence/{experiment_id}/<run>/"
            )
        path = _safe_relative_path(repository_root, path_value)
        if path is None or not path.is_file():
            return [f"{label}: repository artifact path is unsafe or missing"]
        if not _is_git_tracked(repository_root, path_value):
            issues.append(f"{label}: repository artifact is not Git-tracked")
        if path.stat().st_size <= 0:
            issues.append(f"{label}: raw evidence file must not be empty")
        if path.stat().st_size != artifact.get("size_bytes"):
            issues.append(f"{label}: byte size mismatch")
        if _sha256(path) != artifact.get("sha256"):
            issues.append(f"{label}: SHA-256 mismatch")
        if artifact.get("contains_sensitive_data") is True:
            issues.append(f"{label}: sensitive raw evidence must not be repository-tracked")
    elif path_value is not None:
        issues.append(f"{label}: non-repository artifact path must be null")
    return issues


def _check_experiment_semantics(
    *,
    experiment_id: str,
    manifest: dict[str, Any],
    decisions: dict[str, dict[str, Any]],
    repository_root: Path,
) -> list[str]:
    issues: list[str] = []
    evidence_class = manifest.get("evidence_class")
    evidence_scope = manifest.get("evidence_scope")
    registration = manifest.get("registration", {})
    gate = manifest.get("gate", {})
    raw = manifest.get("raw_evidence", {})
    artifacts = raw.get("artifacts", [])

    if evidence_class == "OBSERVATION_ONLY":
        if registration.get("timing") != "RETROSPECTIVE":
            issues.append(f"experiment {experiment_id}: observation must be RETROSPECTIVE")
        if registration.get("registered_before_execution") is not False:
            issues.append(f"experiment {experiment_id}: observation cannot claim preregistration")
        if gate.get("eligibility") != "NON_GATE" or gate.get("outcome") != "NOT_EVALUATED":
            issues.append(
                f"experiment {experiment_id}: OBSERVATION_ONLY must be NON_GATE / NOT_EVALUATED"
            )
        if manifest.get("reported_observation") is None:
            issues.append(f"experiment {experiment_id}: observation needs a reported_observation")

    if evidence_class == "PLANNED_EXPERIMENT":
        if manifest.get("status") != "PLANNED":
            issues.append(f"experiment {experiment_id}: planned evidence must be PLANNED")
        if (
            registration.get("timing") != "PROSPECTIVE"
            or registration.get("registered_before_execution") is not True
            or registration.get("manifest_frozen") is not False
        ):
            issues.append(
                f"experiment {experiment_id}: planned evidence needs an unfrozen "
                "prospective registration"
            )
        if gate.get("eligibility") != "NON_GATE" or gate.get("outcome") != "NOT_EVALUATED":
            issues.append(
                f"experiment {experiment_id}: PLANNED_EXPERIMENT must be NON_GATE / NOT_EVALUATED"
            )
        if raw.get("available") is not False:
            issues.append(f"experiment {experiment_id}: unexecuted plan cannot claim raw evidence")
        if manifest.get("reported_observation") is not None:
            issues.append(f"experiment {experiment_id}: unexecuted plan cannot report observations")

    if evidence_scope in SYNTHETIC_NON_GATE_SCOPES and (
        gate.get("eligibility") != "NON_GATE" or gate.get("outcome") != "NOT_EVALUATED"
    ):
        issues.append(
            f"experiment {experiment_id}: {evidence_scope} evidence must be "
            "NON_GATE / NOT_EVALUATED"
        )

    available = raw.get("available")
    seal_status = raw.get("seal_status")
    unavailable_reason = raw.get("unavailability_reason")
    if available is False:
        if seal_status != "NOT_AVAILABLE" or artifacts or not isinstance(unavailable_reason, str):
            issues.append(
                f"experiment {experiment_id}: unavailable raw evidence needs "
                "NOT_AVAILABLE, no artifacts and a reason"
            )
        if gate.get("eligibility") != "NON_GATE" or gate.get("outcome") != "NOT_EVALUATED":
            issues.append(
                f"experiment {experiment_id}: missing raw evidence must be NON_GATE / NOT_EVALUATED"
            )
    elif available is True:
        if seal_status == "NOT_AVAILABLE" or not artifacts or unavailable_reason is not None:
            issues.append(
                f"experiment {experiment_id}: available raw evidence needs artifacts "
                "and cannot have an unavailability reason"
            )
        for index, artifact in enumerate(artifacts):
            issues.extend(
                _check_raw_artifact(
                    artifact=artifact,
                    repository_root=repository_root,
                    experiment_id=experiment_id,
                    label=f"experiment {experiment_id} artifact[{index}]",
                )
            )

    if gate.get("eligibility") == "NON_GATE":
        if gate.get("outcome") != "NOT_EVALUATED":
            issues.append(f"experiment {experiment_id}: NON_GATE outcome must be NOT_EVALUATED")
        if gate.get("decision_id") is not None:
            issues.append(
                f"experiment {experiment_id}: NON_GATE record cannot cite a Gate decision"
            )
    elif gate.get("eligibility") == "ELIGIBLE":
        reproducibility = manifest.get("reproducibility", {})
        implementation_hashes = reproducibility.get("implementation_hashes", [])
        independent_hashes = (
            all(artifact.get("verification") == "INDEPENDENTLY_VERIFIED" for artifact in artifacts)
            and bool(implementation_hashes)
            and all(
                item.get("verification") == "INDEPENDENTLY_VERIFIED"
                for item in implementation_hashes
            )
        )
        if evidence_class != "PREREGISTERED_EXPERIMENT":
            issues.append(f"experiment {experiment_id}: ELIGIBLE evidence must be preregistered")
        if (
            registration.get("timing") != "PROSPECTIVE"
            or registration.get("registered_before_execution") is not True
            or registration.get("manifest_frozen") is not True
        ):
            issues.append(
                f"experiment {experiment_id}: ELIGIBLE evidence needs a frozen "
                "prospective registration"
            )
        if available is not True or seal_status != "SEALED" or not artifacts:
            issues.append(
                f"experiment {experiment_id}: ELIGIBLE evidence needs sealed raw artifacts"
            )
        if artifacts and any(item.get("storage") != "REPOSITORY" for item in artifacts):
            issues.append(
                f"experiment {experiment_id}: v0.1 ELIGIBLE evidence permits only "
                "REPOSITORY artifacts"
            )
        if not independent_hashes:
            issues.append(f"experiment {experiment_id}: operator-reported-only hashes are NON_GATE")
        required_reproducibility = (
            "git_commit",
            "command",
            "environment_path",
            "model_identity",
            "model_sha256",
            "executable_sha256",
            "fixture_sha256",
        )
        if reproducibility.get("environment_captured") is not True or any(
            reproducibility.get(key) is None for key in required_reproducibility
        ):
            issues.append(
                f"experiment {experiment_id}: ELIGIBLE evidence needs a complete "
                "captured reproducibility record"
            )
        environment_path = reproducibility.get("environment_path")
        if isinstance(environment_path, str):
            resolved_environment = _safe_relative_path(repository_root, environment_path)
            if (
                resolved_environment is None
                or not resolved_environment.is_file()
                or not _is_git_tracked(repository_root, environment_path)
            ):
                issues.append(
                    f"experiment {experiment_id}: environment capture must be a "
                    "Git-tracked repository file"
                )
        design = manifest.get("design", {})
        sample_plan = design.get("sample_plan", {})
        if (
            not isinstance(design.get("baseline"), str)
            or not design.get("metrics")
            or any(
                sample_plan.get(key) is None
                for key in (
                    "input_count",
                    "request_count",
                    "repeats_per_setting",
                    "warmup_count",
                    "inclusion_rule",
                    "exclusion_rule",
                )
            )
        ):
            issues.append(
                f"experiment {experiment_id}: ELIGIBLE evidence needs a complete "
                "frozen design and sample plan"
            )

    gate_outcome = gate.get("outcome")
    decision_id = gate.get("decision_id")
    if gate_outcome in {"PASS", "FAIL", "BLOCKED"}:
        if gate.get("eligibility") != "ELIGIBLE":
            issues.append(f"experiment {experiment_id}: a Gate outcome requires ELIGIBLE evidence")
        if decision_id not in decisions:
            issues.append(f"experiment {experiment_id}: Gate outcome requires a known decision")
        else:
            decision = decisions[decision_id]
            if experiment_id not in decision.get("experiment_ids", []):
                issues.append(
                    f"experiment {experiment_id}: Gate decision reference is not reciprocal"
                )
            if decision.get("status") != "FINAL" or decision.get("gate_effect") != "GATE_DECISION":
                issues.append(
                    f"experiment {experiment_id}: Gate outcome requires a "
                    "FINAL / GATE_DECISION record"
                )
            if decision.get("gate_target") != gate.get("target"):
                issues.append(f"experiment {experiment_id}: Gate target disagrees with decision")
            if decision.get("gate_outcome") != gate_outcome:
                issues.append(f"experiment {experiment_id}: Gate outcome disagrees with decision")
        if not isinstance(gate.get("target"), str):
            issues.append(f"experiment {experiment_id}: Gate outcome requires a target")
        if manifest.get("status") != "COMPLETED":
            issues.append(f"experiment {experiment_id}: Gate outcome requires COMPLETED status")
        expected_conclusion = {
            "PASS": "SUPPORTS",
            "FAIL": "REFUTES",
            "BLOCKED": "INCONCLUSIVE",
        }[gate_outcome]
        if manifest.get("conclusion", {}).get("experiment_outcome") != expected_conclusion:
            issues.append(
                f"experiment {experiment_id}: {gate_outcome} requires "
                f"{expected_conclusion} experiment conclusion"
            )
        if manifest.get("reported_observation") is None:
            issues.append(f"experiment {experiment_id}: Gate outcome needs reported results")

    observation = manifest.get("reported_observation")
    if evidence_class == "OBSERVATION_ONLY" and isinstance(observation, dict):
        sample_plan = manifest.get("design", {}).get("sample_plan", {})
        for key in ("input_count", "request_count", "repeats_per_setting"):
            if sample_plan.get(key) != observation.get(key):
                issues.append(
                    f"experiment {experiment_id}: observation {key} disagrees with sample plan"
                )

    privacy = manifest.get("privacy", {})
    if (
        privacy.get("contains_secrets") is True
        or privacy.get("classification") == "SECRET_NEVER_RECORD"
    ):
        issues.append(f"experiment {experiment_id}: secrets must never be recorded")

    licensing = manifest.get("licensing", {})
    if licensing.get("status") == "NOASSERTION":
        if licensing.get("spdx_expression") is not None:
            issues.append(f"experiment {experiment_id}: NOASSERTION cannot claim SPDX terms")
        if licensing.get("redistribution") == "OPEN":
            issues.append(
                f"experiment {experiment_id}: NOASSERTION cannot claim open redistribution"
            )

    supersedes = registration.get("supersedes")
    if supersedes == experiment_id:
        issues.append(f"experiment {experiment_id}: cannot supersede itself")
    return issues


def _check_internal_references(
    *, experiments: dict[str, dict[str, Any]], repository_root: Path
) -> list[str]:
    issues: list[str] = []
    for experiment_id, manifest in experiments.items():
        for reference in manifest.get("internal_references", []):
            path = _safe_relative_path(repository_root, reference)
            if path is None or not path.is_file():
                issues.append(
                    f"experiment {experiment_id}: unsafe or missing internal reference "
                    f"{reference!r}"
                )
        reproducibility = manifest.get("reproducibility", {})
        git_commit = reproducibility.get("git_commit")
        for item in reproducibility.get("implementation_hashes", []):
            if item.get("verification") != "INDEPENDENTLY_VERIFIED":
                continue
            path_value = item.get("path")
            path = (
                _safe_relative_path(repository_root, path_value)
                if isinstance(path_value, str)
                else None
            )
            if path is None:
                issues.append(f"experiment {experiment_id}: unsafe or missing implementation path")
                continue
            if isinstance(git_commit, str):
                actual_sha256 = _git_blob_sha256(
                    repository_root,
                    git_commit,
                    path_value,
                )
                if actual_sha256 is None:
                    issues.append(
                        f"experiment {experiment_id}: implementation path is missing "
                        "from recorded Git commit"
                    )
                elif actual_sha256 != item.get("sha256"):
                    issues.append(f"experiment {experiment_id}: implementation SHA-256 mismatch")
                continue
            if not path.is_file():
                issues.append(f"experiment {experiment_id}: unsafe or missing implementation path")
            elif _sha256(path) != item.get("sha256"):
                issues.append(f"experiment {experiment_id}: implementation SHA-256 mismatch")
            elif not _is_git_tracked(repository_root, path_value):
                issues.append(f"experiment {experiment_id}: implementation path is not Git-tracked")
    return issues


def load_and_validate_openresearch(
    root: Path,
    *,
    requirements_path: Path,
    repository_root: Path | None = None,
) -> OpenResearchBundle:
    try:
        root = root.resolve()
        repository_root = (
            repository_root.resolve() if repository_root is not None else root.parents[1]
        )
    except (OSError, RuntimeError, IndexError) as error:
        raise OpenResearchValidationError(
            [f"{root}: cannot resolve OPENRESEARCH paths: {error}"]
        ) from error

    schemas_root = root / "schemas"
    index_path = root / "index.json"
    try:
        index = _read_json(index_path)
    except OpenResearchValidationError:
        raise

    issues = _validate_against_schema(
        document_path=index_path,
        payload=index,
        schema_path=schemas_root / SCHEMA_BY_DOCUMENT_KIND["index"],
    )
    issues.extend(_check_schema_registry(root=root, index=index))

    source_record = index.get("source_ledger", {})
    source_path_value = source_record.get("path")
    source_ledger: dict[str, Any] = {}
    if isinstance(source_path_value, str):
        source_path = _safe_relative_path(root, source_path_value)
        if source_path is None:
            issues.append("source_ledger.path: unsafe repository-relative path")
        else:
            try:
                source_ledger = _read_json(source_path)
            except OpenResearchValidationError as error:
                issues.extend(error.issues)
            else:
                actual_hash = _sha256(source_path)
                if actual_hash != source_record.get("sha256"):
                    issues.append(
                        "sources/ledger.json: index SHA-256 mismatch "
                        f"(expected {source_record.get('sha256')}, actual {actual_hash})"
                    )
                issues.extend(
                    _validate_against_schema(
                        document_path=source_path,
                        payload=source_ledger,
                        schema_path=schemas_root / SCHEMA_BY_DOCUMENT_KIND["source_ledger"],
                    )
                )

    questions, question_issues = _load_indexed_documents(
        root=root,
        entries=index.get("questions", []),
        id_key="question_id",
        schema_path=schemas_root / SCHEMA_BY_DOCUMENT_KIND["question"],
        label="index.questions",
    )
    experiments, experiment_issues = _load_indexed_documents(
        root=root,
        entries=index.get("experiments", []),
        id_key="experiment_id",
        schema_path=schemas_root / SCHEMA_BY_DOCUMENT_KIND["experiment"],
        label="index.experiments",
    )
    decisions, decision_issues = _load_indexed_documents(
        root=root,
        entries=index.get("decisions", []),
        id_key="decision_id",
        schema_path=schemas_root / SCHEMA_BY_DOCUMENT_KIND["decision"],
        label="index.decisions",
    )
    issues.extend(question_issues)
    issues.extend(experiment_issues)
    issues.extend(decision_issues)

    issues.extend(
        _check_inventory(
            root=root,
            entries=index.get("questions", []),
            pattern="questions/*.json",
            label="questions inventory",
        )
    )
    issues.extend(
        _check_inventory(
            root=root,
            entries=index.get("experiments", []),
            pattern="experiments/*/manifest.json",
            label="experiments inventory",
        )
    )
    issues.extend(
        _check_inventory(
            root=root,
            entries=index.get("decisions", []),
            pattern="decisions/*.json",
            label="decisions inventory",
        )
    )

    source_ids, source_issues = _check_source_ledger(root=root, ledger=source_ledger)
    issues.extend(source_issues)
    question_ids = set(questions)
    experiment_ids = set(experiments)
    decision_ids = set(decisions)

    known_requirement_ids = _known_requirement_ids(requirements_path)
    issues.extend(
        _check_requirement_references(questions, known_ids=known_requirement_ids, label="question")
    )
    issues.extend(
        _check_requirement_references(
            experiments, known_ids=known_requirement_ids, label="experiment"
        )
    )

    for question_id, question in questions.items():
        issues.extend(
            _check_reference_set(
                owner_label=f"question {question_id}",
                references=question.get("source_ids", []),
                known=source_ids,
                reference_label="source",
            )
        )
        issues.extend(
            _check_reference_set(
                owner_label=f"question {question_id}",
                references=question.get("experiment_ids", []),
                known=experiment_ids,
                reference_label="experiment",
            )
        )
        issues.extend(
            _check_reference_set(
                owner_label=f"question {question_id}",
                references=question.get("decision_ids", []),
                known=decision_ids,
                reference_label="decision",
            )
        )

    for experiment_id, manifest in experiments.items():
        issues.extend(
            _check_reference_set(
                owner_label=f"experiment {experiment_id}",
                references=manifest.get("question_ids", []),
                known=question_ids,
                reference_label="question",
            )
        )
        issues.extend(
            _check_reference_set(
                owner_label=f"experiment {experiment_id}",
                references=manifest.get("source_ids", []),
                known=source_ids,
                reference_label="source",
            )
        )
        supersedes = manifest.get("registration", {}).get("supersedes")
        if supersedes is not None and supersedes not in experiment_ids:
            issues.append(
                f"experiment {experiment_id}: unknown superseded experiment {supersedes!r}"
            )
        issues.extend(
            _check_experiment_semantics(
                experiment_id=experiment_id,
                manifest=manifest,
                decisions=decisions,
                repository_root=repository_root,
            )
        )

    for decision_id, decision in decisions.items():
        issues.extend(
            _check_reference_set(
                owner_label=f"decision {decision_id}",
                references=decision.get("question_ids", []),
                known=question_ids,
                reference_label="question",
            )
        )
        issues.extend(
            _check_reference_set(
                owner_label=f"decision {decision_id}",
                references=decision.get("source_ids", []),
                known=source_ids,
                reference_label="source",
            )
        )
        issues.extend(
            _check_reference_set(
                owner_label=f"decision {decision_id}",
                references=decision.get("experiment_ids", []),
                known=experiment_ids,
                reference_label="experiment",
            )
        )
        supersedes = decision.get("supersedes")
        if supersedes == decision_id:
            issues.append(f"decision {decision_id}: cannot supersede itself")
        elif supersedes is not None and supersedes not in decision_ids:
            issues.append(f"decision {decision_id}: unknown superseded decision {supersedes!r}")
        gate_effect = decision.get("gate_effect")
        gate_target = decision.get("gate_target")
        gate_outcome = decision.get("gate_outcome")
        if gate_effect == "GATE_DECISION":
            if (
                decision.get("status") != "FINAL"
                or not isinstance(gate_target, str)
                or gate_outcome not in {"PASS", "FAIL", "BLOCKED"}
                or not decision.get("experiment_ids")
            ):
                issues.append(
                    f"decision {decision_id}: GATE_DECISION needs FINAL status, "
                    "target, outcome and experiments"
                )
        elif gate_target is not None or gate_outcome is not None:
            issues.append(
                f"decision {decision_id}: non-Gate decision cannot declare target/outcome"
            )

    issues.extend(
        _check_reciprocal_question_experiments(questions=questions, experiments=experiments)
    )
    issues.extend(
        _check_internal_references(experiments=experiments, repository_root=repository_root)
    )

    if issues:
        raise OpenResearchValidationError(issues)
    return OpenResearchBundle(
        root=root,
        index=index,
        source_ledger=source_ledger,
        questions=questions,
        experiments=experiments,
        decisions=decisions,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate the project-local OPENRESEARCH registry."
    )
    parser.add_argument("openresearch_root", type=Path)
    parser.add_argument("--requirements", type=Path, required=True)
    parser.add_argument("--repository-root", type=Path, default=Path.cwd())
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        bundle = load_and_validate_openresearch(
            args.openresearch_root,
            requirements_path=args.requirements,
            repository_root=args.repository_root,
        )
    except OpenResearchValidationError as error:
        for issue in error.issues:
            print(f"ERROR: {issue}")
        return 1

    observations = sum(
        manifest["evidence_class"] == "OBSERVATION_ONLY" for manifest in bundle.experiments.values()
    )
    print(
        "OPENRESEARCH validation passed: "
        f"sources={len(bundle.source_ledger['entries'])}, "
        f"questions={len(bundle.questions)}, experiments={len(bundle.experiments)}, "
        f"observations={observations}, decisions={len(bundle.decisions)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
