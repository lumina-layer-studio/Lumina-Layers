import { PLATE_PREVIEW_TOKENS } from "../theme/uiTokens";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useStore } from "zustand";
import { fetchRegionRecipe } from "../api/converter";
import { listGradientCardMaterials } from "../api/extractor";
import {
  ColorMode,
  type DynamicMaterialRecipe,
  type RecipeOverrideItem,
  type RegionRecipeEntry,
  type SavedMaterialLibraryItem,
} from "../api/types";
import Button from "../components/ui/Button";
import CustomRecipeDialog from "../components/ui/CustomRecipeDialog";
import { useI18n } from "../i18n/context";
import {
  buildPhysicalStackPlan,
  formatPhysicalMm,
  formatPhysicalZRange,
  normalizeRecipeToTopToBottom,
  resolveEffectivePhysicalFace,
  serializePreviewArtifactOwnerKey,
  type PhysicalStackSlice,
} from "../plate/physicalStackPlan";
import { getProjectWorkspace } from "../plate/workspace";
import { useConverterStore } from "../stores/converter";
import { inferDefaultMaterialBackingDirName } from "../stores/converter/sources";
import PlateZPlanSection from "./PlateZPlanSection";

type StackSourceKind = "override" | "material" | "lut" | "unavailable";

interface ResolvedChannelVisual {
  name: string;
  hex: string | null;
}

const DEFAULT_FALLBACK_SWATCH = PLATE_PREVIEW_TOKENS.unknownMaterialSwatch;

