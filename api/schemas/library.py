"""Pydantic schemas for the local work library bridge API.

本地作品库桥接 API 的请求与响应模型。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


class LibraryStatusResponse(BaseModel):
    enabled: bool = Field(..., description="作品库桥接是否启用")
    protocol: str | None = Field(default=None)
    schema_version: int | None = Field(default=None)
    library_id: str | None = Field(default=None)
    works_count: int = Field(default=0)
    assets_count: int = Field(default=0)
    managed_objects_count: int = Field(default=0)
    managed_objects_bytes: int = Field(default=0)
    deliveries_count: int = Field(default=0)
    pending_count: int = Field(default=0)


class LibraryDeliveryResponse(BaseModel):
    status: Literal["success", "error"]
    message: str
    delivery: dict[str, Any] | None = None


class LibraryArchiveRequest(BaseModel):
    """Explicit 'Save to Library' request from Studio frontend."""

    download_url: str | None = Field(default=None, min_length=1)
    file_path: str | None = Field(default=None, min_length=1)
    op_id: str | None = Field(default=None, max_length=128)
    title: str | None = Field(default=None, max_length=256)
    mode: str = Field(default="flat", max_length=64)
    work_id: str | None = Field(default=None, max_length=128)
    task_id: str | None = Field(default=None, max_length=128)
    project_id: str | None = Field(default=None, max_length=128)
    revision_id: str | None = Field(default=None, max_length=128)
    base_revision_id: str | None = Field(default=None, max_length=128)
    dirty_draft: bool = Field(default=False)
    format_hint: str | None = Field(default=None, max_length=32)
    kind: Literal["model", "project", "image", "attachment"] | None = None
    summary: dict[str, Any] | None = None

    @model_validator(mode="after")
    def require_source(self) -> "LibraryArchiveRequest":
        if not self.download_url and not self.file_path:
            raise ValueError("Either download_url or file_path is required")
        return self


class LibraryIndexExternalRequest(BaseModel):
    """Trusted host-only request to index a user-saved external file without copying."""

    external_path: str = Field(..., min_length=1, max_length=4096)
    via: Literal["native_save", "electron_download", "project_save", "project_open"]
    op_id: str | None = Field(default=None, max_length=128)
    title: str | None = Field(default=None, max_length=256)
    mode: str = Field(default="flat", max_length=64)
    work_id: str | None = Field(default=None, max_length=128)
    task_id: str | None = Field(default=None, max_length=128)
    project_id: str | None = Field(default=None, max_length=128)
    revision_id: str | None = Field(default=None, max_length=128)
    base_revision_id: str | None = Field(default=None, max_length=128)
    dirty_draft: bool = Field(default=False)
    expected_sha256: str | None = Field(default=None, max_length=64)
    format_hint: str | None = Field(default=None, max_length=32)
    kind: Literal["model", "project", "image", "attachment"] | None = None
    summary: dict[str, Any] | None = None


class LibraryReopenSlicerRequest(BaseModel):
    """Dedicated asset-id entry point to reopen a managed library asset in a slicer."""

    asset_id: str = Field(..., min_length=1, max_length=128)
    slicer_id: str = Field(..., min_length=1, max_length=128)
    slicer_path: str | None = Field(default=None, max_length=4096)
    op_id: str | None = Field(default=None, max_length=128)


class LibraryWorksListResponse(BaseModel):
    items: list[dict[str, Any]] = Field(default_factory=list)
    has_more: bool = False
    next_cursor: dict[str, str] | None = None


class LibraryReconcileResponse(BaseModel):
    status: Literal["success", "disabled"]
    cleaned_temp_files: int = 0
    reconciled_deliveries: int = 0
    cleared_already_committed: int = 0
    cleared_stale_reservations: int = 0
    unrecoverable_pending: int = 0
