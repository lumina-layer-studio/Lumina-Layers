from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import json
import os
from pathlib import Path, PureWindowsPath
import re
from typing import Any

from core.resource_paths import resource_path


@dataclass(frozen=True)
class BuildPlateProfile:
    """Build plate identity and artwork for the device picker.

    设备选择器使用的打印板身份和图片；原生项目字段由 FatCat 解析。
    """

    id: str
    display_name: str
    display_name_zh: str
    image: str
    source_path: str
    source_version: str
    revision: str


@dataclass(frozen=True)
class DeviceProfile:
    """UI device identity and hardware at slicer + machine + nozzle grain.
    按切片器、机器和喷嘴确定的 UI 设备身份与硬件信息。
    """

    device_profile_id: str
    machine_profile_id: str
    slicer_id: str
    slicer_display_name: str
    source_version: str
    display_name: str
    brand: str
    vendor_key: str
    bed_width: int
    bed_depth: int
    bed_height: int
    thumbnail: str
    bed_model: str
    nozzle_size: str
    source_profile_name: str
    revision: str
    supported: bool
    build_plates: tuple[BuildPlateProfile, ...]
    default_build_plate_id: str


@dataclass(frozen=True)
class MachineRegistry:
    """In-memory index for generated Lumina machine registry data."""

    schema_version: int
    generated_at: str
    devices_by_id: dict[str, DeviceProfile]
    build_plates_by_device_id: dict[str, dict[str, BuildPlateProfile]]

    def get_device_profile(self, device_profile_id: str) -> DeviceProfile:
        return self.devices_by_id[device_profile_id]

    def resolve_build_plate(
        self,
        device_profile_id: str,
        build_plate_id: str | None = None,
    ) -> BuildPlateProfile:
        """Resolve and validate a build plate for one device profile.

        解析并校验设备配置对应的打印板。未传 ID 时使用机器的上游默认值。
        """

        device = self.get_device_profile(device_profile_id)
        selected_id = str(build_plate_id or device.default_build_plate_id).strip()
        if not selected_id:
            raise KeyError(f"Device profile has no build plate default: {device_profile_id}")
        try:
            return self.build_plates_by_device_id[device_profile_id][selected_id]
        except KeyError as exc:
            raise KeyError(
                f"Unsupported build plate {selected_id!r} for {device_profile_id}"
            ) from exc


class MachineRegistrySelectionError(ValueError):
    """Raised when an export device selection conflicts with the registry.

    导出设备选择与机器注册表冲突时抛出。
    """


def resolve_machine_registry_root() -> Path:
    """Resolve the single runtime machine-registry resource root.

    解析唯一的运行时机器注册表资源根目录。显式环境变量优先，
    默认使用仓库内置目录。
    """

    configured_root = os.environ.get("LUMINA_MACHINE_REGISTRY_DIR", "").strip()
    if configured_root:
        return Path(configured_root).expanduser().resolve()
    return (resource_path("machine_registry")).resolve()


_REGISTRY_TO_DETECTED_SLICER_ID = {
    "BambuStudio": "bambu_studio",
    "OrcaSlicer": "orca_slicer",
    "SnapmakerOrca": "snapmaker_orca",
    "ElegooSlicer": "elegoo_slicer",
    "AnycubicSlicerNext": "anycubic_slicer_next",
    "FlashStudio": "flash_studio",
    "QIDIStudio": "qidi_studio",
    "PrusaSlicer": "prusa_slicer",
}


def _detected_slicer_value(slicer: object, field: str) -> str:
    if isinstance(slicer, Mapping):
        return str(slicer.get(field) or "")
    return str(getattr(slicer, field, "") or "")


def _installed_profile_root_candidates(executable_path: Path) -> tuple[Path, ...]:
    if executable_path.suffix.casefold() == ".app":
        return (
            executable_path / "Contents" / "Resources" / "profiles",
            executable_path / "Contents" / "resources" / "profiles",
        )
    install_root = (
        executable_path if executable_path.is_dir() else executable_path.parent
    )
    return (
        install_root / "resources" / "profiles",
        install_root / "Resources" / "profiles",
        install_root / "profiles",
    )


