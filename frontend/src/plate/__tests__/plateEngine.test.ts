import { describe, expect, it } from "vitest";
import { applyProjectCommand, createProject, fitsPlate, objectBounds } from "../document";
import { createProjectStore } from "../store";
import { arrangeCommand, transformCommand } from "../layout";
import {
  buildClearObjectParameterOverrideCommand,
  buildSetGlobalObjectDefaultsCommand,
  buildSetObjectParameterOverrideCommand,
  resolveEffectiveObjectParamsForObject,
} from "../effectiveObjectParams";
import { computeObjectPreviewSignature } from "../platePreview";
import { ProjectEditorBridge, type EditorInput } from "../editorBridge";
import { ProjectAssets } from "../importFiles";
import { joinConverterSettings, splitConverterSettings, syncPlatePresetSettings } from "../converterSettings";
import { exportConverterRecipe } from "../../recipe/exportRecipe";
import { DEFAULT_STATE } from "../../stores/converter";
import { DEFAULT_SETTINGS } from "../../stores/settingsStore";
import { buildGenerateParams, buildPreviewParams } from "../../stores/converter/requests";
import { buildConversionSourceParams, buildMaterialSourceParams } from "../../stores/converter/sources";
import type { ObjectDocument, PlatePlan, SourceAsset } from "../types";

function makePlate(): PlatePlan {
  return {
    widthMm: 256,
    heightMm: 256,
    materialSlots: [],
    recipeLibraryVersion: null,
    zBoundariesUm: [0, 80, 160, 360, 560, 760],
    stackingDirection: "bottom-to-top",
    presets: { device: null, material: null, process: null },
  };
}

function makeSource(id: string, filename: string, kind: "raster" | "svg" = "raster"): SourceAsset {
  return {
    id,
    sha256: "a".repeat(63) + (kind === "svg" ? "b" : "a"),
    filename,
    mimeType: kind === "svg" ? "image/svg+xml" : "image/png",
    byteLength: 1024,
    kind,
    width: 100,
    height: 80,
  };
}

function makeObject(id: string, sourceId: string, name: string): ObjectDocument {
  return {
    id,
    sourceId,
    name,
    placement: "plate",
    transform: {
      xMm: 60,
      yMm: 60,
      widthMm: 40,
      heightMm: 32,
      rotationDeg: 0,
      lockAspectRatio: true,
    },
    outline: { enabled: false, widthMm: 0.4 },
    workingImage: { assetId: "a".repeat(64), revision: 0 },
    colorEdits: [],
    toolDrafts: {},
    editorCheckpointAssetId: null,
  };
}

