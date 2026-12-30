"""Core-layer domain exceptions.

Core modules should raise these exceptions instead of API-specific errors.
"""

from __future__ import annotations

import errno
from dataclasses import dataclass
from typing import Any, Mapping


def is_allocation_error(exc: BaseException) -> bool:
    if isinstance(exc, MemoryError) or (isinstance(exc, OSError) and exc.errno == errno.ENOMEM):
        return True
    if getattr(exc, "code", None) == -4:
        import cv2
        return isinstance(exc, cv2.error)  # cv::Error::StsNoMem
    return False


@dataclass
class CoreError(Exception):
    """Base exception for core-layer failures."""

    detail: str
    error_type: str = "core_error"

    def __str__(self) -> str:
        return self.detail

    def __reduce__(self) -> tuple:
        # Keyword construction leaves BaseException.args empty in a worker.
        return type(self), (self.detail,), vars(self)


class ExportStorageError(CoreError):
    """Filesystem facts preserved across the export worker boundary."""

    def __init__(self, code: str, output_path: str, stage: str, volume: str,
                 available_bytes: int | None, os_errno: int | None, winerror: int | None) -> None:
        super().__init__(f"Could not save the 3MF on {volume} ({stage}).", code)
        self.output_path = output_path
        self.stage = stage
        self.volume = volume
        self.available_bytes = available_bytes
        self.errno = os_errno
        self.winerror = winerror

    def __reduce__(self) -> tuple[type[ExportStorageError], tuple]:
        return type(self), (self.error_type, self.output_path, self.stage, self.volume,
                            self.available_bytes, self.errno, self.winerror)


class CoreValidationError(CoreError):
    """Raised when caller input/parameters are invalid for core logic."""

    def __init__(self, detail: str):
        super().__init__(detail=detail, error_type="core_validation_error")


class SourceImageTooLargeError(CoreValidationError, ValueError):
    """Raised when an image exceeds safe pixel dimensions for decoding."""

    def __init__(
        self,
        detail: str = (
            "The image dimensions are too large to process safely. "
            "Reduce the image resolution and upload it again."
        ),
    ) -> None:
        super().__init__(detail)
        self.error_type = "source_image_too_large"


class CloisonneChamberError(CoreValidationError, ValueError):
    def __init__(self, detail: str):
        super().__init__(detail)
        self.error_type = "cloisonne_no_printable_chamber"


class CloisonneSolidError(CoreValidationError):
    def __init__(self, detail: str):
        super().__init__(detail)
        self.error_type = "cloisonne_invalid_solid"


class CloisonneBudgetError(CoreValidationError):
    def __init__(self, detail: str):
        super().__init__(detail)
        self.error_type = "cloisonne_geometry_budget_exceeded"


class InvalidWireMapError(CoreValidationError):
    def __init__(self, detail: str = (
        "请选择有效的 PNG、JPEG、WebP、BMP 或独立矢量 SVG 掐丝图。 / "
        "Choose a valid PNG, JPEG, WebP, BMP or self-contained vector SVG wire map."
    )):
        super().__init__(detail)
        self.error_type = "cloisonne_invalid_wire_map"


class WireMapRequiredError(CoreValidationError):
    def __init__(self, detail: str = (
        "请先上传自定义掐丝图，再生成模型。 / Upload a custom wire map before generating."
    )):
        super().__init__(detail)
        self.error_type = "cloisonne_wire_map_required"


class CloisonneHoleCompensationError(CoreValidationError):
    def __init__(self, detail: str = (
        "掐丝生成请关闭 SVG 小洞补偿，或关闭掐丝以使用补偿。 / "
        "Disable SVG hole compensation to generate cloisonné, or disable cloisonné to compensate holes."
    )):
        super().__init__(detail)
        self.error_type = "cloisonne_svg_hole_compensation_conflict"


class InvalidSavedTemplateError(CoreValidationError, ValueError):
    """A saved template could be read but its document is damaged."""


class MaterialSyncBusyError(CoreError, RuntimeError):
    def __init__(self, detail: str = "耗材库正在入库，请稍候重试。 / The material library is busy; please retry shortly."):
        super().__init__(detail, "material_sync_busy")


class MaterialRegistryNetworkError(CoreError, RuntimeError):
    def __init__(self, detail: str = "耗材下载连接失败，请检查网络后重试。 / Material download failed; check your network and retry."):
        super().__init__(detail, "material_registry_network")


class MaterialRegistryProxyError(MaterialRegistryNetworkError):
    """The system proxy could not be initialized for a registry request."""

    def __init__(self, detail: str):
        super().__init__(detail)
        self.error_type = "material_registry_proxy"


class MaterialRegistryTimeoutError(MaterialRegistryNetworkError):
    def __init__(self, detail: str = "耗材下载连接超时，请检查网络后重试。 / Material download timed out; check your network and retry."):
        super().__init__(detail)
        self.error_type = "material_registry_timeout"


