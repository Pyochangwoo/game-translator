from __future__ import annotations

import ast
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import urlsplit

from game_translator.infrastructure.config import (
    BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
)
from game_translator.infrastructure.packaging.full_local_policy import (
    FULL_LOCAL_COMPONENT_SPECS,
    full_local_component_issues,
)
from game_translator.infrastructure.packaging.manifest import (
    ReleaseManifestError,
    ReleaseTreeVerification,
    verify_release_tree,
)
from game_translator.infrastructure.packaging.resources import (
    PADDLE_MODEL_DIRECTORY_NAMES,
    PADDLE_MODEL_RUNTIME_FILE_NAMES,
    InstallResourceLocator,
)

EXPECTED_MIGRATION_HEAD = "0013_phase12c_overlay_edit_hotkey"
PACKAGING_CHECK_CLASSIFICATION = "CONTRACT_ONLY / NON_GATE / NOT_EVALUATED"
_FULL_LOCAL_COMPONENT_IDS = frozenset({"llama-runtime", "rosetta-model"})


@dataclass(frozen=True, slots=True)
class PackagingCheckItem:
    check_id: str
    status: str
    detail: str


@dataclass(frozen=True, slots=True)
class PackagingCheckReport:
    status: str
    sku: str | None
    release_eligible: bool | None
    verified_file_count: int
    present_component_ids: tuple[str, ...]
    checks: tuple[PackagingCheckItem, ...]
    schema_version: int = 1
    classification: str = PACKAGING_CHECK_CLASSIFICATION
    no_model_load: bool = True

    @property
    def passed(self) -> bool:
        return self.status == "PASS"

    def to_json(self) -> str:
        return json.dumps(
            asdict(self),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )


def run_packaging_check(
    resources: InstallResourceLocator,
    *,
    require_release_eligible: bool = True,
    expected_migration_head: str = EXPECTED_MIGRATION_HEAD,
) -> PackagingCheckReport:
    """Inspect a packaged release without importing Paddle or loading model weights."""

    if not isinstance(resources, InstallResourceLocator):
        raise TypeError("resources must be InstallResourceLocator.")
    if not isinstance(require_release_eligible, bool):
        raise TypeError("require_release_eligible must be a boolean.")
    if (
        not isinstance(expected_migration_head, str)
        or not expected_migration_head
        or expected_migration_head != expected_migration_head.strip()
    ):
        raise ValueError("expected_migration_head must be clean non-empty text.")

    try:
        verification = verify_release_tree(resources.install_root)
    except (OSError, ReleaseManifestError, RuntimeError, ValueError) as error:
        return _report_for_manifest_failure(error)

    checks: list[PackagingCheckItem] = [
        _passed(
            "manifest_tree",
            f"verified {verification.verified_file_count} declared payload files",
        )
    ]
    manifest = verification.manifest
    declared_paths = {
        release_file.path
        for component in manifest.components
        for release_file in component.files
    }

    _append_condition(
        checks,
        "release_identity",
        manifest.target_architecture == "windows-x86_64"
        and manifest.sku in {"BASE", "FULL_LOCAL"},
        (
            f"sku={manifest.sku}, architecture={manifest.target_architecture}"
            if manifest.target_architecture == "windows-x86_64"
            else f"unsupported architecture: {manifest.target_architecture}"
        ),
    )
    _append_condition(
        checks,
        "release_eligibility",
        manifest.release_eligible or not require_release_eligible,
        (
            f"release_eligible={str(manifest.release_eligible).lower()}"
            if manifest.release_eligible or not require_release_eligible
            else "manifest is not release eligible"
        ),
    )
    _check_component_policy(checks, verification)
    _check_template(checks, resources, declared_paths)
    _check_migrations(
        checks,
        resources.migrations_root,
        declared_paths,
        resources.install_root,
        expected_migration_head,
    )
    _check_qt_runtime(checks, declared_paths)
    _check_ocr_assets(checks, resources, declared_paths)
    _check_notices(checks, resources.install_root, declared_paths)
    _check_full_local(checks, resources, verification, declared_paths)

    status = "PASS" if all(item.status == "PASS" for item in checks) else "FAIL"
    return PackagingCheckReport(
        status=status,
        sku=manifest.sku,
        release_eligible=manifest.release_eligible,
        verified_file_count=verification.verified_file_count,
        present_component_ids=verification.present_component_ids,
        checks=tuple(checks),
    )