def _find_installed_profile_asset(
    *,
    install_root: Path,
    profile_root: Path,
    vendor_key: str,
    filename: str,
) -> Path | None:
    if (
        not vendor_key
        or vendor_key in {".", ".."}
        or "/" in vendor_key
        or "\\" in vendor_key
        or "\0" in vendor_key
        or PureWindowsPath(vendor_key).drive
        or not filename
        or filename in {".", ".."}
        or "/" in filename
        or "\\" in filename
        or "\0" in filename
        or PureWindowsPath(filename).drive
    ):
        return None
    raw_vendor = Path(vendor_key)
    raw_filename = Path(filename)
    if (
        raw_vendor.is_absolute()
        or raw_vendor.name != vendor_key
        or raw_filename.is_absolute()
        or raw_filename.name != filename
        or raw_filename.suffix.casefold() != ".stl"
    ):
        return None
    try:
        resolved_install_root = install_root.resolve()
        resolved_profile_root = profile_root.resolve()
        if os.path.commonpath(
            [str(resolved_install_root), str(resolved_profile_root)]
        ) != str(resolved_install_root):
            return None
        vendor_root = (resolved_profile_root / raw_vendor).resolve()
        if os.path.commonpath(
            [str(resolved_profile_root), str(vendor_root)]
        ) != str(resolved_profile_root):
            return None
    except (OSError, ValueError):
        return None
    if not vendor_root.is_dir():
        return None
    target_key = filename.casefold()
    direct = vendor_root / filename
    candidates = [direct] if direct.is_file() else []
    if not candidates:
        try:
            candidates = sorted(
                (
                    candidate
                    for candidate in vendor_root.rglob("*")
                    if candidate.is_file()
                    and candidate.name.casefold() == target_key
                ),
                key=lambda candidate: candidate.as_posix().casefold(),
            )
        except OSError:
            return None
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
            if os.path.commonpath([str(vendor_root), str(resolved)]) != str(
                vendor_root
            ):
                continue
        except (OSError, ValueError):
            continue
        return resolved
    return None


def resolve_installed_bed_model(
    profile: DeviceProfile,
    *,
    detected_slicers: Iterable[object] | None = None,
) -> Path | None:
    """Resolve a native bed STL from the user's matching slicer installation.

    从用户本机对应切片软件中解析原生热床 STL。第三方模型不会复制进
    Lumina 仓库；找不到时调用方应使用 Lumina 自有 fallback。

    Args:
        profile: Selected machine registry device profile.
            当前选择的机器注册表设备配置。
        detected_slicers: Optional injected slicer detections for tests.
            测试可注入的切片软件检测结果。

    Returns:
        Resolved STL path inside the matching slicer profile root, or ``None``.
        对应切片器 profile 根目录内的 STL 路径；不可用时返回 ``None``。
    """

    filename = str(profile.bed_model or "").strip()
    vendor_key = str(profile.vendor_key or "").strip()
    detected_id = _REGISTRY_TO_DETECTED_SLICER_ID.get(profile.slicer_id)
    if not filename or not vendor_key or detected_id is None:
        return None
    if detected_slicers is None:
        from core.slicer import detect_installed_slicers

        detected_slicers = detect_installed_slicers()
    for slicer in detected_slicers:
        if _detected_slicer_value(slicer, "id") != detected_id:
            continue
        raw_executable_path = _detected_slicer_value(slicer, "exe_path").strip()
        if not raw_executable_path:
            continue
        executable_path = Path(raw_executable_path).expanduser()
        install_root = (
            executable_path
            if executable_path.is_dir()
            or executable_path.suffix.casefold() == ".app"
            else executable_path.parent
        )
        for profile_root in _installed_profile_root_candidates(executable_path):
            resolved = _find_installed_profile_asset(
                install_root=install_root,
                profile_root=profile_root,
                vendor_key=vendor_key,
                filename=filename,
            )
            if resolved is not None:
                return resolved
    return None


def _registry_printer_slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")