class MaterialRegistryPackageError(CoreValidationError, ValueError):
    def __init__(self, detail: str = "耗材包完整性校验失败，请重新下载。 / Material package validation failed; download it again."):
        super().__init__(detail)
        self.error_type = "material_registry_package_invalid"


class MaterialRegistryNotFoundError(CoreError, RuntimeError):
    def __init__(
        self,
        detail: str = "远端没有找到该耗材或目录条目。请刷新耗材目录后重试。 / The remote material or catalog entry was not found. Refresh the material catalog and try again.",
    ) -> None:
        super().__init__(detail, "material_registry_package_not_found")


class MaterialRegistryUnavailableError(CoreError, RuntimeError):
    def __init__(
        self,
        detail: str = "远端耗材服务暂时不可用。请稍后重试。 / The remote material service is temporarily unavailable. Try again later.",
    ) -> None:
        super().__init__(detail, "material_registry_unavailable")


class CoatingLayerHeightError(CoreValidationError):
    """The selected nozzle cannot divide the requested film into printable layers."""


class LoopMaterialError(CoreValidationError, ValueError):
    @classmethod
    def unresolved(cls, material_id: int, reason: str) -> LoopMaterialError:
        error = cls(
            f"Loop material identity or preview color is unavailable for slot {material_id}. "
            "Check the material palette and run preview again."
        )
        error.error_type = reason
        return error


class KeychainPlacementError(CoreValidationError):
    """The final ring cannot be printed as an attached part with an open bore."""

    @classmethod
    def detached(cls) -> KeychainPlacementError:
        return cls(
            "挂件环与主体没有实体接合。请调整挂件环的位置、角度或偏移。 / "
            "The keychain loop has no solid joint to the model. Adjust its position, angle or offsets."
        )

    @classmethod
    def blocked(cls) -> KeychainPlacementError:
        return cls(
            "挂孔已被主体完全堵住。请调整挂件环的位置、角度或偏移。 / "
            "The model completely blocks the keychain hole. Adjust the loop position, angle or offsets."
        )


class MaterialArchiveUnavailableError(CoreValidationError):
    """A selected conversion material is missing or has unusable calibration data."""

    def __init__(self, detail: str):
        super().__init__(detail)
        self.error_type = "material_archive_unavailable"


class TemplateSlotCapacityError(CoreValidationError):
    """The imported template cannot hold every material used by the model."""

    def __init__(self, required_slots: int, available_slots: int, source: Mapping[str, str] | None = None):
        self.source = dict(source or {})
        self.required_slots = required_slots
        self.available_slots = available_slots
        super().__init__(
            f"This model needs {required_slots} material slots, but the selected "
            f"3MF template has {available_slots}. Choose a template with at least "
            f"{required_slots} slots or use fewer materials."
        )
        self.error_type = "template_slot_capacity"

    def __reduce__(self) -> tuple:
        return type(self), (self.required_slots, self.available_slots, self.source)


class TemplateMaterialMappingError(CoreValidationError):
    """An imported template has unresolved material-to-nozzle assignments."""

    def __init__(
        self, field: str, material_count: int, value_count: int, mapping_mode: str,
        projection: Mapping[str, Any] | None = None,
    ) -> None:
        self.projection = dict(projection or {})
        self.field = field
        self.material_count = material_count
        self.value_count = value_count
        self.mapping_mode = mapping_mode
        super().__init__(
            f"The selected 3MF template has incomplete nozzle assignments "
            f"({value_count} entries for {material_count} materials) in {mapping_mode} mode. Open it in "
            "Bambu Studio, assign every material to a nozzle, then save and import "
            "the project again. Alternatively, select automatic material grouping "
            "in Bambu Studio before saving and importing the template."
        )
        self.error_type = "template_material_mapping"

    def __reduce__(self) -> tuple:
        return type(self), (self.field, self.material_count, self.value_count, self.mapping_mode, self.projection)


class TemplateLayoutError(CoreValidationError):
    """A source project's native settings cannot be projected without data loss."""

    def __init__(self, layout: Mapping[str, Any]) -> None:
        self.layout = {
            key: layout[key] for key in (
                "field", "domain", "source_slots", "target_slots", "actual_length",
                "source_slicer", "source_version", "material_position", "reason",
            ) if key in layout
        }
        field = self.layout.get("field", "settings")
        source = " ".join(str(self.layout[key]) for key in ("source_slicer", "source_version") if self.layout.get(key))
        if self.layout.get("domain") == "hardware":
            super().__init__(
                f"模板 {source} 的 {field} 与所选设备不匹配。请选择对应的切片软件、打印机或喷嘴。 / "
                f"Template {source} has incompatible {field}. Select its slicer, printer and nozzle."
            )
            self.error_type = "template_hardware_mismatch"
            return
        if position := self.layout.get("material_position"):
            message = (
                f"模板 {source} 的 {field} 在第 {position} 种耗材处有无效值，请检查该槽位的喷头编号。 / "
                f"Template {source} has an invalid nozzle index for material {position} in {field}."
            )
        else:
            message = (
                f"自定义 3MF 模板的 {field} 无法对应到本次导出的耗材槽位。"
                "请在原切片软件中检查耗材与喷头配置，重新保存并导入模板。 / "
                f"The custom 3MF template field {field} cannot be mapped to the exported material slots. "
                "Check the material and nozzle settings in the original slicer, then save and import the template again."
            )
        super().__init__(message)
        self.error_type = "template_layout_error"

    def __reduce__(self) -> tuple[type[TemplateLayoutError], tuple[dict[str, Any]]]:
        return type(self), (self.layout,)


