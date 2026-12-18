"""Lumina local work library package (Studio-side bridge).

Lumina 本地作品库桥接底座（Studio 本体侧）。
"""

from core.library.metadata import (
    ExtractedArtifactMetadata,
    extract_artifact_metadata,
    persist_thumbnail_to_cache,
)
from core.library.paths import (
    LIBRARY_PROTOCOL,
    LIBRARY_SCHEMA_VERSION,
    assert_non_overlapping_library_root,
    is_library_disabled,
    is_path_inside_root,
    is_protected_library_path,
    resolve_library_cache_dir,
    resolve_library_root,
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
