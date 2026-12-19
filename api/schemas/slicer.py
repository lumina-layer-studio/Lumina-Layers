"""Slicer domain Pydantic schemas.
Slicer 领域的 Pydantic 数据模型定义。

This module defines request and response models for the slicer detection
and launch API, including slicer info, detection response, launch request,
and launch response.
本模块定义切片软件检测与启动 API 的请求和响应模型，
包括切片软件信息、检测响应、启动请求和启动响应。
"""

from __future__ import annotations

from typing import Any, List

from pydantic import BaseModel, Field, field_validator, model_validator

from core.library.paths import validate_single_segment_uuid


class SlicerInfo(BaseModel):
    """Information about a detected slicer application.
    已检测到的切片软件信息。

    Attributes:
        id: Slicer identifier, e.g. "bambu_studio".
            切片软件标识符。
        display_name: Human-readable display name, e.g. "Bambu Studio".
            显示名称。
        exe_path: Redacted compatibility field; public responses do not expose
            the local executable path.
            脱敏兼容字段；公开响应不暴露本机可执行文件路径。
    """

    id: str = Field(..., min_length=1, description="切片软件标识符")
    display_name: str = Field(..., description="显示名称")
    exe_path: str | None = Field(default=None, description="已脱敏的可执行文件路径")
    source: str = Field(default="auto", description="检测来源")


class SlicerDetectResponse(BaseModel):
    """Response model for slicer detection endpoint.
    切片软件检测端点的响应模型。

    Attributes:
        slicers: List of all detected slicer applications.
            已检测到的切片软件列表。
    """

    slicers: List[SlicerInfo] = Field(default_factory=list, description="已检测切片软件列表")


class SlicerLaunchRequest(BaseModel):
    """Request model for launching a slicer with a file.
    启动切片软件打开文件的请求模型。

    Attributes:
        slicer_id: Identifier of the slicer to launch.
            要启动的切片软件 ID。
        file_path: Legacy server-local path to the 3MF file to open.
            旧版服务器本地 3MF 文件路径。
        download_url: Public ``/api/files/<id>`` URL for the 3MF artifact.
            公开的 3MF 产物 ``/api/files/<id>`` 地址。
    """

    slicer_id: str = Field(..., description="要启动的切片软件 ID")
    file_path: str | None = Field(
        default=None,
        min_length=1,
        description="旧版要打开的 3MF 文件路径",
    )
    download_url: str | None = Field(
        default=None,
        min_length=1,
        description="要打开的 3MF 下载 URL",
    )
    slicer_path: str | None = Field(default=None, description="可选手动切片软件路径")
    op_id: str | None = Field(default=None, max_length=64, description="可选幂等交付操作号")
    title: str | None = Field(default=None, max_length=256, description="可选作品标题")
    mode: str | None = Field(default=None, max_length=64, description="可选工艺模式")
    work_id: str | None = Field(default=None, max_length=64, description="可选作品组 ID")
    task_id: str | None = Field(default=None, max_length=128, description="可选生成任务 ID")
    project_id: str | None = Field(default=None, max_length=128, description="可选关联工程 ID")
    revision_id: str | None = Field(default=None, max_length=128, description="可选精确修订 ID")
    base_revision_id: str | None = Field(default=None, max_length=128, description="可选脏草稿基线修订 ID")
    dirty_draft: bool = Field(default=False, description="是否存在未保存草稿修改")
    summary: dict[str, Any] | None = Field(default=None, description="可选导出参数摘要")

    @field_validator("op_id")
    @classmethod
    def check_op_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_single_segment_uuid(value, field_name="op_id")

    @field_validator("work_id")
    @classmethod
    def check_work_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_single_segment_uuid(value, field_name="work_id")

    @model_validator(mode="after")
    def require_launch_source(self) -> "SlicerLaunchRequest":
        if not self.file_path and not self.download_url:
            raise ValueError("Either file_path or download_url is required")
        return self


class SlicerCustomPathRequest(BaseModel):
    """Request model for validating a user-provided slicer path.
    校验用户手动提供的切片软件路径的请求模型。
    """

    path: str = Field(..., min_length=1, description="切片软件路径")


class SlicerCustomPathResponse(BaseModel):
    """Response model for validating a user-provided slicer path.
    校验用户手动提供的切片软件路径的响应模型。
    """

    status: str = Field(..., description="结果状态 (success / error)")
    message: str = Field(..., description="描述信息")
    slicer: SlicerInfo | None = Field(default=None, description="已识别切片软件")


class SlicerLaunchResponse(BaseModel):
    """Response model for slicer launch endpoint.
    切片软件启动端点的响应模型。

    Attributes:
        status: Result status, either "success" or "error".
            结果状态，"success" 或 "error"。
        message: Descriptive message about the launch result.
            描述信息。
    """

    status: str = Field(..., description="结果状态 (success / error)")
    message: str = Field(..., description="描述信息")
    library_delivery: dict[str, Any] | None = Field(
        default=None,
        description="作品库持久化收录回执（直发前已安全落地原件）",
    )
