"""Converter router package."""

from fastapi import APIRouter

from .preview import router as preview_router
from .generate import router as generate_router
from .gradient_groups import router as gradient_groups_router
from .puzzle import router as puzzle_router
from .replace import router as replace_router
from .relief import router as relief_router
from .similar_recipes import router as similar_recipes_router
from .cleanup import router as cleanup_router
from .color_card import router as color_card_router
from .model_surface import router as model_surface_router
from .export_materials import router as export_materials_router
from .stack_result import router as stack_result_router

router = APIRouter(prefix="/api/convert", tags=["Converter"])
router.include_router(preview_router)
router.include_router(generate_router)
router.include_router(gradient_groups_router)
router.include_router(puzzle_router)
router.include_router(replace_router)
router.include_router(relief_router)
router.include_router(similar_recipes_router)
router.include_router(cleanup_router)
router.include_router(color_card_router)
router.include_router(model_surface_router)
router.include_router(export_materials_router)
router.include_router(stack_result_router)

__all__ = ["router"]