def _registry_printer_id(
    *,
    display_name: str,
    brand: str,
    existing_ids: set[str],
) -> str:
    base = _registry_printer_slug(display_name) or _registry_printer_slug(f"{brand}-{display_name}")
    candidate = base or "registry-printer"
    if candidate not in existing_ids:
        return candidate
    branded = _registry_printer_slug(f"{brand}-{display_name}")
    if branded and branded not in existing_ids:
        return branded
    suffix = 2
    while f"{candidate}-{suffix}" in existing_ids:
        suffix += 1
    return f"{candidate}-{suffix}"


def registry_printer_ids(registry: MachineRegistry) -> dict[tuple[str, str], str]:
    """Use the picker’s stable IDs even when names share a slug, such as XL and XL+."""
    from config import PRINTER_PROFILES

    ids = {(p.display_name.casefold(), p.brand.casefold()): p.id for p in PRINTER_PROFILES.values()}
    used = set(PRINTER_PROFILES)
    for device in sorted(registry.devices_by_id.values(), key=lambda item: (item.display_name, item.brand)):
        key = (device.display_name.casefold(), device.brand.casefold())
        if key not in ids:
            ids[key] = _registry_printer_id(display_name=device.display_name, brand=device.brand, existing_ids=used)
            used.add(ids[key])
    return ids


def resolve_implicit_device_profile(
    registry: MachineRegistry, *, printer_id: str, slicer: str, nozzle_size: object,
) -> DeviceProfile:
    """Match legacy export requests to one supported device. 为旧版导出请求匹配唯一设备。"""
    from config import format_native_nozzle_size, normalize_printer_profile_id, normalize_slicer_software_id

    software = normalize_slicer_software_id(slicer)
    nozzle = format_native_nozzle_size(nozzle_size)
    printer = normalize_printer_profile_id(printer_id)
    ids = registry_printer_ids(registry)
    matches = [
        profile for profile in registry.devices_by_id.values()
        if profile.supported and profile.slicer_id == software
        and profile.nozzle_size == nozzle
        and ids[profile.display_name.casefold(), profile.brand.casefold()] == printer
    ]
    if len(matches) != 1:
        raise MachineRegistrySelectionError(
            "This slicer does not support the selected printer and nozzle. "
            "Choose a compatible printer and nozzle in Settings."
        )
    return matches[0]


def validate_device_profile_selection(
    registry: MachineRegistry,
    *,
    device_profile_id: str,
    printer_id: str,
    slicer: str,
    nozzle_size: str,
    build_plate_id: str | None = None,
) -> tuple[DeviceProfile, BuildPlateProfile | None]:
    """Validate one export device and optional build plate selection.

    校验一次导出的设备配置及可选打印板组合。

    Args:
        registry: Loaded machine registry. 已加载的机器注册表。
        device_profile_id: Stable device profile ID. 稳定设备配置 ID。
        printer_id: Requested Lumina printer ID. 请求的 Lumina 打印机 ID。
        slicer: Requested slicer ID. 请求的切片软件 ID。
        nozzle_size: Requested native nozzle size. 请求的原生喷嘴尺寸。
        build_plate_id: Optional slicer-native plate ID. 可选原生打印板 ID。

    Returns:
        The validated device profile and optional build plate.
        已校验的设备配置及可选打印板。

    Raises:
        MachineRegistrySelectionError: If any selection component conflicts.
            任一选择与注册表能力冲突时抛出。
    """
    from config import (
        PRINTER_PROFILES,
        format_native_nozzle_size,
        normalize_printer_profile_id,
        normalize_slicer_software_id,
    )

    try:
        profile = registry.get_device_profile(device_profile_id)
    except KeyError as exc:
        raise MachineRegistrySelectionError(
            f"Unknown machine registry device profile: {device_profile_id}"
        ) from exc

    if not profile.supported:
        raise MachineRegistrySelectionError(
            f"Machine registry device profile is not supported: {device_profile_id}"
        )

    normalized_slicer = normalize_slicer_software_id(str(slicer or ""))
    normalized_nozzle = format_native_nozzle_size(nozzle_size) or str(
        nozzle_size or ""
    ).strip()
    if (
        profile.slicer_id != normalized_slicer
        or profile.nozzle_size != normalized_nozzle
    ):
        raise MachineRegistrySelectionError(
            "Machine registry device profile does not match requested slicer/nozzle: "
            f"{device_profile_id} != {normalized_slicer}/{normalized_nozzle}"
        )

    normalized_printer_id = normalize_printer_profile_id(str(printer_id or ""))
    requested_printer = PRINTER_PROFILES.get(normalized_printer_id)
    if requested_printer is not None:
        printer_matches = (
            profile.display_name.casefold()
            == requested_printer.display_name.casefold()
            and profile.brand.casefold() == requested_printer.brand.casefold()
        )
    else:
        registry_printer_ids = {
            _registry_printer_slug(profile.display_name),
            _registry_printer_slug(f"{profile.brand}-{profile.display_name}"),
            profile.machine_profile_id.casefold(),
        }
        printer_matches = normalized_printer_id in registry_printer_ids
    if not printer_matches:
        raise MachineRegistrySelectionError(
            "Machine registry device profile does not match requested printer: "
            f"{device_profile_id} != {printer_id}"
        )

    plate = None
    selected_plate_id = str(build_plate_id or "").strip()
    if selected_plate_id:
        try:
            plate = registry.resolve_build_plate(device_profile_id, selected_plate_id)
        except KeyError as exc:
            raise MachineRegistrySelectionError(str(exc).strip("'")) from exc
    return profile, plate


