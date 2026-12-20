import type { ColorReplacementItem, LutColorEntry, PaletteEntry } from "../../api/types";
import { normalizeCoatingHeightMm } from "../../constants/coating";
import { svgHoleCompensationOptions } from "../../constants/svgHoleCompensation";
import { computeAutoHeightMap, reliefHeightKey, toAbsoluteReliefHeightMap } from "../../utils/colorUtils";
import { ensureWorkshopV3Bootstrapped } from "../../workshop/v3/bootstrap";
import {
  buildWorkflowSnapshotFromConverter,
  generateActiveFormPlan,
  resolveConverterWorkflowRevision,
} from "../../workshop/v3/workflowBridge";
import type { SettingsState } from "../settingsStore";
import { newestEditorContentRevision } from "./editorRevision";
import { externalSpoolMaterial, scopedNativeFilamentProfiles } from "./nativeMaterialSelection";
import {
  buildConversionSourceParams,
  effectiveCoatingEnabled,
  extendOutlineThroughBacking,
  clampAbsoluteReliefHeightMap,
  resolveEffectiveConverterSpec,
  type EffectiveConverterSpec,
  getMaterialArchiveReliefMinimumExtraHeight,
  resolveColorMatchingWeights,
} from "./sources";
import type { ConverterState } from "./types";

type SourceParams = NonNullable<ReturnType<typeof buildConversionSourceParams>>;

function buildConversionInputParams(
  state: ConverterState,
  spec: EffectiveConverterSpec,
) {
  return {
    ...spec.source,
    color_layers: spec.colorLayers,
    layer_height_mm: spec.layerHeight,
    target_width_mm: state.target_width_mm,
    color_mode: spec.colorMode,
    modeling_mode: state.modeling_mode,
    quantize_colors: state.quantize_colors,
    high_precision_3d_preview: state.high_precision_3d_preview,
    enable_cleanup: state.enable_cleanup,
    enable_outline: state.enable_outline,
    outline_width: state.outline_width,
    outline_through_backing: extendOutlineThroughBacking(state),
    enable_inner_outline: state.enable_inner_outline,
    inner_outline_width: state.inner_outline_width,
    svg_pixels_per_mm: spec.settings.svgPixelsPerMm,
    ...svgHoleCompensationOptions(state),
    ...resolveColorMatchingWeights(state),
    use_lut_constrained: state.use_lut_constrained,
    auto_dynamic_range: state.auto_dynamic_range,
  };
}

function buildOutputParams(
  state: ConverterState,
  spec: EffectiveConverterSpec,
) {
  const settings = spec.settings;
  const spool = externalSpoolMaterial(state, settings);
  return {
    spacer_thick: spec.spacerThickness,
    backing_infill_density_percent: spec.backingDensity,
    structure_mode: spec.structure,
    face_orientation: state.modelSurfaceEnabled ? "down" as const : state.face_orientation,
    separate_backing: state.separate_backing,
    backing_output: spec.separateProject ? "separate_project" as const : "same_project" as const,
    enable_relief: spec.relief,
    enable_coating: effectiveCoatingEnabled(state),
    coating_height_mm: normalizeCoatingHeightMm(state.coating_height_mm),
    printer_id: settings.printerModel,
    slicer: settings.slicerSoftware,
    nozzle_size: settings.nozzleSize,
    device_profile_id: settings.deviceProfileId,
    build_plate_id: settings.buildPlateId,
    custom_3mf_template_id: settings.custom3mfTemplateId,
    native_filament_profiles: scopedNativeFilamentProfiles(state, settings),
    ...(spool ? { external_spool_material: spool } : {}),
    enable_base_layer_height_modifier:
      settings.enableBaseLayerHeightModifier,
    enable_wipe_tower_auto_placement:
      settings.enableWipeTowerAutoPlacement,
  };
}

function buildSurfaceParams(state: ConverterState) {
  return state.modelSurfaceEnabled &&
    state.modelSurfaceModelFileId &&
    state.modelSurfaceSelection &&
    state.modelSurfaceFootprint
    ? {
      surface_model_file_id: state.modelSurfaceModelFileId,
      surface_selection_json: JSON.stringify(state.modelSurfaceSelection),
      surface_footprint_json: JSON.stringify(state.modelSurfaceFootprint),
      surface_placement_json: JSON.stringify(state.modelSurfacePlacement),
      surface_model_transform_json: JSON.stringify({
        rotation_deg: {
          x: state.modelSurfaceModelRotation.x_deg,
          y: state.modelSurfaceModelRotation.y_deg,
          z: state.modelSurfaceModelRotation.z_deg,
        },
      }),
    }
    : {};
}

