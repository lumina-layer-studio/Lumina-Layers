"""Lumina Studio API — Router re-exports.
Lumina Studio API — 路由模块的统一导出。

Uses PEP 562 lazy module attribute loading so importing one lightweight router
(e.g. ``api.routers.library`` or ``api.routers.slicer``) does not eagerly load
unrelated native extensions from every other domain router.
"""

from __future__ import annotations

import importlib
from typing import Any

_ROUTER_MAP: dict[str, str] = {
    "calibration_router": "api.routers.calibration",
    "converter_router": "api.routers.converter",
    "extractor_router": "api.routers.extractor",
    "feedback_router": "api.routers.feedback",
    "five_color_router": "api.routers.five_color",
    "health_router": "api.routers.health",
    "library_router": "api.routers.library",
    "lut_router": "api.routers.lut",
    "lut_registry_router": "api.routers.lut_registry",
    "material_registry_router": "api.routers.material_registry",
    "material_sync_router": "api.routers.material_sync",
    "resources_router": "api.routers.resources",
    "contributions_router": "api.routers.contributions",
    "resource_activity_router": "api.routers.resource_activity",
    "session_router": "api.routers.session",
    "slicer_router": "api.routers.slicer",
    "single_stage_router": "api.routers.single_stage",
    "system_router": "api.routers.system",
    "vectorizer_router": "api.routers.vectorizer",
    "workshop_router": "api.routers.workshop",
    "workshop_backend_router": "api.routers.workshop_backend",
}

__all__ = list(_ROUTER_MAP.keys())


def __getattr__(name: str) -> Any:
    module_name = _ROUTER_MAP.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(module_name)
    router = getattr(module, "router")
    globals()[name] = router
    return router