def _require_mapping(value: Any, *, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"Machine registry {label} must be an object")
    return value


def load_machine_registry(path: str | Path) -> MachineRegistry:
    """Load registry entries and current native Prusa devices from FatCat.

    读取已有机器目录，并从 FatCat 公共目录加入当前 Prusa 设备。

    Args:
        path: Path to ``machine_registry/registry.json``.

    Returns:
        MachineRegistry: Indexed registry keyed by ``device_profile_id``.
    """
    registry_path = Path(path)
    data = _require_mapping(json.loads(registry_path.read_text(encoding="utf-8")), label="root")
    devices: dict[str, DeviceProfile] = {}
    build_plates_by_device_id: dict[str, dict[str, BuildPlateProfile]] = {}

    for slicer_index, slicer_value in enumerate(data.get("slicers", [])):
        slicer = _require_mapping(slicer_value, label=f"slicers[{slicer_index}]")
        slicer_id = str(slicer["slicer_id"])
        slicer_build_plates: dict[str, BuildPlateProfile] = {}
        for plate_index, plate_value in enumerate(slicer.get("build_plates", [])):
            plate = _require_mapping(
                plate_value,
                label=f"slicers[{slicer_index}].build_plates[{plate_index}]",
            )
            build_plate = BuildPlateProfile(
                id=str(plate["id"]),
                display_name=str(plate["display_name"]),
                display_name_zh=str(
                    plate.get("display_name_zh") or plate["display_name"]
                ),
                image=str(plate["image"]),
                source_path=str(plate["source_path"]),
                source_version=str(plate["source_version"]),
                revision=str(plate["revision"]),
            )
            if build_plate.id in slicer_build_plates:
                raise ValueError(
                    "Duplicate machine registry build plate: "
                    f"{slicer_id}:{build_plate.id}"
                )
            slicer_build_plates[build_plate.id] = build_plate
        for machine_index, machine_value in enumerate(slicer.get("machines", [])):
            machine = _require_mapping(machine_value, label=f"machines[{machine_index}]")
            supported_plate_ids = tuple(
                str(value) for value in machine.get("supported_build_plate_ids", [])
            )
            for build_plate_id in supported_plate_ids:
                if build_plate_id not in slicer_build_plates:
                    raise ValueError(
                        "Unknown machine registry build plate: "
                        f"{slicer_id}:{build_plate_id}"
                    )
            default_build_plate_id = str(
                machine.get("default_build_plate_id") or ""
            )
            if (
                default_build_plate_id
                and default_build_plate_id not in supported_plate_ids
            ):
                raise ValueError(
                    "Machine registry default build plate is not supported: "
                    f"{machine.get('machine_profile_id')}:{default_build_plate_id}"
                )
            machine_build_plates = tuple(
                slicer_build_plates[build_plate_id]
                for build_plate_id in supported_plate_ids
            )
            for nozzle_index, nozzle_value in enumerate(machine.get("nozzles", [])):
                nozzle = _require_mapping(nozzle_value, label=f"nozzles[{nozzle_index}]")
                device = DeviceProfile(
                    device_profile_id=str(nozzle["device_profile_id"]),
                    machine_profile_id=str(machine["machine_profile_id"]),
                    slicer_id=slicer_id,
                    slicer_display_name=str(slicer["display_name"]),
                    source_version=str(slicer["source_version"]),
                    display_name=str(machine["display_name"]),
                    brand=str(machine["brand"]),
                    vendor_key=str(machine["vendor_key"]),
                    bed_width=int(machine["bed_width"]),
                    bed_depth=int(machine["bed_depth"]),
                    bed_height=int(machine["bed_height"]),
                    thumbnail=str(machine.get("thumbnail", "")),
                    bed_model=str(machine.get("bed_model", "")),
                    nozzle_size=str(nozzle["nozzle_size"]),
                    source_profile_name=str(nozzle["source_profile_name"]),
                    revision=str(nozzle["revision"]),
                    supported=bool(nozzle.get("supported", True)),
                    build_plates=machine_build_plates,
                    default_build_plate_id=default_build_plate_id,
                )
                if device.device_profile_id in devices:
                    raise ValueError(
                        "Duplicate machine registry device profile: "
                        f"{device.device_profile_id}"
                    )
                devices[device.device_profile_id] = device
                build_plates_by_device_id[device.device_profile_id] = {
                    plate.id: plate for plate in machine_build_plates
                }

    _add_prusa_devices(devices, build_plates_by_device_id, registry_path.parent)
    return MachineRegistry(
        schema_version=int(data["schema_version"]),
        generated_at=str(data["generated_at"]),
        devices_by_id=devices,
        build_plates_by_device_id=build_plates_by_device_id,
    )