def _report_for_manifest_failure(error: BaseException) -> PackagingCheckReport:
    detail = str(error).strip() or type(error).__name__
    return PackagingCheckReport(
        status="FAIL",
        sku=None,
        release_eligible=None,
        verified_file_count=0,
        present_component_ids=(),
        checks=(PackagingCheckItem("manifest_tree", "FAIL", detail),),
    )


def _passed(check_id: str, detail: str) -> PackagingCheckItem:
    return PackagingCheckItem(check_id, "PASS", detail)


def _append_condition(
    checks: list[PackagingCheckItem],
    check_id: str,
    condition: bool,
    detail: str,
) -> None:
    checks.append(PackagingCheckItem(check_id, "PASS" if condition else "FAIL", detail))


def _check_component_policy(
    checks: list[PackagingCheckItem],
    verification: ReleaseTreeVerification,
) -> None:
    manifest = verification.manifest
    present = set(verification.present_component_ids)
    if manifest.sku == "BASE":
        unexpected = sorted(_FULL_LOCAL_COMPONENT_IDS & present)
        unexpected_paths = sorted(
            release_file.path
            for component in manifest.components
            for release_file in component.files
            if any(
                release_file.path.startswith(spec.owned_prefix)
                for spec in FULL_LOCAL_COMPONENT_SPECS
            )
        )
        _append_condition(
            checks,
            "component_policy",
            not unexpected and not unexpected_paths,
            (
                "BASE contains no FULL_LOCAL payload"
                if not unexpected and not unexpected_paths
                else "; ".join(
                    part
                    for part in (
                        (
                            "BASE contains FULL_LOCAL components: "
                            + ", ".join(unexpected)
                            if unexpected
                            else ""
                        ),
                        (
                            "BASE contains FULL_LOCAL paths: "
                            + ", ".join(unexpected_paths)
                            if unexpected_paths
                            else ""
                        ),
                    )
                    if part
                )
            ),
        )
        return

    missing = sorted(_FULL_LOCAL_COMPONENT_IDS - present)
    ownership_issues = full_local_component_issues(manifest)
    valid = not missing and not ownership_issues
    detail_parts: list[str] = []
    if missing:
        detail_parts.append("missing: " + ", ".join(missing))
    detail_parts.extend(ownership_issues)
    _append_condition(
        checks,
        "component_policy",
        valid,
        (
            "FULL_LOCAL components have exact required ownership"
            if valid
            else "; ".join(detail_parts)
        ),
    )


def _relative_path(path: Path, install_root: Path) -> str:
    return path.relative_to(install_root).as_posix()


def _check_template(
    checks: list[PackagingCheckItem],
    resources: InstallResourceLocator,
    declared_paths: set[str],
) -> None:
    relative = _relative_path(resources.rosetta_template, resources.install_root)
    valid = resources.rosetta_template.is_file() and relative in declared_paths
    _append_condition(
        checks,
        "rosetta_template",
        valid,
        relative if valid else f"missing or undeclared: {relative}",
    )