class TemplateHardwareMismatchError(TemplateLayoutError, ValueError):
    """Expose native hardware mismatches to both legacy and structured callers."""


class NativeMaterialSelectionError(CoreValidationError):
    """Report a native preset or plate choice the user must resolve.

    报告需要用户明确选择的原生耗材预设或打印板问题。
    """

    def __init__(self, material_selection: Mapping[str, Any]):
        self.material_selection = dict(material_selection)
        issues = self.material_selection.get("issues") or []
        message = str(issues[0]["message"]) if issues else "Resolve native material selections."
        super().__init__(message)
        self.error_type = "native_material_selection_required"

    def __reduce__(self) -> tuple:
        return type(self), (self.material_selection,)


class ExternalSpoolSelectionError(CoreValidationError):
    """The requested material cannot be assigned to the X2D external spool."""


class WipeTowerLayoutError(CoreValidationError):
    """Report a model-and-tower layout that cannot be safely exported.

    报告无法安全导出的模型与擦料塔布局；调用方应调整打印板或摆放选项。
    """

    def __init__(self, detail: str):
        super().__init__(detail)
        self.error_type = "wipe_tower_layout_unavailable"


class PuzzleLayoutError(WipeTowerLayoutError):
    def __init__(self, detail: str, reason: str = "", **measurements: object):
        super().__init__(detail)
        self.reason = reason
        self.measurements = measurements


class CoreDependencyError(CoreError):
    """Raised when optional dependencies or external resources are unavailable."""

    def __init__(self, detail: str):
        super().__init__(detail=detail, error_type="core_dependency_error")


class CoreProcessingError(CoreError):
    """Raised for unexpected processing failures in core logic."""

    def __init__(self, detail: str):
        super().__init__(detail=detail, error_type="core_processing_error")


class PreviewCacheStorageError(CoreError):
    """The temporary volume could not accommodate a preview cache artifact."""

    code = "preview_cache_insufficient_storage"
    message = (
        "预览缓存所在磁盘空间不足。请在该磁盘释放空间后重试。 / "
        "There is not enough disk space for the preview cache. "
        "Free up space on the drive that stores temporary files and try again."
    )

    def __init__(
        self, field: str, requested_bytes: int | None, free_bytes: int | None,
    ) -> None:
        self.field = field
        self.requested_bytes = requested_bytes
        self.free_bytes = free_bytes
        super().__init__(self.message, self.code)

    def __reduce__(
        self,
    ) -> tuple[type[PreviewCacheStorageError], tuple[str, int | None, int | None]]:
        return type(self), (self.field, self.requested_bytes, self.free_bytes)


class PreviewCacheShortWriteError(PreviewCacheStorageError):
    """The writer reported an incomplete array without confirming the reason."""

    code = "preview_cache_short_write"
    message = (
        "预览缓存未能写完。请检查临时目录所在磁盘的可用空间、配额及目录的写入权限，然后重试。 / "
        "The preview cache could not be written in full. Check free space, disk quota, "
        "and write access to the temporary directory, then try again."
    )


class NativeSvgInvalidError(CoreValidationError):
    """Report deterministic invalid input from the native SVG boundary.

    报告原生 SVG 边界识别出的确定性无效输入。
    """

    def __init__(self, detail: str, *, reason_code: str):
        self.reason_code = str(reason_code)
        super().__init__(detail)

    def __reduce__(self) -> tuple:
        from functools import partial

        return partial(type(self), reason_code=self.reason_code), (self.detail,)


class NativeSvgInternalError(CoreProcessingError):
    """Report a native SVG ABI or processing failure without legacy retry.

    报告原生 SVG ABI 或处理故障；此类错误不得静默走旧链路重试。
    """

    def __init__(self, detail: str, *, reason_code: str):
        self.reason_code = str(reason_code)
        super().__init__(detail)

    def __reduce__(self) -> tuple:
        from functools import partial

        return partial(type(self), reason_code=self.reason_code), (self.detail,)


class CachedPreviewAnalysisError(CoreError):
    """Raised when explicitly required preview analysis cannot be consumed.

    当用户的空间编辑要求复用预览分析，而缓存三件套无法安全读取或投影时抛出。
    """

    def __init__(self, detail: str):
        super().__init__(
            detail=detail,
            error_type="cached_preview_analysis_error",
        )