describe("frontend/src/plate engine", () => {
  it("preserves the migrated CAM16-UCS tolerance across shared plate recipes and requests", () => {
    const state = { ...DEFAULT_STATE, source_version: "material" as const };
    const settings = { ...DEFAULT_SETTINGS, materialCam16UcsTolerance: 0 };
    const recipe = exportConverterRecipe(state, settings);
    expect(recipe.source?.material_cam16_ucs_tolerance).toBe(0);
    const legacySource = { ...recipe.source!, material_delta_e00_tolerance: 0 };
    delete legacySource.material_cam16_ucs_tolerance;
    const { plate, object } = splitConverterSettings({ ...recipe, source: legacySource });
    expect(plate.source).toHaveProperty("material_cam16_ucs_tolerance", 0);
    expect(plate.source).not.toHaveProperty("material_delta_e00_tolerance");
    const documentObject = {
      ...makeObject("one", "s", "one"),
      converterSettings: { ...object, heightmapAssetId: null, workshopSource: null },
    };
    const plan = { ...makePlate(), converterSettings: plate };
    expect(joinConverterSettings(documentObject, plan).source?.material_cam16_ucs_tolerance).toBe(0);
    const updated = syncPlatePresetSettings(plate, { ...settings, materialCam16UcsTolerance: 1.5 }, state)!;
    expect(updated.source?.material_cam16_ucs_tolerance).toBe(1.5);
    const joined = joinConverterSettings(documentObject, { ...plan, converterSettings: updated });
    expect(joined.source).not.toHaveProperty("material_delta_e00_tolerance");
    const params = buildMaterialSourceParams(state, { ...settings, materialCam16UcsTolerance: joined.source!.material_cam16_ucs_tolerance! });
    expect(params.material_cam16_ucs_tolerance).toBe(1.5);
    expect(params).not.toHaveProperty("material_delta_e00_tolerance");
    expect(() => splitConverterSettings({ ...recipe, source: { ...legacySource, material_cam16_ucs_tolerance: 1 } })).toThrow(/conflicting/);
  });

  it("resolves global defaults, object overrides, and restores inheritance", () => {
    const base = createProject("p1", "Test Plate", makePlate());
    const src = makeSource("s1", "photo.png");
    const obj1 = makeObject("o1", "s1", "photo.png");
    const obj2 = makeObject("o2", "s1", "photo-2.png");

    let doc = applyProjectCommand(base, {
      type: "import",
      sources: [src],
      objects: [obj1, obj2],
    });

    // Global default update propagates to both objects
    doc = applyProjectCommand(
      doc,
      buildSetGlobalObjectDefaultsCommand(doc, { quantize_colors: 24, enable_outline: true }),
    );
    const eff1 = resolveEffectiveObjectParamsForObject(doc.objects[0], doc.plate);
    const eff2 = resolveEffectiveObjectParamsForObject(doc.objects[1], doc.plate);
    expect(eff1.values.quantize_colors).toBe(24);
    expect(eff1.sources.quantize_colors).toBe("global");
    expect(eff2.values.enable_outline).toBe(true);

    // Per-object override affects only o1
    doc = applyProjectCommand(
      doc,
      buildSetObjectParameterOverrideCommand(doc, "o1", { quantize_colors: 12 }),
    );
    const eff1Over = resolveEffectiveObjectParamsForObject(doc.objects[0], doc.plate);
    const eff2After = resolveEffectiveObjectParamsForObject(doc.objects[1], doc.plate);
    expect(eff1Over.values.quantize_colors).toBe(12);
    expect(eff1Over.sources.quantize_colors).toBe("override");
    expect(eff2After.values.quantize_colors).toBe(24);
    expect(eff2After.sources.quantize_colors).toBe("global");

    // Preview signatures differ when parameters differ
    expect(computeObjectPreviewSignature(doc.objects[0], doc.plate)).not.toBe(
      computeObjectPreviewSignature(doc.objects[1], doc.plate),
    );

    // Clear override restores global inheritance
    doc = applyProjectCommand(
      doc,
      buildClearObjectParameterOverrideCommand(doc, "o1", ["quantize_colors"]),
    );
    const eff1Cleared = resolveEffectiveObjectParamsForObject(doc.objects[0], doc.plate);
    expect(eff1Cleared.values.quantize_colors).toBe(24);
    expect(eff1Cleared.sources.quantize_colors).toBe("global");
  });

  it("isolates the outline-through-backing opt-in across raster/SVG object switches", async () => {
    const settings = DEFAULT_SETTINGS;
    const common = {
      ...DEFAULT_STATE, lut_name: "test", enable_outline: true,
      separate_backing: true, backingOutput: "same_project" as const,
    };
    const recipe = exportConverterRecipe(common, settings);
    const { plate, object: objectSettings } = splitConverterSettings(recipe);
    const assets = new ProjectAssets();
    const image = new File(["fixture"], "photo.png", { type: "image/png" });
    const svg = new File(["<svg/>"], "drawing.svg", { type: "image/svg+xml" });
    const state = createProjectStore(createProject("switch", "Switch", {
      ...makePlate(), zBoundariesUm: [], converterSettings: plate,
    }));
    const [imageId, svgId] = await Promise.all([assets.add(image), assets.add(svg)]);
    const sourceA = { ...makeSource("a", image.name), sha256: imageId };
    const sourceB = { ...makeSource("b", svg.name, "svg"), sha256: svgId };
    state.getState().execute({
      type: "import", sources: [sourceA, sourceB],
      objects: [
        { ...makeObject("raster", "a", image.name), workingImage: { assetId: imageId, revision: 0 },
          outline: { enabled: true, widthMm: 1 }, converterSettings: { ...objectSettings, heightmapAssetId: null, workshopSource: null } },
        { ...makeObject("svg", "b", svg.name), transform: { ...makeObject("svg", "b", svg.name).transform, xMm: 120 },
          workingImage: { assetId: svgId, revision: 0 },
          outline: { enabled: true, widthMm: 1 }, converterSettings: { ...objectSettings, heightmapAssetId: null, workshopSource: null } },
      ],
    });
    let loaded: EditorInput = { recipe: { ...recipe, outline: { ...recipe.outline, outline_through_backing: true, enable_inner_outline: true, inner_outline_width: 3.25 } },
      workingFile: image, originalFile: image, heightmapFile: null, editorFile: null, workshopSource: null };
    const bridge = new ProjectEditorBridge(state, assets, {
      capture: async () => ({ ...loaded, isCurrent: () => true }),
      prepare: async (input) => input,
      load: (input) => { loaded = input; },
    });
    bridge.bindCurrentObject("raster");
    await bridge.activate("svg");
    expect(loaded.recipe.outline.outline_through_backing).toBe(false);
    expect(loaded.recipe.outline.inner_outline_width).toBe(1);
    await bridge.activate("raster");
    expect(loaded.recipe.outline.outline_through_backing).toBe(true);
    expect(loaded.recipe.outline.enable_inner_outline).toBe(true);
    expect(loaded.recipe.outline.inner_outline_width).toBe(3.25);
    const snapshot = await bridge.capturePlate();
    const sourceParams = buildConversionSourceParams(common, settings)!;
    for (const { objectId, input } of snapshot.objects) {
      const requestState = { ...common, ...input.recipe.outline,
        outline_through_backing: input.recipe.outline.outline_through_backing === true };
      const expected = objectId === "raster";
      expect(buildPreviewParams(requestState, settings, sourceParams, []).outline_through_backing).toBe(expected);
      expect(buildGenerateParams(requestState, settings, sourceParams, undefined, undefined).outline_through_backing).toBe(expected);
      expect(buildPreviewParams(requestState, settings, sourceParams, []).inner_outline_width).toBe(expected ? 3.25 : 1);
      expect(buildGenerateParams(requestState, settings, sourceParams, undefined, undefined).inner_outline_width).toBe(expected ? 3.25 : 1);
    }
  });

  it("supports layout transforms, auto-arrange, bounds checking, and Undo/Redo", () => {
    const store = createProjectStore(createProject("p2", "Layout Plate", makePlate()));
    const srcA = makeSource("sA", "a.png", "raster");
    const srcB = makeSource("sB", "b.svg", "svg");
    store.getState().execute({
      type: "import",
      sources: [srcA, srcB],
      objects: [makeObject("oA", "sA", "a.png"), makeObject("oB", "sB", "b.svg")],
    });

    // Arrange separates overlapping objects on the plate
    store.getState().execute(arrangeCommand(store.getState().document, 6));
    const [a, b] = store.getState().document.objects;
    expect(fitsPlate(a, store.getState().document.plate)).toBe(true);
    expect(fitsPlate(b, store.getState().document.plate)).toBe(true);
    const boundsA = objectBounds(a);
    const boundsB = objectBounds(b);
    expect(boundsB.minX >= boundsA.maxX - 1e-6 || boundsB.minY >= boundsA.maxY - 1e-6).toBe(true);

    // Rotate 90 degrees swaps bounding box dimensions
    store.getState().execute(transformCommand(a, { rotationDeg: 90 }));
    const rotated = store.getState().document.objects[0];
    const rBounds = objectBounds(rotated);
    expect(rBounds.widthMm).toBeCloseTo(32, 3);
    expect(rBounds.heightMm).toBeCloseTo(40, 3);

    // Undo restores rotation
    store.getState().undo();
    expect(store.getState().document.objects[0].transform.rotationDeg).toBe(0);
    store.getState().redo();
    expect(store.getState().document.objects[0].transform.rotationDeg).toBe(90);
  });

  it("supports in-place replace-object-source with Undo/Redo", () => {
    const store = createProjectStore(createProject("p3", "Replace Plate", makePlate()));
    const srcOld = makeSource("sOld", "old.png", "raster");
    const obj = makeObject("o1", "sOld", "old.png");
    store.getState().execute({
      type: "import",
      sources: [srcOld],
      objects: [obj],
    });

    const srcNew = makeSource("sNew", "new.svg", "svg");
    store.getState().execute({
      type: "replace-object-source",
      objectId: "o1",
      source: srcNew,
      changes: {
        name: "new.svg",
        workingImage: { assetId: srcNew.sha256, revision: 1 },
      },
    });
    expect(store.getState().document.objects[0].name).toBe("new.svg");
    expect(store.getState().document.objects[0].sourceId).toBe("sNew");
    expect(store.getState().document.objects[0].transform.xMm).toBe(60);

    store.getState().undo();
    expect(store.getState().document.objects[0].name).toBe("old.png");
    expect(store.getState().document.objects[0].sourceId).toBe("sOld");
  });
});
