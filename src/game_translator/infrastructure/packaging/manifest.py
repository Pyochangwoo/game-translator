from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import unicodedata
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, NoReturn

_MANIFEST_SCHEMA_VERSION = 1
_DEFAULT_MANIFEST_PATH = "release-manifest.json"
_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}\Z")
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "CONIN$",
        "CONOUT$",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{index}" for index in range(1, 10)),
        *(f"LPT{index}" for index in range(1, 10)),
        "COM¹",
        "COM²",
        "COM³",
        "LPT¹",
        "LPT²",
        "LPT³",
    }
)
_WINDOWS_INVALID_CHARACTERS = frozenset('<>"|?*')
_FILE_ATTRIBUTE_REPARSE_POINT = 0x0400


class ReleaseManifestError(ValueError):
    """A strict manifest or release-tree integrity check failed."""

    def __init__(self, issues: str | tuple[str, ...] | list[str]) -> None:
        normalized = (issues,) if isinstance(issues, str) else tuple(issues)
        if not normalized:
            normalized = ("release manifest validation failed",)
        self.issues = normalized
        super().__init__("; ".join(normalized))


@dataclass(frozen=True, slots=True)
class BuildToolVersion:
    name: str
    version: str


@dataclass(frozen=True, slots=True)
class ReleaseFile:
    path: str
    size_bytes: int
    sha256: str
    role: str


@dataclass(frozen=True, slots=True)
class ReleaseComponent:
    component_id: str
    role: str
    required: bool
    version: str
    license_reference: str
    redistribution_approved: bool
    files: tuple[ReleaseFile, ...]


@dataclass(frozen=True, slots=True)
class ReleaseManifest:
    schema_version: int
    product_version: str
    source_commit: str
    target_architecture: str
    sku: str
    build_tools: tuple[BuildToolVersion, ...]
    network_policy: str
    data_preservation_policy: str
    release_eligible: bool
    components: tuple[ReleaseComponent, ...]


@dataclass(frozen=True, slots=True)
class ReleaseTreeVerification:
    manifest: ReleaseManifest
    present_component_ids: tuple[str, ...]
    verified_file_count: int


class _DuplicateJsonKey(ValueError):
    pass


class _NonStandardJsonNumber(ValueError):
    pass


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateJsonKey(f"duplicate object key: {key!r}")
        result[key] = value
    return result


def _reject_non_standard_number(value: str) -> NoReturn:
    raise _NonStandardJsonNumber(f"non-standard JSON number: {value}")


def _read_strict_json(path: Path) -> Any:
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise ReleaseManifestError(f"cannot read manifest {path}: {error}") from error

    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError as error:
        raise ReleaseManifestError(f"manifest is not strict UTF-8: {error}") from error

    try:
        return json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_non_standard_number,
        )
    except (_DuplicateJsonKey, _NonStandardJsonNumber) as error:
        raise ReleaseManifestError(str(error)) from error
    except json.JSONDecodeError as error:
        raise ReleaseManifestError(
            f"invalid manifest JSON at line {error.lineno}, column {error.colno}: {error.msg}"
        ) from error