function buildReliefParams(state: ConverterState, spec: EffectiveConverterSpec) {
  const reliefMinimumTotalHeight = spec.reliefMinimum;
  const reliefHeightmapMaxHeight = spec.relief
    ? Math.max(
      spec.reliefBaseThickness + state.heightmap_max_height,
      reliefMinimumTotalHeight,
    )
    : state.heightmap_max_height;
  const reliefColorHeightMap =
    spec.relief && state.autoHeightMode !== "use-heightmap"
      ? clampAbsoluteReliefHeightMap(
        toAbsoluteReliefHeightMap(
          state.color_height_map,
          spec.reliefBaseThickness,
        ),
        reliefMinimumTotalHeight,
      )
      : spec.relief
        ? clampAbsoluteReliefHeightMap(
          state.color_height_map,
          reliefMinimumTotalHeight,
        )
        : undefined;
  return {
    height_mode: spec.relief ? (state.autoHeightMode === "use-heightmap" ? "heightmap" : "color") : undefined,
    color_height_map: reliefColorHeightMap,
    heightmap_max_height: reliefHeightmapMaxHeight,
  } as const;
}

export function buildPreviewParams(
  state: ConverterState,
  settings: SettingsState,
  sourceParams: SourceParams,
  previewReplacementRegions: ColorReplacementItem[],
) {
  const spec = resolveEffectiveConverterSpec(state, settings, sourceParams);
  const shouldReplayGlobalReplacements = previewReplacementRegions.length > 0;
  return {
    ...buildConversionInputParams(state, spec),
    enable_smooth_vector_preview:
      spec.settings.enableSmoothVectorPreview,
    is_dark: spec.settings.theme === "dark",
    large_format_enabled: state.largeFormatEnabled,
    ...(shouldReplayGlobalReplacements
      ? { replacement_regions: previewReplacementRegions }
      : {}),
    ...buildSurfaceParams(state),
  };
}

export async function buildPreviewParamsWithWorkshopForm(
  state: ConverterState,
  settings: SettingsState,
  sourceParams: SourceParams,
  previewReplacementRegions: ColorReplacementItem[],
  signal?: AbortSignal,
  getCurrentState?: () => ConverterState,
) {
  const basePreviewParams = buildPreviewParams(
    state,
    settings,
    sourceParams,
    previewReplacementRegions,
  );
  if (!state.workshopForm) {
    return basePreviewParams;
  }
  await ensureWorkshopV3Bootstrapped();
  const revision = resolveConverterWorkflowRevision(state);
  const formSnapshot = buildWorkflowSnapshotFromConverter(
    {
      imageFile: state.imageFile,
      target_width_mm: state.target_width_mm,
      target_height_mm: state.aspectRatio
        ? state.target_width_mm / state.aspectRatio
        : state.target_width_mm,
      face_orientation: state.face_orientation === "up" ? "up" : "down",
      layer_height_mm: state.layer_height_mm ?? 0.08,
      workshopForm: state.workshopForm,
      palette: (state.palette ?? []).map((entry, idx) => ({
        hex: entry.matched_hex || entry.quantized_hex || "",
        name: `Slot ${idx + 1}`,
      })),
    },
    revision,
  );
  const plan = await generateActiveFormPlan(
    formSnapshot,
    signal ?? new AbortController().signal,
    {
      getCurrentRevision: () =>
        resolveConverterWorkflowRevision(getCurrentState ? getCurrentState() : state),
    },
  );
  if (!plan) {
    return basePreviewParams;
  }
  return {
    ...basePreviewParams,
    workshop_form_plan: plan as unknown as Record<string, unknown>,
  };
}