def _check_migrations(
    checks: list[PackagingCheckItem],
    migration_root: Path,
    declared_paths: set[str],
    install_root: Path,
    expected_head: str,
) -> None:
    required_files = (migration_root / "env.py", migration_root / "script.py.mako")
    missing = [
        _relative_path(path, install_root)
        for path in required_files
        if not path.is_file() or _relative_path(path, install_root) not in declared_paths
    ]
    versions_root = migration_root / "versions"
    revision_files = tuple(sorted(versions_root.glob("*.py"))) if versions_root.is_dir() else ()
    undeclared_revisions = [
        _relative_path(path, install_root)
        for path in revision_files
        if _relative_path(path, install_root) not in declared_paths
    ]
    if missing or not revision_files or undeclared_revisions:
        detail_parts: list[str] = []
        if missing:
            detail_parts.append("missing or undeclared: " + ", ".join(missing))
        if not revision_files:
            detail_parts.append("no migration revisions")
        if undeclared_revisions:
            detail_parts.append("undeclared revisions: " + ", ".join(undeclared_revisions))
        checks.append(PackagingCheckItem("migrations", "FAIL", "; ".join(detail_parts)))
        return

    try:
        actual_head, revision_count = _read_migration_graph(revision_files)
    except (OSError, SyntaxError, ValueError) as error:
        checks.append(PackagingCheckItem("migrations", "FAIL", str(error)))
        return
    _append_condition(
        checks,
        "migrations",
        actual_head == expected_head,
        (
            f"head={actual_head}, revisions={revision_count}"
            if actual_head == expected_head
            else f"unexpected head: {actual_head}; expected: {expected_head}"
        ),
    )


def _read_migration_graph(revision_files: tuple[Path, ...]) -> tuple[str, int]:
    parents: dict[str, str | None] = {}
    for path in revision_files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=path.name)
        revision = _literal_assignment(tree, "revision")
        down_revision = _literal_assignment(tree, "down_revision")
        if not isinstance(revision, str) or not revision:
            raise ValueError(f"invalid migration revision in {path.name}")
        if down_revision is not None and not isinstance(down_revision, str):
            raise ValueError(f"branching migration is not supported in {path.name}")
        if revision in parents:
            raise ValueError(f"duplicate migration revision: {revision}")
        parents[revision] = down_revision

    unknown_parents = sorted(
        parent for parent in parents.values() if parent is not None and parent not in parents
    )
    if unknown_parents:
        raise ValueError("migration graph has unknown parents: " + ", ".join(unknown_parents))
    referenced = {parent for parent in parents.values() if parent is not None}
    heads = sorted(set(parents) - referenced)
    if len(heads) != 1:
        raise ValueError("migration graph must have exactly one head")

    visited: set[str] = set()
    current: str | None = heads[0]
    while current is not None:
        if current in visited:
            raise ValueError("migration graph contains a cycle")
        visited.add(current)
        current = parents[current]
    if len(visited) != len(parents):
        raise ValueError("migration graph is disconnected")
    return heads[0], len(parents)


def _literal_assignment(tree: ast.Module, name: str) -> object:
    for statement in tree.body:
        if not isinstance(statement, (ast.Assign, ast.AnnAssign)):
            continue
        targets = (
            tuple(statement.targets)
            if isinstance(statement, ast.Assign)
            else (statement.target,)
        )
        if any(isinstance(target, ast.Name) and target.id == name for target in targets):
            value = statement.value
            if value is None:
                raise ValueError(f"migration is missing a value for {name}")
            try:
                return ast.literal_eval(value)
            except (ValueError, SyntaxError):
                raise ValueError(f"migration {name} must be a literal") from None
    raise ValueError(f"migration is missing {name}")


def _check_qt_runtime(
    checks: list[PackagingCheckItem],
    declared_paths: set[str],
) -> None:
    lowered = {path.casefold() for path in declared_paths}
    required_suffixes = (
        "gametranslator.exe",
        "qt6core.dll",
        "qt6gui.dll",
        "qt6widgets.dll",
        "platforms/qwindows.dll",
        "imageformats/qjpeg.dll",
    )
    missing = [
        suffix
        for suffix in required_suffixes
        if not any(path == suffix or path.endswith("/" + suffix) for path in lowered)
    ]
    _append_condition(
        checks,
        "qt_native_runtime",
        not missing,
        "required Qt/native files declared" if not missing else "missing: " + ", ".join(missing),
    )