function normalizeHex6(value: string | null | undefined): string | null {
  if (!value) return null;
  const cleaned = value.replace(/^#/, "").trim().toLowerCase();
  if (/^[0-9a-f]{6}$/.test(cleaned)) {
    return cleaned;
  }
  if (/^[0-9a-f]{3}$/.test(cleaned)) {
    return `${cleaned[0]}${cleaned[0]}${cleaned[1]}${cleaned[1]}${cleaned[2]}${cleaned[2]}`;
  }
  return null;
}

function normalizeHexWithHash(value: string | null | undefined): string | null {
  const hex6 = normalizeHex6(value);
  return hex6 ? `#${hex6.toUpperCase()}` : null;
}

function rgbTupleToHex6(rgb: readonly number[] | undefined): string | null {
  if (!rgb || rgb.length < 3) return null;
  const channels = rgb.slice(0, 3);
  if (channels.some((c) => typeof c !== "number" || !Number.isFinite(c))) {
    return null;
  }
  return channels
    .map((c) => Math.max(0, Math.min(255, Math.round(c))).toString(16).padStart(2, "0"))
    .join("")
    .toLowerCase();
}

function basenameFromDir(dirName: string): string {
  const normalized = dirName.replace(/\\/g, "/");
  return normalized.split("/").filter(Boolean).pop() ?? dirName;
}

function matchDynamicRecipe(
  recipes: DynamicMaterialRecipe[],
  candidates: Array<string | null>,
): DynamicMaterialRecipe | null {
  const hexSet = new Set(
    candidates.map((c) => normalizeHex6(c)).filter((c): c is string => c !== null),
  );
  if (hexSet.size === 0 || recipes.length === 0) return null;
  for (const recipe of recipes) {
    const targetHex = rgbTupleToHex6(recipe.target_srgb);
    if (targetHex && hexSet.has(targetHex)) {
      return recipe;
    }
  }
  for (const recipe of recipes) {
    const matchedHex = rgbTupleToHex6(recipe.matched_srgb);
    if (matchedHex && hexSet.has(matchedHex)) {
      return recipe;
    }
  }
  return null;
}

function extractOverrideRecipeTopToBottom(override: RecipeOverrideItem): {
  printRecipeTopToBottom: number[];
  actualLayerCount: number;
  rawLayerOrder: string;
} {
  if (
    override.print_recipe_top_to_bottom &&
    override.print_recipe_top_to_bottom.length > 0
  ) {
    const printRecipe = [...override.print_recipe_top_to_bottom];
    const actualCount =
      typeof override.actual_layer_count === "number" && override.actual_layer_count > 0
        ? Math.min(printRecipe.length, override.actual_layer_count)
        : override.actual_recipe_top_to_bottom && override.actual_recipe_top_to_bottom.length > 0
          ? Math.min(printRecipe.length, override.actual_recipe_top_to_bottom.length)
          : printRecipe.length;
    return {
      printRecipeTopToBottom: printRecipe,
      actualLayerCount: actualCount,
      rawLayerOrder: "Top2Bottom",
    };
  }
  if (override.recipe.length > 0) {
    const rawLayerOrder = override.layer_order || "Top2Bottom";
    const normalized = normalizeRecipeToTopToBottom(override.recipe, rawLayerOrder);
    return {
      printRecipeTopToBottom: normalized,
      actualLayerCount: normalized.length,
      rawLayerOrder,
    };
  }
  if (
    override.actual_recipe_top_to_bottom &&
    override.actual_recipe_top_to_bottom.length > 0
  ) {
    const actual = [...override.actual_recipe_top_to_bottom];
    return {
      printRecipeTopToBottom: actual,
      actualLayerCount: actual.length,
      rawLayerOrder: "Top2Bottom",
    };
  }
  return {
    printRecipeTopToBottom: [],
    actualLayerCount: 0,
    rawLayerOrder: override.layer_order || "Top2Bottom",
  };
}

/**
 * Right-inspector "堆叠" tab: inspects and manages the complete physical Z
 * material layer sequence for the active region/color selection, aligned with
 * Plate Z Plan, /layer-images, and exported 3MF slices.
 */
export default function ObjectStackTab({
  hidePlateZPlan = false,
}: {
  hidePlateZPlan?: boolean;
} = {}) {
  const { t, lang } = useI18n();
  const tt = useCallback(
    (key: string, zhFallback: string, enFallback?: string): string => {
      const translated = t(key);
      if (translated !== key) return translated;
      return lang === "en" ? (enFallback ?? zhFallback) : zhFallback;
    },
    [lang, t],
  );

  const workspace = getProjectWorkspace();
  const projectId = useStore(workspace.project, (state) => state.document.id);
  const projectEpoch = useStore(workspace.project, (state) => state.projectEpoch);
  const projectObjects = useStore(workspace.project, (state) => state.document.objects);
  const selectedObjectId = useStore(workspace.project, (state) => state.selectedObjectId);
  const plateZBoundariesUm = useStore(
    workspace.project,
    (state) => state.document.plate.zBoundariesUm,
  );
  const plateMaterialSlots = useStore(
    workspace.project,
    (state) => state.document.plate.materialSlots,
  );

  const activeObject = useMemo(
    () => projectObjects.find((obj) => obj.id === selectedObjectId) ?? null,
    [projectObjects, selectedObjectId],
  );
  const workingImageRevision = activeObject?.workingImage.revision ?? null;

  const imageFile = useConverterStore((s) => s.imageFile);
  const sessionId = useConverterStore((s) => s.sessionId);
  const selectedColor = useConverterStore((s) => s.selectedColor);
  const selectedColors = useConverterStore((s) => s.selectedColors);
  const regionData = useConverterStore((s) => s.regionData);
  const selectedRegions = useConverterStore((s) => s.selectedRegions);
  const selectionDocument = useConverterStore((s) => s.selectionDocument);
  const palette = useConverterStore((s) => s.palette);
  const recipeOverrides = useConverterStore((s) => s.recipe_overrides);
  const materialDynamicRecipes = useConverterStore((s) => s.materialDynamicRecipes);
  const selectedLutInfo = useConverterStore((s) => s.selectedLutInfo);
  const sourceVersion = useConverterStore((s) => s.source_version);
  const colorMode = useConverterStore((s) => s.color_mode);
  const structureMode = useConverterStore((s) => s.structure_mode);
  const enableRelief = useConverterStore((s) => s.enable_relief);
  const enableCloisonne = useConverterStore((s) => s.enable_cloisonne);
  const colorLayers = useConverterStore((s) => s.color_layers);
  const layerHeightMm = useConverterStore((s) => s.layer_height_mm);
  const spacerThick = useConverterStore((s) => s.spacer_thick);
  const modelingMode = useConverterStore((s) => s.modeling_mode);
  const materialLayerCount = useConverterStore((s) => s.materialLayerCount);
  const materialLayerHeightMm = useConverterStore((s) => s.materialLayerHeightMm);
  const materialDynamicLayerCountEnabled = useConverterStore(
    (s) => s.materialDynamicLayerCountEnabled,
  );
  const materialMinLayerCount = useConverterStore((s) => s.materialMinLayerCount);
  const materialMaxLayerCount = useConverterStore((s) => s.materialMaxLayerCount);
  const materialBackingMaterialDirName = useConverterStore(
    (s) => s.materialBackingMaterialDirName,
  );
  const selectedMaterialDirNames = useConverterStore(
    (s) => s.selectedMaterialDirNames,
  );
  const replacePreviewLoading = useConverterStore((s) => s.replacePreviewLoading);
  const converterError = useConverterStore((s) => s.error);
  const previewBaseImageUrl = useConverterStore((s) => s.previewBaseImageUrl);
  const previewImageUrl = useConverterStore((s) => s.previewImageUrl);
  const regionReplacementCount = useConverterStore((s) => s.regionReplacementCount);
  const clearRecipeOverrides = useConverterStore((s) => s.clearRecipeOverrides);

  const [recipeDialogOpen, setRecipeDialogOpen] = useState(false);
  const [fetchedEntry, setFetchedEntry] = useState<RegionRecipeEntry | null>(null);
  const [fetchedForKey, setFetchedForKey] = useState<string | null>(null);
  const [fetchLoading, setFetchLoading] = useState(false);
  const [fetchError, setFetchError] = useState<string | null>(null);
  const [retryToken, setRetryToken] = useState(0);
  const [materialLibrary, setMaterialLibrary] = useState<SavedMaterialLibraryItem[]>([]);
  const fetchSeqRef = useRef(0);

  const noActiveObjectInProject =
    projectObjects.length > 0 && selectedObjectId === null && imageFile === null;

  const effectiveFace = useMemo(
    () =>
      resolveEffectivePhysicalFace({
        sourceVersion,
        colorMode,
        structureMode,
        enableRelief,
        enableCloisonne,
      }),
    [colorMode, enableCloisonne, enableRelief, sourceVersion, structureMode],
  );

  // Immediately clear transient recipe dialog and sampled cache on object,
  // project, working-image, or session transitions so stale data never leaks.
  const objectIdentityKey = `${projectId}|${projectEpoch}|${selectedObjectId ?? ""}|${workingImageRevision ?? ""}|${sessionId ?? ""}`;
  useEffect(() => {
    fetchSeqRef.current += 1;
    setRecipeDialogOpen(false);
    setFetchedEntry(null);
    setFetchedForKey(null);
    setFetchError(null);
    setFetchLoading(false);
  }, [objectIdentityKey]);

  const selectedColorList = useMemo(
    () => Array.from(selectedColors),
    [selectedColors],
  );

  const hasSelection =
    !noActiveObjectInProject &&
    (selectedColor !== null ||
      regionData !== null ||
      selectedRegions.length > 0 ||
      selectedColorList.length > 0 ||
      Boolean(selectionDocument && selectionDocument.selected_component_count > 0));

  useEffect(() => {
    if (!hasSelection) {
      setRecipeDialogOpen(false);
    }
  }, [hasSelection]);

  const activeRegionIds = useMemo(() => {
    if (
      selectionDocument &&
      selectionDocument.selected_component_count > 0 &&
      selectionDocument.region_ids.length > 0
    ) {
      return selectionDocument.region_ids.filter(Boolean);
    }
    if (selectedRegions.length > 0) {
      return selectedRegions.map((r) => r.regionId).filter(Boolean);
    }
    if (regionData?.regionId) {
      return [regionData.regionId];
    }
    if (selectedColorList.length > 0) {
      return selectedColorList
        .map((hex) => normalizeHex6(hex))
        .filter((hex): hex is string => hex !== null)
        .map((hex) => `__select_all_color__:${hex}`);
    }
    if (selectedColor) {
      const hex = normalizeHex6(selectedColor);
      return hex ? [`__select_all_color__:${hex}`] : [];
    }
    return [];
  }, [
    regionData?.regionId,
    selectedColor,
    selectedColorList,
    selectedRegions,
    selectionDocument,
  ]);

  const candidateOverrideIds = useMemo(() => {
    const ids = new Set<string>(activeRegionIds);
    if (selectedColor) {
      const hex = normalizeHex6(selectedColor);
      if (hex) ids.add(`__select_all_color__:${hex}`);
    }
    return Array.from(ids);
  }, [activeRegionIds, selectedColor]);

  const matchedOverrides = useMemo(
    () =>
      recipeOverrides.filter((item) =>
        candidateOverrideIds.includes(item.region_id),
      ),
    [candidateOverrideIds, recipeOverrides],
  );
  const primaryOverride = matchedOverrides[0] ?? null;

  const activeColorHex = useMemo(() => {
    if (selectedRegions.length > 0) {
      return normalizeHexWithHash(
        selectedRegions[selectedRegions.length - 1]?.colorHex,
      );
    }
    if (regionData?.colorHex) {
      return normalizeHexWithHash(regionData.colorHex);
    }
    if (selectionDocument && selectionDocument.selected_color_hexes.length > 0) {
      return normalizeHexWithHash(selectionDocument.selected_color_hexes[0]);
    }
    if (selectedColor) {
      return normalizeHexWithHash(selectedColor);
    }
    if (selectedColorList.length > 0) {
      return normalizeHexWithHash(selectedColorList[0]);
    }
    return null;
  }, [
    regionData?.colorHex,
    selectedColor,
    selectedColorList,
    selectedRegions,
    selectionDocument,
  ]);

  const paletteEntry = useMemo(() => {
    const active6 = normalizeHex6(activeColorHex);
    if (!active6) return null;
    return (
      palette.find(
        (entry) =>
          normalizeHex6(entry.matched_hex) === active6 ||
          normalizeHex6(entry.quantized_hex) === active6,
      ) ?? null
    );
  }, [activeColorHex, palette]);

  // Load material archive catalog metadata (friendly names & estimated RGB)
  // whenever operating in material-archive mode, regardless of any lingering
  // selectedLutInfo from an earlier LUT source.
  useEffect(() => {
    if (sourceVersion !== "material" || selectedMaterialDirNames.length === 0) {
      return;
    }
    let cancelled = false;
    Promise.resolve(listGradientCardMaterials())
      .then((res) => {
        if (!cancelled && Array.isArray(res?.materials)) {
          setMaterialLibrary(res.materials);
        }
      })
      .catch(() => {
        // Silent fallback: basename of selectedMaterialDirNames remains available.
      });
    return () => {
      cancelled = true;
    };
  }, [selectedMaterialDirNames, sourceVersion]);

  const materialLibraryByDir = useMemo(
    () => new Map(materialLibrary.map((item) => [item.directory_name, item])),
    [materialLibrary],
  );

  const layerImagesPaletteByChannel = useMemo(
    () => new Map<number, { name: string; hex: string | null }>(),
    [],
  );

  const globalLayerHeightMm = useMemo(() => {
    if (sourceVersion === "material") {
      return materialLayerHeightMm > 0 ? materialLayerHeightMm : 0.08;
    }
    return layerHeightMm ?? selectedLutInfo?.layer_height_mm ?? 0.08;
  }, [layerHeightMm, materialLayerHeightMm, selectedLutInfo?.layer_height_mm, sourceVersion]);

  const globalColorLayers = useMemo(() => {
    if (sourceVersion === "material") {
      return materialDynamicLayerCountEnabled
        ? materialMaxLayerCount
        : materialLayerCount;
    }
    return (
      colorLayers ??
      selectedLutInfo?.max_color_layers ??
      (colorMode === ColorMode.FIVE_COLOR_EXT ? 6 : 5)
    );
  }, [
    colorLayers,
    colorMode,
    materialDynamicLayerCountEnabled,
    materialLayerCount,
    materialMaxLayerCount,
    selectedLutInfo?.max_color_layers,
    sourceVersion,
  ]);

  const ownerKey = useMemo(
    () =>
      serializePreviewArtifactOwnerKey({
        projectId,
        projectEpoch,
        objectId: selectedObjectId,
        workingImageRevision,
        sessionId,
        editorContentRevision: selectionDocument?.editor_content_revision ?? null,
        contentRevision: selectionDocument?.content_revision ?? null,
        previewBaseImageUrl: previewBaseImageUrl ?? previewImageUrl,
        colorMode,
        structureMode,
        colorLayers: globalColorLayers,
        layerHeightMm: globalLayerHeightMm,
        backingThicknessMm: spacerThick,
        plateZBoundariesUm,
      }),
    [
      colorMode,
      globalColorLayers,
      globalLayerHeightMm,
      plateZBoundariesUm,
      previewBaseImageUrl,
      previewImageUrl,
      projectEpoch,
      projectId,
      selectedObjectId,
      selectionDocument?.content_revision,
      selectionDocument?.editor_content_revision,
      sessionId,
      spacerThick,
      structureMode,
      workingImageRevision,
    ],
  );

  const requestedLayerOrder =
    sourceVersion === "material"
      ? "Top2Bottom"
      : (selectedLutInfo?.layer_order ?? "Top2Bottom");
  const fetchKey =
    hasSelection && !primaryOverride && sessionId && ownerKey && activeRegionIds.length > 0
      ? `${ownerKey}|${activeRegionIds.join(",")}|${requestedLayerOrder}|${regionReplacementCount}|${retryToken}`
      : null;

  useEffect(() => {
    if (!fetchKey || !sessionId || activeRegionIds.length === 0) {
      setFetchLoading(false);
      setFetchError(null);
      return;
    }
    let cancelled = false;
    const seq = ++fetchSeqRef.current;
    setFetchLoading(true);
    setFetchError(null);
    Promise.resolve(
      fetchRegionRecipe({
        session_id: sessionId,
        region_ids: activeRegionIds,
        layer_order: requestedLayerOrder,
      }),
    )
      .then((response) => {
        if (cancelled || fetchSeqRef.current !== seq) return;
        const respSessionId = (response as { session_id?: string } | null)?.session_id;
        if (respSessionId && respSessionId !== sessionId) {
          return;
        }
        const first = response?.recipes?.[0] ?? null;
        setFetchedEntry(first);
        setFetchedForKey(fetchKey);
        setFetchLoading(false);
      })
      .catch((err: unknown) => {
        if (cancelled || fetchSeqRef.current !== seq) return;
        setFetchedEntry(null);
        setFetchedForKey(fetchKey);
        setFetchLoading(false);
        const msg = err instanceof Error && err.message ? err.message : null;
        setFetchError(msg);
      });
    return () => {
      cancelled = true;
    };
  }, [activeRegionIds, fetchKey, requestedLayerOrder, sessionId]);

  const effectiveFetchedEntry =
    fetchKey && fetchedForKey === fetchKey ? fetchedEntry : null;

  // Never fall back to historical/restored materialDynamicRecipes without an
  // active preview session or when layer counts diverge from current settings.
  const matchedDynamicRecipe = useMemo(() => {
    if (!sessionId || sourceVersion !== "material") return null;
    const matched = matchDynamicRecipe(materialDynamicRecipes, [
      paletteEntry?.quantized_hex ?? null,
      paletteEntry?.matched_hex ?? null,
      activeColorHex,
    ]);
    if (!matched) return null;
    const printDepth =
      matched.print_recipe_top_to_bottom.length ||
      matched.actual_recipe_top_to_bottom.length;
    if (printDepth > 0 && globalColorLayers > 0 && printDepth !== globalColorLayers) {
      return null;
    }
    return matched;
  }, [
    activeColorHex,
    globalColorLayers,
    materialDynamicRecipes,
    paletteEntry?.matched_hex,
    paletteEntry?.quantized_hex,
    sessionId,
    sourceVersion,
  ]);

  const globalLayerCountLabel = useMemo(() => {
    if (sourceVersion === "material" && materialDynamicLayerCountEnabled) {
      return `${materialMinLayerCount}–${materialMaxLayerCount} ${tt("stack_unit_layers", "层", "layers")}`;
    }
    return `${globalColorLayers} ${tt("stack_unit_layers", "层", "layers")}`;
  }, [
    globalColorLayers,
    materialDynamicLayerCountEnabled,
    materialMaxLayerCount,
    materialMinLayerCount,
    sourceVersion,
    tt,
  ]);

  const resolveChannelVisual = useCallback(
    (
      channelIdx: number,
      overrideVirtuals?: RecipeOverrideItem["virtual_materials"],
    ): ResolvedChannelVisual => {
      if (channelIdx < 0) {
        return {
          name: tt("stack_air_layer_label", "空气 / 无耗材", "Air / Empty"),
          hex: null,
        };
      }
      const isMaterialSource =
        sourceVersion === "material" && selectedMaterialDirNames.length > 0;
      const lutPalette = isMaterialSource ? [] : (selectedLutInfo?.palette ?? []);
      const basePaletteLength = isMaterialSource
        ? selectedMaterialDirNames.length
        : lutPalette.length;

      if (
        overrideVirtuals &&
        overrideVirtuals.length > 0 &&
        channelIdx >= basePaletteLength
      ) {
        const virtual = overrideVirtuals[channelIdx - basePaletteLength];
        if (virtual) {
          return {
            name: virtual.name,
            hex: normalizeHexWithHash(virtual.hex),
          };
        }
      }

      if (isMaterialSource) {
        const dirName = selectedMaterialDirNames[channelIdx];
        if (dirName) {
          const libItem = materialLibraryByDir.get(dirName);
          const layerMetaEntry = layerImagesPaletteByChannel.get(channelIdx);
          const hex6 = libItem ? rgbTupleToHex6(libItem.estimated_rgb) : null;
          return {
            name: libItem?.material_name ?? basenameFromDir(dirName),
            hex: (hex6 ? `#${hex6.toUpperCase()}` : null) ?? layerMetaEntry?.hex ?? null,
          };
        }
      }

      const lutEntry = lutPalette[channelIdx];
      if (lutEntry) {
        const name =
          lutEntry.color_name ||
          lutEntry.color ||
          lutEntry.material ||
          `${tt("stack_channel_prefix", "通道", "Ch")} #${channelIdx}`;
        return {
          name,
          hex:
            normalizeHexWithHash(lutEntry.hex_color) ??
            layerImagesPaletteByChannel.get(channelIdx)?.hex ??
            null,
        };
      }

      const layerMetaEntry = layerImagesPaletteByChannel.get(channelIdx);
      if (layerMetaEntry) {
        return {
          name: layerMetaEntry.name,
          hex: layerMetaEntry.hex,
        };
      }

      return {
        name: `${tt("stack_channel_prefix", "通道", "Ch")} #${channelIdx}`,
        hex: null,
      };
    },
    [
      layerImagesPaletteByChannel,
      materialLibraryByDir,
      selectedLutInfo?.palette,
      selectedMaterialDirNames,
      sourceVersion,
      tt,
    ],
  );

  const defaultBackingChannelIdx = useMemo(() => {
    if (sourceVersion === "material" && selectedMaterialDirNames.length > 0) {
      const resolvedDir =
        materialBackingMaterialDirName &&
        selectedMaterialDirNames.includes(materialBackingMaterialDirName)
          ? materialBackingMaterialDirName
          : inferDefaultMaterialBackingDirName(selectedMaterialDirNames);
      if (resolvedDir) {
        const idx = selectedMaterialDirNames.indexOf(resolvedDir);
        if (idx >= 0) return idx;
      }
      return 0;
    }
    return selectedLutInfo?.base_channel_idx ?? 0;
  }, [
    materialBackingMaterialDirName,
    selectedLutInfo?.base_channel_idx,
    selectedMaterialDirNames,
    sourceVersion,
  ]);

  const backingMaterial = useMemo<ResolvedChannelVisual>(() => {
    const resolved = resolveChannelVisual(defaultBackingChannelIdx);
    if (
      resolved.hex === null &&
      resolved.name.startsWith(tt("stack_channel_prefix", "通道", "Ch"))
    ) {
      return {
        name: tt("stack_default_backing_material", "默认底板耗材", "Default backing"),
        hex: null,
      };
    }
    return resolved;
  }, [defaultBackingChannelIdx, resolveChannelVisual, tt]);

  const resolvedStack = useMemo(() => {
    let sourceKind: StackSourceKind = "unavailable";
    let printRecipeTopToBottom: number[] = [];
    let actualLayerCount = 0;
    let rawLayerOrder = requestedLayerOrder;
    let effectiveLayerHeightMm = globalLayerHeightMm;
    let overrideVirtuals: RecipeOverrideItem["virtual_materials"];
    let backingChannelIdx = defaultBackingChannelIdx;
    let sampledStaleAgainstSettings = false;

    if (primaryOverride) {
      const extracted = extractOverrideRecipeTopToBottom(primaryOverride);
      if (extracted.printRecipeTopToBottom.length > 0) {
        sourceKind = "override";
        printRecipeTopToBottom = extracted.printRecipeTopToBottom;
        actualLayerCount = extracted.actualLayerCount;
        rawLayerOrder = extracted.rawLayerOrder;
        overrideVirtuals = primaryOverride.virtual_materials;
      }
    }

    const extendedEntry = effectiveFetchedEntry as
      | (typeof effectiveFetchedEntry & {
          print_recipe_top_to_bottom?: number[];
          actual_layer_count?: number;
          backing_channel_idx?: number;
        })
      | null;
    if (
      printRecipeTopToBottom.length === 0 &&
      extendedEntry &&
      (extendedEntry.recipe.length > 0 ||
        (extendedEntry.print_recipe_top_to_bottom?.length ?? 0) > 0)
    ) {
      sourceKind = sourceVersion === "material" ? "material" : "lut";
      rawLayerOrder = extendedEntry.layer_order || requestedLayerOrder;
      if (
        extendedEntry.print_recipe_top_to_bottom &&
        extendedEntry.print_recipe_top_to_bottom.length > 0
      ) {
        printRecipeTopToBottom = [...extendedEntry.print_recipe_top_to_bottom];
        actualLayerCount =
          typeof extendedEntry.actual_layer_count === "number" &&
          extendedEntry.actual_layer_count > 0
            ? Math.min(printRecipeTopToBottom.length, extendedEntry.actual_layer_count)
            : extendedEntry.recipe.length > 0
              ? Math.min(printRecipeTopToBottom.length, extendedEntry.recipe.length)
              : printRecipeTopToBottom.length;
      } else {
        printRecipeTopToBottom = normalizeRecipeToTopToBottom(
          extendedEntry.recipe,
          rawLayerOrder,
        );
        actualLayerCount = printRecipeTopToBottom.length;
      }
      if (
        typeof extendedEntry.backing_channel_idx === "number" &&
        extendedEntry.backing_channel_idx >= 0
      ) {
        backingChannelIdx = extendedEntry.backing_channel_idx;
      }
      if (
        typeof extendedEntry.layer_height_mm === "number" &&
        extendedEntry.layer_height_mm > 0
      ) {
        const sampledUm = Math.round(extendedEntry.layer_height_mm * 1000);
        const currentUm = Math.round(globalLayerHeightMm * 1000);
        if (sampledUm !== currentUm) {
          sampledStaleAgainstSettings = true;
        }
        effectiveLayerHeightMm = extendedEntry.layer_height_mm;
      }
      if (
        globalColorLayers > 0 &&
        printRecipeTopToBottom.length !== globalColorLayers
      ) {
        sampledStaleAgainstSettings = true;
      }
      if (
        (!extendedEntry.print_recipe_top_to_bottom ||
          extendedEntry.print_recipe_top_to_bottom.length === 0) &&
        matchedDynamicRecipe &&
        matchedDynamicRecipe.print_recipe_top_to_bottom.length >
          printRecipeTopToBottom.length
      ) {
        printRecipeTopToBottom = [...matchedDynamicRecipe.print_recipe_top_to_bottom];
        actualLayerCount = matchedDynamicRecipe.actual_layer_count;
      }
    }

    if (printRecipeTopToBottom.length === 0 && matchedDynamicRecipe) {
      const candidate =
        matchedDynamicRecipe.print_recipe_top_to_bottom.length > 0
          ? matchedDynamicRecipe.print_recipe_top_to_bottom
          : matchedDynamicRecipe.actual_recipe_top_to_bottom;
      if (candidate.length > 0) {
        sourceKind = "material";
        printRecipeTopToBottom = [...candidate];
        actualLayerCount =
          matchedDynamicRecipe.actual_layer_count > 0
            ? Math.min(candidate.length, matchedDynamicRecipe.actual_layer_count)
            : candidate.length;
        rawLayerOrder = "Top2Bottom";
      }
    }

    // Pure single-channel LUT entry fallback (only when an active preview
    // session exists and exact channel color matches)
    if (
      printRecipeTopToBottom.length === 0 &&
      sessionId &&
      sourceVersion !== "material" &&
      activeColorHex &&
      selectedLutInfo?.palette &&
      selectedLutInfo.palette.length > 0 &&
      globalColorLayers > 0
    ) {
      const target6 = normalizeHex6(activeColorHex);
      const exactChannelIdx = selectedLutInfo.palette.findIndex(
        (entry) => normalizeHex6(entry.hex_color) === target6,
      );
      if (exactChannelIdx >= 0) {
        sourceKind = "lut";
        printRecipeTopToBottom = Array.from(
          { length: globalColorLayers },
          () => exactChannelIdx,
        );
        actualLayerCount = globalColorLayers;
        rawLayerOrder = "Top2Bottom";
      }
    }

    const plan = buildPhysicalStackPlan({
      printRecipeTopToBottom,
      actualLayerCount,
      backingChannelIdx,
      opticalLayerHeightMm: effectiveLayerHeightMm,
      backingThicknessMm: spacerThick,
      face: effectiveFace,
      plateZBoundariesUm,
    });

    const resolvedBackingVisual = resolveChannelVisual(
      backingChannelIdx,
      overrideVirtuals,
    );

    const rows = plan.slices.map((slice) => {
      const visual =
        slice.role === "backing"
          ? resolvedBackingVisual.hex === null &&
            resolvedBackingVisual.name.startsWith(tt("stack_channel_prefix", "通道", "Ch"))
            ? backingMaterial
            : resolvedBackingVisual
          : resolveChannelVisual(slice.channelIdx, overrideVirtuals);
      return {
        slice,
        materialName: visual.name,
        swatchHex: visual.hex,
      };
    });

    return {
      sourceKind,
      rawLayerOrder,
      effectiveLayerHeightMm,
      sampledStaleAgainstSettings,
      plan,
      rows,
      backingChannelIdx,
      resolvedBackingVisual,
    };
  }, [
    activeColorHex,
    backingMaterial,
    defaultBackingChannelIdx,
    effectiveFace,
    effectiveFetchedEntry,
    globalColorLayers,
    globalLayerHeightMm,
    matchedDynamicRecipe,
    plateZBoundariesUm,
    primaryOverride,
    requestedLayerOrder,
    resolveChannelVisual,
    selectedLutInfo?.palette,
    sessionId,
    sourceVersion,
    spacerThick,
    tt,
  ]);

  const faceOrientationLabel = useMemo(() => {
    if (effectiveFace === "up") {
      return tt(
        "stack_face_up_label",
        "面朝上（观赏面在顶部）",
        "Face-up (Viewing surface on top)",
      );
    }
    if (effectiveFace === "double") {
      return tt(
        "stack_face_double_label",
        "双面（上下双观赏面，中间底板）",
        "Double-sided (Dual viewing faces, middle backing)",
      );
    }
    return tt(
      "stack_face_down_label",
      "面朝下（观赏面在 Z=0 打印床侧）",
      "Face-down (Viewing surface at Z=0 build plate)",
    );
  }, [effectiveFace, tt]);

  const sourceVersionLabel = useMemo(() => {
    if (sourceVersion === "native") {
      return tt("basic_source_version_native", "反推 LUT", "Inferred LUT");
    }
    if (sourceVersion === "material") {
      return tt("basic_source_version_material", "耗材档案", "Material Archive");
    }
    return tt("basic_source_version_legacy", "经典 LUT", "Classic LUT");
  }, [sourceVersion, tt]);

  const modelingModeLabel = useMemo(() => {
    const key = `modeling_mode.${modelingMode}`;
    const fallbackMap: Record<string, string> = {
      "high-fidelity": "高保真",
      pixel: "像素",
      vector: "矢量",
      "color-card": "色卡",
    };
    return tt(key, fallbackMap[modelingMode] ?? modelingMode, modelingMode);
  }, [modelingMode, tt]);

  const recipeSourceLabel = useMemo(() => {
    switch (resolvedStack.sourceKind) {
      case "override":
        return tt("stack_source_override", "手动配方覆盖", "Manual Recipe Override");
      case "material":
        return tt("stack_source_material", "材料档案求解", "Material Archive Solver");
      case "lut":
        return tt("stack_source_lut", "LUT", "LUT");
      default:
        return tt("stack_source_unavailable", "待采样", "Pending Sample");
    }
  }, [resolvedStack.sourceKind, tt]);

  const dialogPalette = useMemo(() => {
    if (sourceVersion === "material" && selectedMaterialDirNames.length > 0) {
      return selectedMaterialDirNames.map((dirName, idx) => {
        const libItem = materialLibraryByDir.get(dirName);
        const layerMetaEntry = layerImagesPaletteByChannel.get(idx);
        const hex6 = libItem ? rgbTupleToHex6(libItem.estimated_rgb) : null;
        return {
          color: libItem?.material_name ?? basenameFromDir(dirName),
          material: dirName,
          hex: hex6 ?? layerMetaEntry?.hex?.replace(/^#/, "") ?? null,
        };
      });
    }
    if (selectedLutInfo?.palette && selectedLutInfo.palette.length > 0) {
      return selectedLutInfo.palette.map((entry) => ({
        color: entry.color_name ?? entry.color,
        material: entry.material,
        hex: entry.hex_color ?? null,
      }));
    }
    return [];
  }, [
    layerImagesPaletteByChannel,
    materialLibraryByDir,
    selectedLutInfo?.palette,
    selectedMaterialDirNames,
    sourceVersion,
  ]);

  const canEditRecipe = Boolean(sessionId) && activeRegionIds.length > 0;
  const editDisabledTitle = !sessionId
    ? tt("stack_edit_needs_preview", "请先生成预览后编辑区域配方", "Preview first to edit region recipe")
    : activeRegionIds.length === 0
      ? tt("recipe_custom_disabled_region", "请先选择区域", "Select a region first")
      : undefined;

  const handleClearOverride = () => {
    if (matchedOverrides.length === 0) return;
    const idsToClear = Array.from(
      new Set(matchedOverrides.map((item) => item.region_id)),
    );
    clearRecipeOverrides(idsToClear);
  };

  const renderSummaryItem = (label: string, value: string, swatchHex?: string | null) => (
    <div key={label} className="flex items-center justify-between gap-2 py-0.5 text-xs">
      <dt className="truncate text-[var(--studio-muted)]">{label}</dt>
      <dd className="inline-flex min-w-0 items-center gap-1.5 font-medium text-[var(--studio-text)] tabular-nums">
        {swatchHex !== undefined && (
          <span
            className="inline-block h-3 w-3 shrink-0 rounded-[3px] border border-[var(--studio-line)]"
            style={{ backgroundColor: swatchHex ?? DEFAULT_FALLBACK_SWATCH }}
            aria-hidden="true"
          />
        )}
        <span className="truncate">{value}</span>
      </dd>
    </div>
  );

  const converterErrorBanner = converterError ? (
    <div
      role="alert"
      data-testid="stack-converter-error"
      className="rounded-lg border border-red-500/35 bg-[var(--studio-surface)] px-3 py-2 text-xs leading-5 text-red-700 dark:text-red-300"
    >
      {t(converterError)}
    </div>
  ) : null;

  const materialVersionBadgesSection = plateMaterialSlots.length > 0 ? (
    <div
      data-testid="stack-material-version-badges"
      className="rounded-lg border border-[var(--studio-line)] bg-[var(--studio-canvas)] px-3 py-2"
    >
      <div className="mb-1.5 text-[11px] font-semibold text-[var(--studio-muted)]">
        {t("plate_material_versions_label")}
      </div>
      <div className="flex flex-wrap gap-1.5">
        {plateMaterialSlots.map((slot) => (
          <span
            key={slot.id}
            data-testid={`stack-material-version-badge-${slot.id}`}
            className="inline-flex items-center gap-1 rounded-full border border-[var(--studio-line)] bg-[var(--studio-surface)] px-2 py-0.5 text-[11px] text-[var(--studio-text)]"
          >
            <span className="max-w-28 truncate">{slot.directoryName ?? slot.profileId}</span>
            <span className="font-mono font-semibold text-[var(--md-primary)]">
              {slot.profileVersion}
            </span>
          </span>
        ))}
      </div>
    </div>
  ) : null;

  if (noActiveObjectInProject) {
    return (
      <section
        className="flex flex-col gap-3"
        data-testid="studio-stack-tab"
        aria-label={tt("stack_tab_title", "层堆叠", "Layer Stack")}
      >
        {converterErrorBanner}
        {materialVersionBadgesSection}
        <div
          role="status"
          data-testid="stack-no-active-object"
          className="rounded-lg border border-dashed border-[var(--studio-line)] bg-[var(--studio-surface)] px-3 py-2.5 text-xs leading-5 text-[var(--studio-muted)]"
        >
          {tt(
            "stack_no_active_object",
            "当前未选中任何对象，请在左侧列表或排盘画布中选择对象以查看其层堆叠。",
            "No active object selected. Select an object from the list or plate canvas to inspect its layer stack.",
          )}
        </div>
        {!hidePlateZPlan && <PlateZPlanSection />}
      </section>
    );
  }

  if (!hasSelection) {
    return (
      <section
        className="flex flex-col gap-3"
        data-testid="studio-stack-tab"
        aria-label={tt("stack_tab_title", "层堆叠", "Layer Stack")}
      >
        {converterErrorBanner}
        {materialVersionBadgesSection}
        <div
          role="status"
          data-testid="stack-empty-selection"
          className="rounded-lg border border-dashed border-[var(--studio-line)] bg-[var(--studio-surface)] px-3 py-2.5 text-xs leading-5 text-[var(--studio-muted)]"
        >
          {tt(
            "stack_select_prompt",
            "请在画布或调色板中选择颜色/区域以检查具体层堆叠",
            "Select a color or region on the canvas or palette to inspect its layer stack.",
          )}
        </div>

        <div
          data-testid="stack-object-summary"
          className="rounded-lg border border-[var(--studio-line)] bg-[var(--studio-canvas)] p-3"
        >
          <h3 className="mb-2 text-xs font-semibold text-[var(--studio-text)]">
            {tt("stack_object_plan_summary", "对象层计划摘要", "Object Layer Plan Summary")}
          </h3>
          <dl className="divide-y divide-[var(--studio-line)]/60">
            {renderSummaryItem(
              tt("basic_color_layers_label", "叠色层数", "Color Layers"),
              globalLayerCountLabel,
            )}
            {renderSummaryItem(
              tt("basic_layer_height_label", "单层层高", "Layer Height"),
              `${formatPhysicalMm(globalLayerHeightMm)} mm`,
            )}
            {renderSummaryItem(
              tt("basic_thickness", "底板厚度", "Base plate thickness"),
              `${formatPhysicalMm(spacerThick)} mm`,
            )}
            {renderSummaryItem(
              tt("stack_backing_material", "底板材料", "Backing Material"),
              backingMaterial.name,
              backingMaterial.hex,
            )}
            {renderSummaryItem(
              tt("stack_face_orientation_label", "打印朝向", "Print Orientation"),
              faceOrientationLabel,
            )}
            {renderSummaryItem(
              tt("basic_modeling_mode", "建模模式", "Modeling Mode"),
              modelingModeLabel,
            )}
            {renderSummaryItem(
              tt("basic_source_version_label", "材料源类型", "Color Data Source"),
              sourceVersionLabel,
            )}
          </dl>
        </div>

        {!hidePlateZPlan && <PlateZPlanSection />}
      </section>
    );
  }

  let firstBackingRendered = false;
  const renderSliceRow = (entry: {
    slice: PhysicalStackSlice;
    materialName: string;
    swatchHex: string | null;
  }) => {
    const { slice, materialName, swatchHex } = entry;
    const zRange = formatPhysicalZRange(slice.zStartMm, slice.zEndMm);
    const extruderBadge =
      slice.extruderIndex !== null ? `E${slice.extruderIndex}` : null;

    if (slice.role === "backing") {
      const testId = !firstBackingRendered
        ? "stack-backing-row"
        : `stack-backing-row-${slice.physicalSliceIndex}`;
      firstBackingRendered = true;
      return (
        <li
          key={`slice-${slice.physicalSliceIndex}`}
          data-testid={testId}
          data-slice-role="backing"
          data-physical-slice-index={slice.physicalSliceIndex}
          className="flex items-center justify-between gap-2 rounded-md border border-dashed border-[var(--studio-line)] bg-[var(--studio-surface)] px-2 py-1.5 text-[11px]"
        >
          <div className="flex min-w-0 items-center gap-1.5">
            <span className="shrink-0 rounded bg-[var(--studio-panel)] px-1.5 py-0.5 font-mono text-[10px] font-medium text-[var(--studio-muted)]">
              {tt("stack_backing_badge", "底板", "Base")}
            </span>
            {extruderBadge && (
              <span className="shrink-0 rounded border border-[var(--studio-line)] px-1 py-0.5 font-mono text-[10px] text-[var(--studio-muted)]">
                {extruderBadge}
              </span>
            )}
            <span
              className="h-3.5 w-3.5 shrink-0 rounded-[3px] border border-[var(--studio-line)]"
              style={{ backgroundColor: swatchHex ?? DEFAULT_FALLBACK_SWATCH }}
              aria-hidden="true"
            />
            <span className="truncate font-medium text-[var(--studio-text)]">
              {materialName}
            </span>
            {slice.isBuildPlate && (
              <span className="shrink-0 rounded bg-[var(--studio-panel)] px-1 py-0.5 text-[10px] text-[var(--studio-muted)]">
                {tt("stack_build_plate_badge", "打印床 Z=0", "Bed Z=0")}
              </span>
            )}
          </div>
          <span className="shrink-0 font-mono text-[10px] tabular-nums text-[var(--studio-muted)]">
            {zRange}
          </span>
        </li>
      );
    }

    const isAirSlice = slice.role === "air";
    return (
      <li
        key={`slice-${slice.physicalSliceIndex}`}
        data-testid={`stack-layer-row-${slice.physicalSliceIndex}`}
        data-slice-role={slice.role}
        data-physical-slice-index={slice.physicalSliceIndex}
        data-optical-layer-index={slice.opticalLayerIndex ?? undefined}
        className={`flex items-center justify-between gap-2 rounded-md border px-2 py-1.5 text-xs ${
          slice.role === "padding" || isAirSlice
            ? "border-dashed border-[var(--studio-line)]/80 bg-[var(--studio-surface)]/70"
            : "border-[var(--studio-line)]/70 bg-[var(--studio-surface)]"
        }`}
      >
        <div className="flex min-w-0 items-center gap-1.5">
          <span className="w-8 shrink-0 font-mono text-[11px] font-semibold tabular-nums text-[var(--studio-muted)]">
            #{slice.physicalSliceIndex}
          </span>
          {extruderBadge && (
            <span className="shrink-0 rounded border border-[var(--studio-line)] px-1 py-0.5 font-mono text-[10px] text-[var(--studio-muted)]">
              {extruderBadge}
            </span>
          )}
          <span
            data-testid={`stack-layer-swatch-${slice.physicalSliceIndex}`}
            className={`h-4 w-4 shrink-0 rounded-[4px] border ${
              isAirSlice
                ? "border-dashed border-[var(--studio-line)] bg-transparent"
                : "border-[var(--studio-line)]"
            }`}
            style={
              isAirSlice
                ? undefined
                : { backgroundColor: swatchHex ?? DEFAULT_FALLBACK_SWATCH }
            }
            title={swatchHex ?? materialName}
          />
          <span
            className={`truncate font-medium ${
              isAirSlice ? "text-[var(--studio-muted)]" : "text-[var(--studio-text)]"
            }`}
          >
            {materialName}
          </span>
          {isAirSlice && (
            <span className="shrink-0 rounded border border-dashed border-[var(--studio-line)] px-1 py-0.5 text-[10px] text-[var(--studio-muted)]">
              {tt("stack_air_badge", "空气", "Air")}
            </span>
          )}
          {slice.isViewingSurface && (
            <span className="shrink-0 rounded bg-[var(--studio-selected)] px-1 py-0.5 text-[10px] text-[var(--studio-text)]">
              {tt("stack_viewing_face_badge", "观赏面", "Viewing Face")}
            </span>
          )}
          {slice.isBuildPlate && (
            <span className="shrink-0 rounded bg-[var(--studio-panel)] px-1 py-0.5 text-[10px] text-[var(--studio-muted)]">
              {tt("stack_build_plate_badge", "打印床 Z=0", "Bed Z=0")}
            </span>
          )}
          {slice.role === "padding" && (
            <span className="shrink-0 rounded border border-[var(--studio-line)] px-1 py-0.5 text-[10px] text-[var(--studio-muted)]">
              {tt("stack_padding_badge", "补层", "Padding")}
            </span>
          )}
          {slice.role === "optical-top" && !slice.isViewingSurface && (
            <span className="shrink-0 rounded bg-[var(--studio-panel)] px-1 py-0.5 text-[10px] text-[var(--studio-muted)]">
              {tt("stack_top_face_badge", "顶面", "Top Face")}
            </span>
          )}
        </div>
        <span className="shrink-0 font-mono text-[11px] tabular-nums text-[var(--studio-muted)]">
          {zRange}
        </span>
      </li>
    );
  };

  const hasOpticalSlices = resolvedStack.plan.opticalLayerCount > 0;
  const activeBackingVisual =
    resolvedStack.resolvedBackingVisual.hex === null &&
    resolvedStack.resolvedBackingVisual.name.startsWith(
      tt("stack_channel_prefix", "通道", "Ch"),
    )
      ? backingMaterial
      : resolvedStack.resolvedBackingVisual;

  return (
    <section
      className="flex min-h-0 flex-col gap-3"
      data-testid="studio-stack-tab"
      aria-label={tt("stack_tab_title", "层堆叠", "Layer Stack")}
    >
      {/* Active selection & recipe source header */}
      <div className="rounded-lg border border-[var(--studio-line)] bg-[var(--studio-canvas)] p-2.5">
        <div className="flex items-center justify-between gap-2">
          <div className="flex min-w-0 items-center gap-2">
            <span
              data-testid="stack-selection-swatch"
              className="h-5 w-5 shrink-0 rounded border border-[var(--studio-line)]"
              style={{ backgroundColor: activeColorHex ?? DEFAULT_FALLBACK_SWATCH }}
              title={activeColorHex ?? undefined}
            />
            <div className="min-w-0">
              <div className="truncate font-mono text-xs font-semibold text-[var(--studio-text)]">
                {activeColorHex ?? tt("stack_active_region", "已选区域", "Selected Region")}
              </div>
              <div className="truncate text-[11px] text-[var(--studio-muted)]">
                {selectedRegions.length > 1
                  ? tt("stack_region_count", "连通域", "Regions") + ` · ${selectedRegions.length}`
                  : regionData?.regionId
                    ? `${tt("stack_region_id", "区域", "Region")} ${regionData.regionId}`
                    : selectedColorList.length > 1
                      ? `${selectedColorList.length} ${tt("stack_colors_unit", "色", "colors")}`
                      : tt("stack_single_sample", "当前选区", "Active Selection")}
              </div>
            </div>
          </div>

          <span
            data-testid="stack-recipe-source"
            className={`shrink-0 rounded-full border px-2 py-0.5 text-[11px] font-medium ${
              resolvedStack.sourceKind === "override"
                ? "border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300"
                : "border-[var(--studio-line)] bg-[var(--studio-surface)] text-[var(--studio-text)]"
            }`}
          >
            {recipeSourceLabel}
          </span>
        </div>

        <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
          <Button
            label={tt("stack_edit_region_recipe", "编辑此区域配方", "Edit Region Recipe")}
            variant="secondary"
            size="sm"
            disabled={!canEditRecipe || replacePreviewLoading}
            title={editDisabledTitle}
            onClick={() => setRecipeDialogOpen(true)}
            data-testid="stack-edit-recipe-btn"
          />
          {primaryOverride && (
            <Button
              label={tt(
                "stack_clear_override",
                "清除手动配方覆盖",
                "Clear Manual Override",
              )}
              variant="secondary"
              size="sm"
              disabled={replacePreviewLoading}
              onClick={handleClearOverride}
              data-testid="stack-clear-override-btn"
            />
          )}
        </div>
      </div>

      {converterErrorBanner}
      {materialVersionBadgesSection}

      {resolvedStack.sampledStaleAgainstSettings && (
        <div
          role="status"
          data-testid="stack-stale-preview-notice"
          className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-[11px] leading-4 text-amber-800 dark:text-amber-200"
        >
          {tt(
            "stack_stale_preview_notice",
            "层数、层高或色彩模式已变更，当前堆叠基于旧预览采样，请重新生成预览以同步。",
            "Layer count, layer height, or color mode changed; stack reflects the previous preview. Re-run preview to sync.",
          )}
        </div>
      )}

      {/* Stack plan metadata */}
      <div
        data-testid="stack-plan-meta"
        className="rounded-lg border border-[var(--studio-line)] bg-[var(--studio-canvas)] px-3 py-2"
      >
        <dl className="divide-y divide-[var(--studio-line)]/60">
          {renderSummaryItem(
            tt("basic_color_layers_label", "总颜色层数", "Total Color Layers"),
            hasOpticalSlices
              ? resolvedStack.plan.paddingLayerCount > 0
                ? `${resolvedStack.plan.actualOpticalLayerCount} ${tt("stack_unit_layers", "层", "layers")} (+${resolvedStack.plan.paddingLayerCount})`
                : `${resolvedStack.plan.opticalLayerCount} ${tt("stack_unit_layers", "层", "layers")}`
              : globalLayerCountLabel,
          )}
          {renderSummaryItem(
            tt("stack_per_layer_height", "每层层高", "Layer Height"),
            `${formatPhysicalMm(resolvedStack.effectiveLayerHeightMm)} mm`,
          )}
          {renderSummaryItem(
            tt("basic_thickness", "底板厚度", "Base plate thickness"),
            `${formatPhysicalMm(
              hasOpticalSlices && resolvedStack.plan.backingThicknessUm > 0
                ? resolvedStack.plan.backingThicknessMm
                : spacerThick,
            )} mm`,
          )}
          {renderSummaryItem(
            tt("stack_backing_material", "底板材料", "Backing Material"),
            activeBackingVisual.name,
            activeBackingVisual.hex,
          )}
          {renderSummaryItem(
            tt("stack_face_orientation_label", "打印朝向", "Print Orientation"),
            faceOrientationLabel,
          )}
          {hasOpticalSlices &&
            renderSummaryItem(
              tt("stack_total_height_label", "物理总高度", "Total Physical Height"),
              `${formatPhysicalMm(resolvedStack.plan.totalHeightMm)} mm`,
            )}
        </dl>
      </div>

      {/* Physical Z slice list (always renders full physical stack with internal scroll) */}
      <div className="flex min-h-0 flex-col rounded-lg border border-[var(--studio-line)] bg-[var(--studio-canvas)]">
        <div className="flex items-center justify-between gap-2 border-b border-[var(--studio-line)] px-3 py-2">
          <span className="text-xs font-semibold text-[var(--studio-text)]">
            {tt("stack_layer_sequence_title", "完整层堆叠", "Layer Sequence")}
          </span>
          <span className="text-[11px] text-[var(--studio-muted)]">
            {tt("stack_physical_order_label", "物理打印 Z 序（Z=0 向上）", "Physical Z Order (Z=0 ↑)")}
            {resolvedStack.plan.isExplicitZPlan
              ? ` · ${tt("stack_z_plan_locked_badge", "已锁定盘面 Z", "Locked Plate Z")}`
              : ""}
          </span>
        </div>

        {fetchLoading && !hasOpticalSlices ? (
          <div
            role="status"
            data-testid="stack-loading"
            className="px-3 py-4 text-xs text-[var(--studio-muted)]"
          >
            {tt("stack_loading_recipe", "正在读取区域层堆叠…", "Loading region stack…")}
          </div>
        ) : !hasOpticalSlices ? (
          <div className="flex flex-col gap-2 px-3 py-3 text-xs text-[var(--studio-muted)]">
            <p data-testid="stack-unavailable-notice">
              {fetchError
                ? `${tt("stack_fetch_failed", "区域配方采样失败", "Failed to sample region recipe")}: ${fetchError}`
                : tt(
                    "stack_recipe_unavailable",
                    "当前选区暂无层堆叠数据，请先生成预览以采样完整配方。",
                    "No stack data available for this selection yet. Generate a preview to sample the full recipe.",
                  )}
            </p>
            {fetchError && sessionId && (
              <div>
                <Button
                  label={tt("stack_retry_fetch", "重试采样", "Retry")}
                  variant="secondary"
                  size="sm"
                  onClick={() => setRetryToken((prev) => prev + 1)}
                />
              </div>
            )}
          </div>
        ) : (
          <div
            data-testid="stack-layer-scroll"
            className="max-h-80 overflow-y-auto overscroll-contain p-2"
            style={{ overflowY: "auto" }}
          >
            <ol
              data-testid="stack-layer-list"
              className="flex flex-col gap-1"
            >
              {resolvedStack.rows.map(renderSliceRow)}
            </ol>
          </div>
        )}
      </div>

      <CustomRecipeDialog
        open={recipeDialogOpen}
        sessionId={sessionId ?? ""}
        palette={dialogPalette}
        regionIds={activeRegionIds}
        currentRegionColorHex={activeColorHex}
        colorLayers={
          resolvedStack.plan.actualOpticalLayerCount > 0
            ? resolvedStack.plan.actualOpticalLayerCount
            : globalColorLayers
        }
        layerHeightMm={resolvedStack.effectiveLayerHeightMm}
        layerOrder={requestedLayerOrder}
        baseChannelIdx={resolvedStack.backingChannelIdx}
        onClose={() => setRecipeDialogOpen(false)}
      />

      {!hidePlateZPlan && <PlateZPlanSection />}
    </section>
  );
}
