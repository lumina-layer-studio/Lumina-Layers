"""Caller-owned project facts and the legacy FatCat assembly compatibility bridge."""

from __future__ import annotations

from datetime import date, datetime, timezone
import math
from pathlib import Path
from typing import Any, Mapping
import xml.etree.ElementTree as ET


def complete_native_metadata(
    description: dict[str, Any], request: Mapping[str, Any], resources: Mapping[str, bytes],
    *, output_path: str, metadata_date: date | None = None, title: str | None = None,
) -> None:
    """Complete Bambu-family package facts before the native builder writes once.

    FatCat owns dialect XML. Preserve any native assemble element byte for byte;
    only 0.1.11's missing single-assembly element needs the compatibility bridge.
    Resource paths come from the actual composed parts, never assumed filenames.
    Prusa has no model_settings config or these thumbnail resources.
    """
    parts = description.get("parts", [])
    model_settings = next((part for part in parts if part.get("role") == "model_settings"
                           and part.get("path") == "Metadata/model_settings.config"), None)
    if model_settings is None:
        return

    root = ET.fromstring(model_settings["content"])
    if root.find("assemble") is None and "assembly_id" in request:
        missing = [name for name in ("transform", "offset_mm") if name not in request]
        if missing:
            raise ValueError(f"Assembly request is missing {', '.join(missing)}")
        transform = request["transform"]
        offset = request["offset_mm"]
        if len(transform) != 12 or len(offset) != 3 or not all(
            math.isfinite(float(value)) for value in (*transform, *offset)
        ):
            raise ValueError("Assembly requires a finite 12-value transform and 3-value offset")
        assemble = ET.SubElement(root, "assemble")
        ET.SubElement(assemble, "assemble_item", {
            "object_id": str(request["assembly_id"]),
            "instance_id": str(request.get("instance_id", "0")),
            "transform": " ".join(format(float(v), ".17g") for v in transform),
            "offset": " ".join(format(float(v), ".17g") for v in offset),
        })
        model_settings["content"] = ET.tostring(root, encoding="unicode", xml_declaration=True)

    day = (metadata_date or datetime.now(timezone.utc).date()).isoformat()
    facts = {"CreationDate": day, "ModificationDate": day,
             "Title": title if title is not None else Path(output_path).stem}
    for role, name in (("thumbnail_middle", "Thumbnail_Middle"), ("thumbnail_small", "Thumbnail_Small")):
        resource = next((part for part in parts if part.get("resource_role") == role), None)
        if resource is not None and role in resources:
            facts[name] = "/" + resource["path"].lstrip("/")
    metadata = description["root_model"].setdefault("metadata", [])
    # Replace caller-owned facts while retaining all dialect and provenance data.
    names = set(facts) | {"Thumbnail_Middle", "Thumbnail_Small"}
    metadata[:] = [entry for entry in metadata if entry["name"] not in names]
    metadata.extend({"name": name, "value": value} for name, value in facts.items())