def _check_ocr_assets(
    checks: list[PackagingCheckItem],
    resources: InstallResourceLocator,
    declared_paths: set[str],
) -> None:
    required_paths: set[str] = set()
    invalid: list[str] = []
    for directory_names in PADDLE_MODEL_DIRECTORY_NAMES.values():
        for directory_name in directory_names:
            directory = resources.ocr_models_root / directory_name
            for file_name in PADDLE_MODEL_RUNTIME_FILE_NAMES:
                runtime_file = directory / file_name
                relative = _relative_path(runtime_file, resources.install_root)
                required_paths.add(relative)
                try:
                    size = runtime_file.stat(follow_symlinks=False).st_size
                except OSError:
                    size = 0
                if (
                    not runtime_file.is_file()
                    or runtime_file.is_symlink()
                    or size <= 0
                    or relative not in declared_paths
                ):
                    invalid.append(relative)

    ocr_prefix = _relative_path(
        resources.ocr_models_root,
        resources.install_root,
    ).rstrip("/") + "/"
    unexpected = sorted(
        path
        for path in declared_paths
        if path.startswith(ocr_prefix) and path not in required_paths
    )
    valid = not invalid and not unexpected
    detail_parts: list[str] = []
    if invalid:
        detail_parts.append("missing, empty, unsafe, or undeclared: " + ", ".join(invalid))
    if unexpected:
        detail_parts.append("unexpected OCR payload: " + ", ".join(unexpected))
    detail = (
        "12 required Small/Tiny runtime files are non-empty and exactly declared"
        if valid
        else "; ".join(detail_parts)
    )
    _append_condition(
        checks,
        "ocr_models",
        valid,
        detail,
    )


def _check_notices(
    checks: list[PackagingCheckItem],
    install_root: Path,
    declared_paths: set[str],
) -> None:
    notice = install_root / "THIRD_PARTY_NOTICES.txt"
    license_paths = sorted(path for path in declared_paths if path.startswith("licenses/"))
    valid = (
        notice.is_file()
        and "THIRD_PARTY_NOTICES.txt" in declared_paths
        and bool(license_paths)
    )
    _append_condition(
        checks,
        "third_party_notices",
        valid,
        "notice and license payload declared" if valid else "notice or license payload is missing",
    )


def _check_full_local(
    checks: list[PackagingCheckItem],
    resources: InstallResourceLocator,
    verification: ReleaseTreeVerification,
    declared_paths: set[str],
) -> None:
    if verification.manifest.sku != "FULL_LOCAL":
        checks.append(_passed("full_local", "not applicable to BASE"))
        return

    required_paths = (
        resources.llama_server_executable,
        resources.rosetta_model,
    )
    missing = [
        _relative_path(path, resources.install_root)
        for path in required_paths
        if not path.is_file()
        or _relative_path(path, resources.install_root) not in declared_paths
    ]
    endpoint = urlsplit(BUNDLED_LOCAL_CHAT_COMPLETIONS_URL)
    loopback_only = (
        endpoint.scheme == "http"
        and endpoint.hostname in {"127.0.0.1", "localhost"}
        and endpoint.port == 18080
        and endpoint.path == "/v1/chat/completions"
    )
    valid = not missing and loopback_only
    detail_parts: list[str] = []
    if missing:
        detail_parts.append("missing or undeclared: " + ", ".join(missing))
    if not loopback_only:
        detail_parts.append("bundled endpoint is not fixed to loopback")
    detail = (
        "runtime/model declared and endpoint is loopback-only"
        if valid
        else "; ".join(detail_parts)
    )
    _append_condition(
        checks,
        "full_local",
        valid,
        detail,
    )


__all__ = [
    "EXPECTED_MIGRATION_HEAD",
    "PACKAGING_CHECK_CLASSIFICATION",
    "PackagingCheckItem",
    "PackagingCheckReport",
    "run_packaging_check",
]
