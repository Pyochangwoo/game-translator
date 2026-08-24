"""Windows standalone packaging infrastructure."""

from .generation import (
    ReleaseComponentMetadata,
    ReleaseGenerationMetadata,
    ReleaseIncludePath,
    generate_release_manifest,
    load_release_generation_metadata,
    manifest_path_relative_to_root,
)
from .manifest import (
    BuildToolVersion,
    ReleaseComponent,
    ReleaseFile,
    ReleaseManifest,
    ReleaseManifestError,
    ReleaseTreeVerification,
    load_release_manifest,
    verify_release_tree,
)

__all__ = [
    "BuildToolVersion",
    "ReleaseComponent",
    "ReleaseComponentMetadata",
    "ReleaseFile",
    "ReleaseGenerationMetadata",
    "ReleaseIncludePath",
    "ReleaseManifest",
    "ReleaseManifestError",
    "ReleaseTreeVerification",
    "generate_release_manifest",
    "load_release_generation_metadata",
    "load_release_manifest",
    "manifest_path_relative_to_root",
    "verify_release_tree",
]