def _object(value: Any, *, location: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ReleaseManifestError(f"{location} must be an object")
    return value


def _exact_fields(
    value: dict[str, Any],
    *,
    expected: frozenset[str],
    location: str,
) -> None:
    missing = sorted(expected - value.keys())
    extra = sorted(value.keys() - expected)
    issues: list[str] = []
    if missing:
        issues.append(f"{location} is missing fields: {', '.join(missing)}")
    if extra:
        issues.append(f"{location} has unknown fields: {', '.join(extra)}")
    if issues:
        raise ReleaseManifestError(issues)


def _nonempty_string(value: Any, *, location: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ReleaseManifestError(f"{location} must be a non-empty trimmed string")
    if any(ord(character) < 32 for character in value):
        raise ReleaseManifestError(f"{location} contains a control character")
    if any(0xD800 <= ord(character) <= 0xDFFF for character in value):
        raise ReleaseManifestError(f"{location} contains an invalid Unicode surrogate")
    return value


def _boolean(value: Any, *, location: str) -> bool:
    if not isinstance(value, bool):
        raise ReleaseManifestError(f"{location} must be a boolean")
    return value


def _integer(value: Any, *, location: str, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ReleaseManifestError(f"{location} must be an integer >= {minimum}")
    return value


def _array(value: Any, *, location: str, allow_empty: bool = False) -> list[Any]:
    if not isinstance(value, list) or (not allow_empty and not value):
        qualifier = "an array" if allow_empty else "a non-empty array"
        raise ReleaseManifestError(f"{location} must be {qualifier}")
    return value


def _collision_key(value: str) -> str:
    return unicodedata.normalize("NFC", value).casefold()


def _validate_release_path(value: Any, *, location: str) -> str:
    path = _nonempty_string(value, location=location)
    if "\\" in path:
        raise ReleaseManifestError(f"{location} must use POSIX separators")
    if ":" in path:
        raise ReleaseManifestError(f"{location} cannot contain a drive or ADS colon")
    if path.startswith("/") or path.startswith("//") or PurePosixPath(path).is_absolute():
        raise ReleaseManifestError(f"{location} must be relative, not absolute or UNC")
    if any(character in _WINDOWS_INVALID_CHARACTERS for character in path):
        raise ReleaseManifestError(f"{location} contains a Windows-invalid character")

    parts = path.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ReleaseManifestError(f"{location} contains an empty, dot, or traversal segment")

    for part in parts:
        if part.endswith((".", " ")):
            raise ReleaseManifestError(f"{location} contains a trailing dot or space")
        if any(ord(character) < 32 for character in part):
            raise ReleaseManifestError(f"{location} contains a control character")
        reserved_candidate = part.split(".", maxsplit=1)[0].rstrip(" .").upper()
        if reserved_candidate in _WINDOWS_RESERVED_NAMES:
            raise ReleaseManifestError(
                f"{location} contains Windows reserved name {part!r}"
            )
    return path


def _build_tool(value: Any, *, index: int) -> BuildToolVersion:
    location = f"manifest.build_tools[{index}]"
    item = _object(value, location=location)
    _exact_fields(
        item,
        expected=frozenset({"name", "version"}),
        location=location,
    )
    return BuildToolVersion(
        name=_nonempty_string(item["name"], location=f"{location}.name"),
        version=_nonempty_string(item["version"], location=f"{location}.version"),
    )


def _release_file(value: Any, *, component_index: int, file_index: int) -> ReleaseFile:
    location = f"manifest.components[{component_index}].files[{file_index}]"
    item = _object(value, location=location)
    _exact_fields(
        item,
        expected=frozenset({"path", "size_bytes", "sha256", "role"}),
        location=location,
    )
    sha256 = _nonempty_string(item["sha256"], location=f"{location}.sha256")
    if _SHA256_PATTERN.fullmatch(sha256) is None:
        raise ReleaseManifestError(f"{location}.sha256 must be 64 lowercase hex characters")
    return ReleaseFile(
        path=_validate_release_path(item["path"], location=f"{location}.path"),
        size_bytes=_integer(item["size_bytes"], location=f"{location}.size_bytes"),
        sha256=sha256,
        role=_nonempty_string(item["role"], location=f"{location}.role"),
    )


def _component(value: Any, *, index: int) -> ReleaseComponent:
    location = f"manifest.components[{index}]"
    item = _object(value, location=location)
    _exact_fields(
        item,
        expected=frozenset(
            {
                "component_id",
                "role",
                "required",
                "version",
                "license_reference",
                "redistribution_approved",
                "files",
            }
        ),
        location=location,
    )
    files = tuple(
        _release_file(file_value, component_index=index, file_index=file_index)
        for file_index, file_value in enumerate(
            _array(item["files"], location=f"{location}.files")
        )
    )
    return ReleaseComponent(
        component_id=_nonempty_string(
            item["component_id"], location=f"{location}.component_id"
        ),
        role=_nonempty_string(item["role"], location=f"{location}.role"),
        required=_boolean(item["required"], location=f"{location}.required"),
        version=_nonempty_string(item["version"], location=f"{location}.version"),
        license_reference=_nonempty_string(
            item["license_reference"], location=f"{location}.license_reference"
        ),
        redistribution_approved=_boolean(
            item["redistribution_approved"],
            location=f"{location}.redistribution_approved",
        ),
        files=files,
    )


def load_release_manifest(path: Path) -> ReleaseManifest:
    """Load a strict, immutable v1 release manifest."""

    payload = _object(_read_strict_json(Path(path)), location="manifest")
    _exact_fields(
        payload,
        expected=frozenset(
            {
                "schema_version",
                "product_version",
                "source_commit",
                "target_architecture",
                "sku",
                "build_tools",
                "network_policy",
                "data_preservation_policy",
                "release_eligible",
                "components",
            }
        ),
        location="manifest",
    )
    schema_version = _integer(
        payload["schema_version"], location="manifest.schema_version", minimum=1
    )
    if schema_version != _MANIFEST_SCHEMA_VERSION:
        raise ReleaseManifestError(
            f"manifest.schema_version must be {_MANIFEST_SCHEMA_VERSION}"
        )
    sku = _nonempty_string(payload["sku"], location="manifest.sku")
    if sku not in {"BASE", "FULL_LOCAL"}:
        raise ReleaseManifestError("manifest.sku must be BASE or FULL_LOCAL")

    build_tools = tuple(
        _build_tool(item, index=index)
        for index, item in enumerate(
            _array(payload["build_tools"], location="manifest.build_tools")
        )
    )
    components = tuple(
        _component(item, index=index)
        for index, item in enumerate(
            _array(payload["components"], location="manifest.components")
        )
    )

    duplicate_tools = _duplicates(tool.name for tool in build_tools)
    if duplicate_tools:
        raise ReleaseManifestError(
            f"manifest.build_tools contains case-insensitive duplicate names: "
            f"{', '.join(duplicate_tools)}"
        )
    duplicate_components = _duplicates(component.component_id for component in components)
    if duplicate_components:
        raise ReleaseManifestError(
            "manifest.components contains case-insensitive duplicate IDs: "
            f"{', '.join(duplicate_components)}"
        )

    seen_paths: dict[str, str] = {}
    for component in components:
        for release_file in component.files:
            key = _collision_key(release_file.path)
            previous = seen_paths.get(key)
            if previous is not None:
                raise ReleaseManifestError(
                    "manifest file paths collide case-insensitively: "
                    f"{previous!r} and {release_file.path!r}"
                )
            seen_paths[key] = release_file.path

    return ReleaseManifest(
        schema_version=schema_version,
        product_version=_nonempty_string(
            payload["product_version"], location="manifest.product_version"
        ),
        source_commit=_nonempty_string(
            payload["source_commit"], location="manifest.source_commit"
        ),
        target_architecture=_nonempty_string(
            payload["target_architecture"], location="manifest.target_architecture"
        ),
        sku=sku,
        build_tools=build_tools,
        network_policy=_nonempty_string(
            payload["network_policy"], location="manifest.network_policy"
        ),
        data_preservation_policy=_nonempty_string(
            payload["data_preservation_policy"],
            location="manifest.data_preservation_policy",
        ),
        release_eligible=_boolean(
            payload["release_eligible"], location="manifest.release_eligible"
        ),
        components=components,
    )


def _duplicates(values: Any) -> tuple[str, ...]:
    seen: set[str] = set()
    duplicates: list[str] = []
    for value in values:
        key = _collision_key(value)
        if key in seen:
            duplicates.append(value)
        else:
            seen.add(key)
    return tuple(duplicates)


def _is_symlink_or_reparse(path: Path) -> bool:
    try:
        status = path.lstat()
    except OSError:
        return False
    return stat.S_ISLNK(status.st_mode) or bool(
        getattr(status, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT
    )


def _lexical_absolute(path: Path) -> Path:
    """Make a path absolute without following a symlink or reparse point."""

    return Path(os.path.abspath(os.fspath(path.expanduser())))


def _first_reparse_component(path: Path) -> Path | None:
    """Return the first lexical path component backed by a reparse point."""

    for candidate in reversed((path, *path.parents)):
        if _is_symlink_or_reparse(candidate):
            return candidate
    return None


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_within_root(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _tree_inventory(root: Path) -> tuple[dict[str, Path], list[str]]:
    files: dict[str, Path] = {}
    issues: list[str] = []

    def record_walk_error(error: OSError) -> None:
        issues.append(f"cannot enumerate release tree: {error}")

    for current, directory_names, file_names in os.walk(
        root,
        topdown=True,
        onerror=record_walk_error,
        followlinks=False,
    ):
        current_path = Path(current)
        safe_directories: list[str] = []
        for name in directory_names:
            candidate = current_path / name
            relative = candidate.relative_to(root).as_posix()
            if _is_symlink_or_reparse(candidate):
                issues.append(f"release tree contains symlink or reparse directory: {relative}")
            else:
                safe_directories.append(name)
        directory_names[:] = safe_directories

        for name in file_names:
            candidate = current_path / name
            relative = candidate.relative_to(root).as_posix()
            if _is_symlink_or_reparse(candidate):
                issues.append(f"release tree contains symlink or reparse file: {relative}")
                continue
            try:
                status = candidate.lstat()
            except OSError as error:
                issues.append(f"cannot inspect release file {relative}: {error}")
                continue
            if not stat.S_ISREG(status.st_mode):
                issues.append(f"release tree contains a non-regular file: {relative}")
                continue
            files[relative] = candidate
    return files, issues


def verify_release_tree(
    root: Path,
    *,
    manifest_relative_path: str = _DEFAULT_MANIFEST_PATH,
) -> ReleaseTreeVerification:
    """Verify a release tree without loading OCR or LLM model weights.

    Optional components are accepted only when all their declared files are absent or
    when every declared file is present and valid. The manifest itself is the sole
    implicit inventory exception because it cannot contain its own digest.
    """

    root_path = _lexical_absolute(Path(root))
    issues: list[str] = []
    reparse_component = _first_reparse_component(root_path)
    if reparse_component is not None:
        raise ReleaseManifestError(
            "release root contains a symlink or reparse path component: "
            f"{reparse_component}"
        )
    if not root_path.exists() or not root_path.is_dir():
        raise ReleaseManifestError(f"release root is not a directory: {root_path}")
    try:
        resolved_root = root_path.resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise ReleaseManifestError(f"cannot resolve release root {root_path}: {error}") from error

    manifest_name = _validate_release_path(
        manifest_relative_path,
        location="manifest_relative_path",
    )
    manifest_path = root_path / PurePosixPath(manifest_name)
    if _is_symlink_or_reparse(manifest_path):
        raise ReleaseManifestError("release manifest cannot be a symlink or reparse point")
    try:
        resolved_manifest = manifest_path.resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise ReleaseManifestError(f"cannot resolve release manifest: {error}") from error
    if not _is_within_root(resolved_manifest, resolved_root):
        raise ReleaseManifestError("release manifest resolves outside the release root")
    manifest = load_release_manifest(manifest_path)

    inventory, inventory_issues = _tree_inventory(root_path)
    issues.extend(inventory_issues)
    declared_paths = {
        release_file.path
        for component in manifest.components
        for release_file in component.files
    }
    manifest_collision_key = _collision_key(manifest_name)
    for declared_path in sorted(declared_paths):
        if _collision_key(declared_path) == manifest_collision_key:
            issues.append(
                f"release manifest cannot declare itself as a payload file: {declared_path}"
            )
    unlisted_paths = sorted(set(inventory) - declared_paths - {manifest_name})
    issues.extend(f"unlisted release file: {path}" for path in unlisted_paths)

    present_component_ids: list[str] = []
    verified_file_count = 0
    for component in manifest.components:
        for release_file in component.files:
            if release_file.path in inventory:
                continue
            declared_candidate = root_path.joinpath(*release_file.path.split("/"))
            if declared_candidate.exists():
                issues.append(
                    f"declared release path is not a regular file: {release_file.path}"
                )
        present_files = [file for file in component.files if file.path in inventory]
        if not present_files:
            if component.required:
                issues.append(f"required component is missing: {component.component_id}")
            continue
        present_component_ids.append(component.component_id)
        if len(present_files) != len(component.files):
            missing = sorted(
                release_file.path
                for release_file in component.files
                if release_file.path not in inventory
            )
            issues.append(
                f"component is only partially present: {component.component_id}; "
                f"missing={', '.join(missing)}"
            )
        if not component.redistribution_approved:
            issues.append(
                f"bundled component is not approved for redistribution: "
                f"{component.component_id}"
            )
        if component.license_reference.upper() == "NOASSERTION":
            issues.append(
                f"bundled component has NOASSERTION license: {component.component_id}"
            )

        for release_file in present_files:
            candidate = inventory[release_file.path]
            try:
                resolved_candidate = candidate.resolve(strict=True)
            except (OSError, RuntimeError) as error:
                issues.append(f"cannot resolve release file {release_file.path}: {error}")
                continue
            if not _is_within_root(resolved_candidate, resolved_root):
                issues.append(f"release file resolves outside root: {release_file.path}")
                continue
            try:
                actual_size = candidate.stat().st_size
                actual_sha256 = _hash_file(candidate)
            except OSError as error:
                issues.append(f"cannot verify release file {release_file.path}: {error}")
                continue
            if actual_size != release_file.size_bytes:
                issues.append(
                    f"release file size mismatch: {release_file.path}; "
                    f"expected={release_file.size_bytes}, actual={actual_size}"
                )
            if actual_sha256 != release_file.sha256:
                issues.append(
                    f"release file SHA-256 mismatch: {release_file.path}; "
                    f"expected={release_file.sha256}, actual={actual_sha256}"
                )
            if actual_size == release_file.size_bytes and actual_sha256 == release_file.sha256:
                verified_file_count += 1

    if issues:
        raise ReleaseManifestError(issues)
    return ReleaseTreeVerification(
        manifest=manifest,
        present_component_ids=tuple(present_component_ids),
        verified_file_count=verified_file_count,
    )
