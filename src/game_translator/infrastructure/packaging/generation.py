from __future__ import annotations

import json
import os
import stat
import tempfile
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .manifest import (
    BuildToolVersion,
    ReleaseManifestError,
    ReleaseTreeVerification,
    _array,
    _boolean,
    _collision_key,
    _exact_fields,
    _first_reparse_component,
    _hash_file,
    _integer,
    _is_symlink_or_reparse,
    _lexical_absolute,
    _nonempty_string,
    _object,
    _read_strict_json,
    _tree_inventory,
    _validate_release_path,
    load_release_manifest,
    verify_release_tree,
)

_MANIFEST_NAME = "release-manifest.json"
_PLACEHOLDER_VALUES = frozenset({"TBD", "UNKNOWN", "UNSET"})
_PLACEHOLDER_KEYS = frozenset(item.casefold() for item in _PLACEHOLDER_VALUES)


@dataclass(frozen=True, slots=True)
class ReleaseIncludePath:
    path: str
    role: str


@dataclass(frozen=True, slots=True)
class ReleaseComponentMetadata:
    component_id: str
    role: str
    required: bool
    version: str
    license_reference: str
    redistribution_approved: bool
    include_paths: tuple[ReleaseIncludePath, ...]


@dataclass(frozen=True, slots=True)
class ReleaseGenerationMetadata:
    schema_version: int
    product_version: str
    source_commit: str
    target_architecture: str
    sku: str
    build_tools: tuple[BuildToolVersion, ...]
    network_policy: str
    data_preservation_policy: str
    release_eligible: bool
    components: tuple[ReleaseComponentMetadata, ...]


def _reject_placeholder(value: str, *, location: str) -> str:
    if value.casefold() in _PLACEHOLDER_KEYS:
        raise ReleaseManifestError(f"{location} contains unresolved placeholder {value!r}")
    return value


def _build_tool(value: Any, *, index: int) -> BuildToolVersion:
    location = f"metadata.build_tools[{index}]"
    item = _object(value, location=location)
    _exact_fields(item, expected=frozenset({"name", "version"}), location=location)
    name = _nonempty_string(item["name"], location=f"{location}.name")
    version = _nonempty_string(item["version"], location=f"{location}.version")
    return BuildToolVersion(
        name=_reject_placeholder(name, location=f"{location}.name"),
        version=_reject_placeholder(version, location=f"{location}.version"),
    )


def _include_path(value: Any, *, component_index: int, index: int) -> ReleaseIncludePath:
    location = f"metadata.components[{component_index}].include_paths[{index}]"
    item = _object(value, location=location)
    _exact_fields(item, expected=frozenset({"path", "role"}), location=location)
    role = _nonempty_string(item["role"], location=f"{location}.role")
    return ReleaseIncludePath(
        path=_validate_release_path(item["path"], location=f"{location}.path"),
        role=_reject_placeholder(role, location=f"{location}.role"),
    )


def _component(value: Any, *, index: int) -> ReleaseComponentMetadata:
    location = f"metadata.components[{index}]"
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
                "include_paths",
            }
        ),
        location=location,
    )
    component_id = _nonempty_string(
        item["component_id"], location=f"{location}.component_id"
    )
    role = _nonempty_string(item["role"], location=f"{location}.role")
    version = _nonempty_string(item["version"], location=f"{location}.version")
    license_reference = _nonempty_string(
        item["license_reference"], location=f"{location}.license_reference"
    )
    if license_reference.upper() == "NOASSERTION":
        raise ReleaseManifestError(
            f"{location}.license_reference cannot be NOASSERTION"
        )
    return ReleaseComponentMetadata(
        component_id=_reject_placeholder(
            component_id,
            location=f"{location}.component_id",
        ),
        role=_reject_placeholder(role, location=f"{location}.role"),
        required=_boolean(item["required"], location=f"{location}.required"),
        version=_reject_placeholder(version, location=f"{location}.version"),
        license_reference=_reject_placeholder(
            license_reference,
            location=f"{location}.license_reference",
        ),
        redistribution_approved=_boolean(
            item["redistribution_approved"],
            location=f"{location}.redistribution_approved",
        ),
        include_paths=tuple(
            _include_path(selector, component_index=index, index=selector_index)
            for selector_index, selector in enumerate(
                _array(item["include_paths"], location=f"{location}.include_paths")
            )
        ),
    )


