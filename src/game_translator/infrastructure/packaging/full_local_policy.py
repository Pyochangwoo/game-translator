from __future__ import annotations

from dataclasses import dataclass

from .manifest import ReleaseManifest


@dataclass(frozen=True, slots=True)
class FullLocalComponentSpec:
    component_id: str
    role: str
    required_path: str
    owned_prefix: str


FULL_LOCAL_COMPONENT_SPECS = (
    FullLocalComponentSpec(
        component_id="llama-runtime",
        role="LOCAL_AI_RUNTIME",
        required_path="runtime/llama/llama-server.exe",
        owned_prefix="runtime/llama/",
    ),
    FullLocalComponentSpec(
        component_id="rosetta-model",
        role="LOCAL_AI_MODEL",
        required_path="models/llm/rosetta.gguf",
        owned_prefix="models/llm/",
    ),
)


def full_local_component_issues(manifest: ReleaseManifest) -> tuple[str, ...]:
    """Validate exact FULL_LOCAL component ownership, not only flat path presence."""

    if not isinstance(manifest, ReleaseManifest):
        raise TypeError("manifest must be ReleaseManifest.")

    issues: list[str] = []
    components = {component.component_id: component for component in manifest.components}
    for spec in FULL_LOCAL_COMPONENT_SPECS:
        component = components.get(spec.component_id)
        if component is None:
            issues.append(f"missing FULL_LOCAL component: {spec.component_id}")
            continue
        if not component.required:
            issues.append(f"FULL_LOCAL component must be required: {spec.component_id}")
        if component.role != spec.role:
            issues.append(
                f"FULL_LOCAL component has wrong role: {spec.component_id}"
            )
        component_paths = {release_file.path for release_file in component.files}
        if spec.required_path not in component_paths:
            issues.append(
                f"FULL_LOCAL component omits its required path: {spec.component_id}"
            )
        foreign_paths = sorted(
            path for path in component_paths if not path.startswith(spec.owned_prefix)
        )
        if foreign_paths:
            issues.append(
                f"FULL_LOCAL component owns paths outside {spec.owned_prefix}: "
                f"{spec.component_id}"
            )

    for component in manifest.components:
        for release_file in component.files:
            for spec in FULL_LOCAL_COMPONENT_SPECS:
                if (
                    release_file.path.startswith(spec.owned_prefix)
                    and component.component_id != spec.component_id
                ):
                    issues.append(
                        "FULL_LOCAL path belongs to the wrong component: "
                        f"{release_file.path}"
                    )
    return tuple(dict.fromkeys(issues))


__all__ = [
    "FULL_LOCAL_COMPONENT_SPECS",
    "FullLocalComponentSpec",
    "full_local_component_issues",
]