def _add_prusa_devices(
    devices: dict[str, DeviceProfile],
    build_plates: dict[str, dict[str, BuildPlateProfile]],
    registry_root: Path,
) -> None:
    from utils.fatcat_metadata import native_project_source_catalog

    catalog = native_project_source_catalog("PrusaSlicer")
    version = str(catalog["application_version"])
    asset_index = registry_root / "slicers" / "PrusaSlicer" / version / "picker-assets.json"
    thumbnails = (
        json.loads(asset_index.read_text(encoding="utf-8"))["thumbnails"]
        if asset_index.is_file() else {}
    )
    for source in catalog["sources"]:
        hardware = source["hardware_settings"]
        bed = hardware["bed"]
        sheet = hardware["sheet"]
        plate_id = "prusa-sheet:" + str(sheet["type"])
        plate = BuildPlateProfile(
            id=plate_id, display_name=str(sheet["name"]),
            display_name_zh=str(sheet["name"]), image="",
            source_path="", source_version=version, revision=version,
        )
        machine_id = str(source["machine_uid"]).replace(":", "-")
        nozzle = str(source["nozzle_uid"]).removeprefix("nozzle:").removesuffix("mm")
        device_id = f"PrusaSlicer:{machine_id}:{nozzle}"
        device = DeviceProfile(
            device_profile_id=device_id, machine_profile_id=machine_id,
            slicer_id="PrusaSlicer", slicer_display_name=f"PrusaSlicer {version}",
            source_version=version, display_name=str(source["display_name"]),
            brand="Prusa", vendor_key="PrusaResearch", bed_width=int(bed["width"]),
            bed_depth=int(bed["height"]), bed_height=int(bed["max_print_height"]),
            thumbnail=str(thumbnails.get(source["machine_uid"], "")),
            bed_model="", nozzle_size=nozzle,
            source_profile_name=str(source["source_machine_profile_name"]),
            revision=version, supported=True,
            build_plates=(plate,), default_build_plate_id=plate_id,
        )
        devices[device_id] = device
        build_plates[device_id] = {plate_id: plate}