def _find_duplicates(values: list[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    duplicates: list[str] = []
    for value in values:
        key = _collision_key(value)
        if key in seen:
            duplicates.append(value)
        else:
            seen.add(key)
    return tuple(duplicates)


def _selectors_overlap(first: str, second: str) -> bool:
    first_key = _collision_key(first)
    second_key = _collision_key(second)
    return (
        first_key == second_key
        or first_key.startswith(f"{second_key}/")
        or second_key.startswith(f"{first_key}/")
    )


def _validate_selectors(components: tuple[ReleaseComponentMetadata, ...]) -> None:
    selectors: list[tuple[str, str]] = []
    for component in components:
        for selector in component.include_paths:
            owner = f"{component.component_id}:{selector.path}"
            for previous_owner, previous_path in selectors:
                if _selectors_overlap(previous_path, selector.path):
                    raise ReleaseManifestError(
                        "release metadata include paths overlap: "
                        f"{previous_owner!r} and {owner!r}"
                    )
            selectors.append((owner, selector.path))


def load_release_generation_metadata(path: Path) -> ReleaseGenerationMetadata:
    """Load strict build metadata used to enumerate a concrete staging tree."""

    metadata_path = Path(path)
    if _is_symlink_or_reparse(metadata_path):
        raise ReleaseManifestError(
            f"release metadata cannot be a symlink or reparse point: {metadata_path}"
        )
    try:
        status = metadata_path.lstat()
    except OSError as error:
        raise ReleaseManifestError(
            f"cannot inspect release metadata {metadata_path}: {error}"
        ) from error
    if not stat.S_ISREG(status.st_mode):
        raise ReleaseManifestError(f"release metadata is not a regular file: {metadata_path}")

    payload = _object(_read_strict_json(metadata_path), location="metadata")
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
        location="metadata",
    )
    schema_version = _integer(
        payload["schema_version"], location="metadata.schema_version", minimum=1
    )
    if schema_version != 1:
        raise ReleaseManifestError("metadata.schema_version must be 1")
    sku = _nonempty_string(payload["sku"], location="metadata.sku")
    if sku not in {"BASE", "FULL_LOCAL"}:
        raise ReleaseManifestError("metadata.sku must be BASE or FULL_LOCAL")
    target_architecture = _nonempty_string(
        payload["target_architecture"], location="metadata.target_architecture"
    )
    if target_architecture != "windows-x86_64":
        raise ReleaseManifestError(
            "metadata.target_architecture must be windows-x86_64 for Phase 18"
        )

    build_tools = tuple(
        _build_tool(item, index=index)
        for index, item in enumerate(
            _array(payload["build_tools"], location="metadata.build_tools")
        )
    )
    components = tuple(
        _component(item, index=index)
        for index, item in enumerate(
            _array(payload["components"], location="metadata.components")
        )
    )
    duplicate_tools = _find_duplicates([tool.name for tool in build_tools])
    if duplicate_tools:
        raise ReleaseManifestError(
            "metadata.build_tools contains case-insensitive duplicate names: "
            f"{', '.join(duplicate_tools)}"
        )
    duplicate_components = _find_duplicates(
        [component.component_id for component in components]
    )
    if duplicate_components:
        raise ReleaseManifestError(
            "metadata.components contains case-insensitive duplicate IDs: "
            f"{', '.join(duplicate_components)}"
        )
    _validate_selectors(components)

    source_commit = _nonempty_string(
        payload["source_commit"], location="metadata.source_commit"
    )
    product_version = _nonempty_string(
        payload["product_version"], location="metadata.product_version"
    )
    network_policy = _nonempty_string(
        payload["network_policy"], location="metadata.network_policy"
    )
    data_preservation_policy = _nonempty_string(
        payload["data_preservation_policy"],
        location="metadata.data_preservation_policy",
    )
    return ReleaseGenerationMetadata(
        schema_version=schema_version,
        product_version=_reject_placeholder(
            product_version,
            location="metadata.product_version",
        ),
        source_commit=_reject_placeholder(
            source_commit,
            location="metadata.source_commit",
        ),
        target_architecture=target_architecture,
        sku=sku,
        build_tools=build_tools,
        network_policy=_reject_placeholder(
            network_policy,
            location="metadata.network_policy",
        ),
        data_preservation_policy=_reject_placeholder(
            data_preservation_policy,
            location="metadata.data_preservation_policy",
        ),
        release_eligible=_boolean(
            payload["release_eligible"], location="metadata.release_eligible"
        ),
        components=components,
    )


@dataclass(frozen=True, slots=True)
class _ResolvedRoot:
    lexical: Path
    canonical: Path


def _resolve_root(root: Path) -> _ResolvedRoot:
    root_path = _lexical_absolute(Path(root))
    reparse_component = _first_reparse_component(root_path)
    if reparse_component is not None:
        raise ReleaseManifestError(
            "release root contains a symlink or reparse path component: "
            f"{reparse_component}"
        )
    try:
        status = root_path.lstat()
        resolved = root_path.resolve(strict=True)
    except OSError as error:
        raise ReleaseManifestError(f"cannot resolve release root {root_path}: {error}") from error
    if not stat.S_ISDIR(status.st_mode):
        raise ReleaseManifestError(f"release root is not a directory: {root_path}")
    return _ResolvedRoot(lexical=root_path, canonical=resolved)


def _resolve_output(root: _ResolvedRoot, output: Path) -> tuple[Path, str]:
    output_path = Path(output)
    if ".." in output_path.parts:
        raise ReleaseManifestError("manifest output path cannot contain traversal segments")
    lexical_output = _lexical_absolute(
        output_path if output_path.is_absolute() else Path.cwd() / output_path
    )
    try:
        resolved_output = lexical_output.resolve(strict=False)
        relative = resolved_output.relative_to(root.canonical).as_posix()
    except (OSError, RuntimeError, ValueError) as error:
        raise ReleaseManifestError(
            f"manifest output must resolve inside the release root: {output_path}"
        ) from error
    relative = _validate_release_path(relative, location="manifest output path")
    if relative != _MANIFEST_NAME:
        raise ReleaseManifestError(
            f"manifest output must be the release-root file {_MANIFEST_NAME!r}"
        )
    if lexical_output.exists() or lexical_output.is_symlink():
        raise ReleaseManifestError(f"refusing to overwrite manifest output: {lexical_output}")
    if lexical_output.parent != root.lexical:
        raise ReleaseManifestError("manifest output parent must be the release root")
    return lexical_output, relative


def _validated_inventory(root: Path) -> dict[str, Path]:
    inventory, inventory_issues = _tree_inventory(root)
    issues = list(inventory_issues)
    seen: dict[str, str] = {}
    for relative_path in sorted(inventory):
        try:
            validated = _validate_release_path(
                relative_path,
                location=f"staged path {relative_path!r}",
            )
        except ReleaseManifestError as error:
            issues.extend(error.issues)
            continue
        key = _collision_key(validated)
        previous = seen.get(key)
        if previous is not None:
            issues.append(
                "staged paths collide case-insensitively: "
                f"{previous!r} and {relative_path!r}"
            )
        else:
            seen[key] = relative_path
    if issues:
        raise ReleaseManifestError(issues)
    return inventory


def _matching_paths(selector: str, inventory: dict[str, Path]) -> tuple[str, ...]:
    prefix = f"{selector}/"
    return tuple(
        sorted(
            path
            for path in inventory
            if path == selector or path.startswith(prefix)
        )
    )


def _manifest_payload(
    metadata: ReleaseGenerationMetadata,
    inventory: dict[str, Path],
) -> dict[str, Any]:
    claimed_paths: dict[str, str] = {}
    components: list[dict[str, Any]] = []
    for component in sorted(
        metadata.components,
        key=lambda item: _collision_key(item.component_id),
    ):
        files: list[dict[str, Any]] = []
        for selector in sorted(
            component.include_paths,
            key=lambda item: _collision_key(item.path),
        ):
            matches = _matching_paths(selector.path, inventory)
            if not matches:
                raise ReleaseManifestError(
                    "release metadata include path matched no staged files: "
                    f"{component.component_id}:{selector.path}"
                )
            for relative_path in matches:
                previous = claimed_paths.get(relative_path)
                if previous is not None:
                    raise ReleaseManifestError(
                        f"staged file is selected more than once: {relative_path}; "
                        f"selectors={previous!r}, "
                        f"{component.component_id + ':' + selector.path!r}"
                    )
                claimed_paths[relative_path] = f"{component.component_id}:{selector.path}"
                candidate = inventory[relative_path]
                try:
                    size_bytes = candidate.stat().st_size
                    sha256 = _hash_file(candidate)
                except OSError as error:
                    raise ReleaseManifestError(
                        f"cannot hash staged file {relative_path}: {error}"
                    ) from error
                files.append(
                    {
                        "path": relative_path,
                        "size_bytes": size_bytes,
                        "sha256": sha256,
                        "role": selector.role,
                    }
                )
        components.append(
            {
                "component_id": component.component_id,
                "role": component.role,
                "required": component.required,
                "version": component.version,
                "license_reference": component.license_reference,
                "redistribution_approved": component.redistribution_approved,
                "files": sorted(files, key=lambda item: _collision_key(str(item["path"]))),
            }
        )

    unlisted = sorted(set(inventory) - set(claimed_paths))
    if unlisted:
        raise ReleaseManifestError(
            [f"staged file has no component metadata: {path}" for path in unlisted]
        )

    return {
        "schema_version": metadata.schema_version,
        "product_version": metadata.product_version,
        "source_commit": metadata.source_commit,
        "target_architecture": metadata.target_architecture,
        "sku": metadata.sku,
        "build_tools": [
            {"name": tool.name, "version": tool.version}
            for tool in sorted(
                metadata.build_tools,
                key=lambda item: _collision_key(item.name),
            )
        ],
        "network_policy": metadata.network_policy,
        "data_preservation_policy": metadata.data_preservation_policy,
        "release_eligible": metadata.release_eligible,
        "components": components,
    }


def _canonical_json(payload: dict[str, Any]) -> bytes:
    return (
        json.dumps(
            payload,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")


def generate_release_manifest(
    root: Path,
    *,
    metadata_path: Path,
    output_path: Path,
) -> ReleaseTreeVerification:
    """Generate and immediately verify a canonical manifest for a staging tree.

    Every regular staged file must be covered by exactly one non-overlapping metadata
    selector. The output is created exclusively and is removed if the post-write tree
    verification detects a race or integrity mismatch.
    """

    resolved_root = _resolve_root(Path(root))
    resolved_output, manifest_relative_path = _resolve_output(
        resolved_root,
        Path(output_path),
    )
    metadata = load_release_generation_metadata(Path(metadata_path))
    inventory = _validated_inventory(resolved_root.lexical)
    payload = _manifest_payload(metadata, inventory)
    encoded = _canonical_json(payload)

    temporary_path: Path | None = None
    created_output = False
    verification_succeeded = False
    try:
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".release-manifest-",
            suffix=".tmp",
            dir=resolved_root.lexical,
        )
        temporary_path = Path(temporary_name)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        load_release_manifest(temporary_path)
        if resolved_output.exists() or resolved_output.is_symlink():
            raise ReleaseManifestError(
                f"refusing to overwrite manifest output: {resolved_output}"
            )
        temporary_path.unlink()
        temporary_path = None
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        output_descriptor = os.open(resolved_output, flags, 0o644)
        created_output = True
        with os.fdopen(output_descriptor, "wb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        result = verify_release_tree(
            resolved_root.lexical,
            manifest_relative_path=manifest_relative_path,
        )
        verification_succeeded = True
        return result
    except OSError as error:
        raise ReleaseManifestError(f"cannot write release manifest: {error}") from error
    finally:
        if temporary_path is not None:
            with suppress(OSError):
                temporary_path.unlink(missing_ok=True)
        if created_output and not verification_succeeded:
            with suppress(OSError):
                resolved_output.unlink(missing_ok=True)


def manifest_path_relative_to_root(root: Path, manifest_path: Path) -> str:
    """Return a verifier-safe manifest path rooted at ``root``."""

    resolved_root = _resolve_root(Path(root))
    candidate = Path(manifest_path)
    if ".." in candidate.parts:
        raise ReleaseManifestError("manifest path cannot contain traversal segments")
    absolute_candidate = candidate if candidate.is_absolute() else Path.cwd() / candidate
    if _is_symlink_or_reparse(absolute_candidate):
        raise ReleaseManifestError(
            f"release manifest cannot be a symlink or reparse point: {manifest_path}"
        )
    try:
        resolved_candidate = absolute_candidate.resolve(strict=True)
        relative = resolved_candidate.relative_to(resolved_root.canonical).as_posix()
    except (OSError, RuntimeError, ValueError) as error:
        raise ReleaseManifestError(
            f"manifest path must resolve inside the release root: {manifest_path}"
        ) from error
    return _validate_release_path(relative, location="manifest path")