export function buildGenerateParams(
  state: ConverterState,
  settings: SettingsState,
  sourceParams: SourceParams,
  mergedReplacements: ColorReplacementItem[] | undefined,
  confirmedEditorContentRevision: number | undefined,
) {
  const spec = resolveEffectiveConverterSpec(state, settings, sourceParams);
  const input = buildConversionInputParams(state, spec);
  return {
    ...input,
    ...buildOutputParams(state, spec),
    ...buildReliefParams(state, spec),
    is_dark: spec.settings.theme === "dark",
    add_loop: state.add_loop && !state.largeFormatEnabled,
    loop_width: state.loop_width,
    loop_length: state.loop_length,
    loop_hole: state.loop_hole,
    loop_angle: state.loop_angle,
    loop_offset_x: state.loop_offset_x,
    loop_offset_y: state.loop_offset_y,
    loop_position_preset: state.loop_position_preset,
    enable_cloisonne: state.enable_cloisonne,
    cloisonne_wire_source: state.cloisonne_wire_source,
      ...(state.cloisonne_wire_source === "custom" && { cloisonne_wire_map_invert: state.cloisonne_wire_map_invert }),
    cloisonne_fill_mode: state.cloisonne_fill_mode,
    cloisonne_enamel_mode: state.cloisonne_enamel_mode,
    cloisonne_wire_profile: state.cloisonne_wire_profile,
    wire_width_mm: state.wire_width_mm,
    wire_height_mm: state.wire_height_mm,
    enable_fridge_magnet: state.enable_fridge_magnet,
    fridge_magnets:
      state.enable_fridge_magnet && state.fridge_magnets.length > 0
        ? state.fridge_magnets
        : undefined,
    replacement_regions:
      mergedReplacements && mergedReplacements.length > 0
        ? mergedReplacements
        : undefined,
    recipe_overrides:
      state.recipe_overrides.length > 0
        ? state.recipe_overrides
        : undefined,
    free_color_set:
      state.free_color_set.size > 0
        ? Array.from(state.free_color_set).map((h) => `#${h}`)
        : undefined,
    use_cached_matched_rgb: state.regionReplacementCount > 0,
    editor_content_revision: newestEditorContentRevision(
      state.selectionDocument?.editor_content_revision,
      confirmedEditorContentRevision,
    ),
    selection_revision:
      state.selectionDocument?.selection_revision ?? undefined,
    ...buildSurfaceParams(state),
  } as const;
}

export function buildBatchParams(
  state: ConverterState,
  settings: SettingsState,
  sourceParams: SourceParams,
) {
  const spec = resolveEffectiveConverterSpec({ ...state, batchMode: true }, settings, sourceParams);
  const relief = buildReliefParams(state, spec);
  return {
    ...buildConversionInputParams(state, spec),
    ...buildOutputParams(state, spec),
    ...(state.enable_cloisonne && {
      enable_cloisonne: true,
      cloisonne_wire_width_mm: state.wire_width_mm,
      cloisonne_wire_height_mm: state.wire_height_mm,
      cloisonne_wire_source: state.cloisonne_wire_source,
      ...(state.cloisonne_wire_source === "custom" && { cloisonne_wire_map_invert: state.cloisonne_wire_map_invert }),
      cloisonne_fill_mode: state.cloisonne_fill_mode,
      cloisonne_enamel_mode: state.cloisonne_enamel_mode,
      cloisonne_wire_profile: state.cloisonne_wire_profile,
    }),
    ...(spec.relief
      ? {
        height_mode: "color",
        color_height_map: relief.color_height_map,
        heightmap_max_height: relief.heightmap_max_height,
      }
      : {}),
  };
}

export function buildMissingAutoReliefHeightMap(
  state: Pick<
    ConverterState,
    | "enable_relief"
    | "autoHeightMode"
    | "color_height_map" | "manualColorHeights" | "colorRemapMap"
    | "source_version" | "materialLayerHeightMm" | "materialLayerCount"
    | "materialDynamicLayerCountEnabled" | "materialMaxLayerCount" | "spacer_thick"
    | "heightmap_max_height" | "recipe_overrides"
    | "palette"
    | "lutColors"
  >,
  paletteOverride?: PaletteEntry[],
): Record<string, number> | null {
  if (!state.enable_relief) return null;
  if (state.autoHeightMode === "use-heightmap") return null;
  const palette =
    paletteOverride ??
    (state.palette.length > 0
      ? state.palette
      : state.lutColors.map((color: LutColorEntry) => {
        const hex = color.hex.replace(/^#/, "").toLowerCase();
        return {
          quantized_hex: hex,
          matched_hex: hex,
          pixel_count: 0,
          percentage: 0,
        };
      }));
  const manual = state.manualColorHeights ?? state.color_height_map;
  if (palette.length === 0 && !Object.keys(manual).length) return null;
  const minimum = getMaterialArchiveReliefMinimumExtraHeight(state);
  const heights = computeAutoHeightMap(
    palette,
    state.autoHeightMode,
    state.heightmap_max_height,
    minimum,
    state.colorRemapMap,
  );
  for (const [key, value] of Object.entries(manual)) {
    const identity = reliefHeightKey(key);
    if (palette.length === 0 || Object.hasOwn(heights, identity)) {
      heights[identity] = Math.max(minimum, Math.min(state.heightmap_max_height, value));
    }
  }
  return heights;
}
