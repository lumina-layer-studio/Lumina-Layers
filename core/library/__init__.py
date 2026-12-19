"""Lumina local work library package (Studio-side bridge).

Lumina 本地作品库桥接底座（Studio 本体侧）。
"""

from core.library.metadata import (
    ExtractedArtifactMetadata,
    extract_artifact_metadata,
    persist_thumbnail_to_cache,
    verify_3mf_archive,
)
from core.library.paths import (
    LIBRARY_PROTOCOL,
    LIBRARY_SCHEMA_VERSION,
    assert_non_overlapping_library_root,
    is_library_disabled,
    is_managed_runtime_env,
    is_path_inside_root,
    is_protected_library_path,
    resolve_library_cache_dir,
    resolve_library_mode,
    resolve_library_root,
    validate_runtime_key,
    validate_sha256,
    validate_single_segment_uuid,
)
from core.library.store import (
    DeliveryRecordResult,
    LibraryBoundaryError,
    LibraryError,
    LibraryObjectConflictError,
    LibraryStore,
    LibraryVersionIncompatibleError,
)

__all__ = [
    "DeliveryRecordResult",
    "ExtractedArtifactMetadata",
    "LIBRARY_PROTOCOL",
    "LIBRARY_SCHEMA_VERSION",
    "LibraryBoundaryError",
    "LibraryError",
    "LibraryObjectConflictError",
    "LibraryStore",
    "LibraryVersionIncompatibleError",
    "assert_non_overlapping_library_root",
    "extract_artifact_metadata",
    "is_library_disabled",
    "is_path_inside_root",
    "is_protected_library_path",
    "persist_thumbnail_to_cache",
    "resolve_library_cache_dir",
    "resolve_library_root",
]
