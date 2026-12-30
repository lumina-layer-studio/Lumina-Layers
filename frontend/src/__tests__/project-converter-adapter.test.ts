import { beforeEach, describe, expect, it, vi } from "vitest";
import { ModelingMode } from "../api/types";
import type { EditorCommitStatusResponse, PreviewResponse, SelectionDocumentResponse } from "../api/types";

vi.mock("../api/converter", async () => ({
  ...await vi.importActual<typeof import("../api/converter")>("../api/converter"),
  convertPreview: vi.fn(), exportEditorProject: vi.fn(), restoreEditorProject: vi.fn(), getEditorSelection: vi.fn(),
  uploadModelSurface: vi.fn(), uploadCloisonneWireMap: vi.fn(), selectModelSurface: vi.fn(), rebuildVectorPreviewRenderer: vi.fn(),
  replaceColorsBatch: vi.fn(), mutateEditorSelection: vi.fn(),
}));
vi.mock("../api/session", () => ({ closeSession: vi.fn().mockResolvedValue(undefined) }));
vi.mock("../project/resources", () => ({ captureConverterResources: vi.fn(), validateProjectMaterials: vi.fn(), captureProjectTemplate: vi.fn().mockResolvedValue(null), restoreProjectTemplate: vi.fn() }));

import { convertPreview, exportEditorProject, getEditorSelection, rebuildVectorPreviewRenderer, restoreEditorProject, selectModelSurface, uploadModelSurface, replaceColorsBatch, mutateEditorSelection } from "../api/converter";
import { closeSession } from "../api/session";
import { uploadCloisonneWireMap } from "../api/converter";
import { createConverterProjectAdapter } from "../project/adapters/converterAdapter";
import { ProjectAdapterRegistry } from "../project/adapters/registry";
import { parseProject, serializeProject } from "../project/archive";
import { createProjectSnapshot } from "../project/identity";
import { captureConverterResources, validateProjectMaterials } from "../project/resources";
import { DEFAULT_STATE, useConverterStore } from "../stores/converter";
import { captureProjectSettings } from "../stores/converter/project";
import { externalSpoolPaletteKey } from "../stores/converter/nativeMaterialSelection";
import { buildGenerateParams } from "../stores/converter/requests";
import { buildConversionSourceParams } from "../stores/converter/sources";
import { DEFAULT_SETTINGS, useSettingsStore } from "../stores/settingsStore";
import { getSvgImageRotation, rotateImageFile } from "../utils/imageRotation";

const selection: SelectionDocumentResponse = {
  selection_revision: 2, content_revision: 1, editor_content_revision: 3,
  selected_pixel_count: 2, selected_component_count: 1, selected_color_hexes: ["#112233"],
  region_ids: [], components: [], contours: [], can_undo: false, can_redo: false,
};
const preview: PreviewResponse = {
  status: "ok", message: "preview", preview_glb_url: null, warnings: [], session_id: "fresh",
  preview_url: "/api/files/preview", palette: [], dimensions: { width: 6, height: 4 },
};
const receipt: EditorCommitStatusResponse = {
  status: "committed", operation_id: "restore", editor_content_revision: 3,
  result: { preview_url: "/api/files/edited", region_replacement_count: 1, recipe_overrides: [], free_color_set: [] },
};
const adapter = createConverterProjectAdapter();
const registry = new ProjectAdapterRegistry([adapter]);

async function snapshot() {
  const captured = await adapter.capture();
  return parseProject(await serializeProject(createProjectSnapshot({ name: "Artwork", workflowKinds: ["converter"], documents: [captured.document], assets: captured.assets })));
}

beforeEach(() => {
  vi.clearAllMocks();
  useSettingsStore.setState({ ...DEFAULT_SETTINGS });
  useConverterStore.setState({ ...DEFAULT_STATE, source_version: "legacy", lut_name: "portable", lut_names: ["portable"],
    imageFile: new File(["source"], "source.png", { type: "image/png" }),
    sessionId: "source", selectionDocument: selection, regionReplacementCount: 1,
    projectSettings: captureProjectSettings({ ...DEFAULT_SETTINGS, svgPixelsPerMm: 18, nozzleSize: "0.2" }),
  });
  vi.mocked(captureConverterResources).mockImplementation(async (state) => ({ lut: state.projectLutFile ?? new File(["real LUT snapshot bytes"], "source.lut.zip"), materials: null }));
  vi.mocked(exportEditorProject).mockResolvedValue(new File(["current editor"], "editor.json.gz", { type: "application/gzip" }));
  vi.mocked(getEditorSelection).mockResolvedValue(selection);
  vi.mocked(convertPreview).mockResolvedValue(preview);
  vi.mocked(restoreEditorProject).mockResolvedValue(receipt);
});

describe("Layers converter project adapter", () => {
  it("preserves the vector material recipe and opaque checkpoint through portable reopen", async () => {
    const editor = new File(["effective high-fidelity checkpoint"], "editor.zip", { type: "application/zip" });
    useConverterStore.setState({
      imageFile: new File(['<svg xmlns="http://www.w3.org/2000/svg"><rect opacity="0.5"/></svg>'], "opacity.svg", { type: "image/svg+xml" }),
      modeling_mode: ModelingMode.VECTOR, source_version: "material",
      selectedMaterialDirNames: ["white", "red"], materialDynamicLayerCountEnabled: true,
      materialMinLayerCount: 5, materialMaxLayerCount: 30, materialLayerHeightMm: 0.04,
    });
    vi.mocked(captureConverterResources).mockResolvedValue({ lut: null, materials: new File(["materials"], "materials.zip") });
    vi.mocked(exportEditorProject).mockResolvedValue(editor);
    const project = await snapshot();
    useConverterStore.setState({ ...DEFAULT_STATE });
    await registry.restore(project, { projectId: "opacity", revisionId: "r", runtimeEpoch: 1 });
    expect(useConverterStore.getState().modeling_mode).toBe(ModelingMode.VECTOR);
    expect(vi.mocked(convertPreview).mock.calls[0][1].modeling_mode).toBe(ModelingMode.VECTOR);
    expect(vi.mocked(convertPreview).mock.calls[0][1].material_source).toBe("material_archive");
    expect(useConverterStore.getState().materialMaxLayerCount).toBe(30);
    const restoredFile = vi.mocked(restoreEditorProject).mock.calls[0][1];
    expect(await restoredFile.text()).toBe(await editor.text());
    expect(useConverterStore.getState().selectionDocument?.selected_pixel_count).toBe(2);
  });

  it("reopens the embedded custom wire map in a fresh backend session", async () => {
    useConverterStore.setState({ enable_cloisonne: true, cloisonne_wire_source: "custom", cloisonne_wire_map_invert: true,
      cloisonneWireMapFile: new File(["ink"], "ink.png", { type: "image/png" }) });
    vi.mocked(uploadCloisonneWireMap).mockResolvedValue({
      thumbnail_url: "/api/files/fresh-map", kind: "raster", original_size: [32, 32], warnings: [],
    });
    const project = await snapshot();
    await registry.restore(project, { projectId: "ink", revisionId: "r", runtimeEpoch: 1 });
    const state = useConverterStore.getState();
    expect(state.cloisonneWireMapFile?.name).toBe("ink.png");
    expect(uploadCloisonneWireMap).toHaveBeenCalledWith(state.cloisonneWireMapFile, "fresh");
    expect(state).toMatchObject({ cloisonne_wire_map_invert: true, cloisonneWireMapSessionId: "fresh",
      cloisonneWireMapThumbnailUrl: "/api/files/fresh-map" });
  });

  it("applies the latest renderer preference to the preview committed by a project open", async () => {
    useConverterStore.setState({
      imageFile: new File(['<svg xmlns="http://www.w3.org/2000/svg" width="6" height="4"/>'], "art.svg", { type: "image/svg+xml" }),
      modeling_mode: ModelingMode.VECTOR,
    });
    useSettingsStore.setState({ enableSmoothVectorPreview: true });
    const project = await snapshot();
    vi.mocked(convertPreview).mockImplementationOnce(async (_image, params) => {
      expect(params.enable_smooth_vector_preview).toBe(true);
      useSettingsStore.setState({ enableSmoothVectorPreview: false });
      return preview;
    });
    vi.mocked(rebuildVectorPreviewRenderer).mockResolvedValueOnce({
      session_id: "fresh", job_token: "updated", status: "pending",
      glb_url: null, requested_renderer: "segmented", renderer: null, fallback_reason: null, error: null,
    });
    await registry.restore(project, { projectId: "renderer", revisionId: "r", runtimeEpoch: 1 });
    await vi.waitFor(() => expect(rebuildVectorPreviewRenderer).toHaveBeenCalledWith("fresh", false));
  });

  describe.each(["xMidYMid meet", "none", "xMinYMax slice"])("physical SVG archive with %s", (aspect) => {
    it.each([90, 180, 270] as const)("retains physical viewport and lossless source at %i degrees", async (angle) => {
      const original = new File([`<svg xmlns="http://www.w3.org/2000/svg" width="20mm" height="10mm" viewBox="0 0 100 100" preserveAspectRatio="${aspect}"><rect width="100" height="100"/></svg>`], "physical.svg", { type: "image/svg+xml" });
      const rotated = await rotateImageFile(original, "", angle);
      const ratio = angle === 180 ? 2 : 0.5;
      useConverterStore.setState({ imageFile: rotated, aspectRatio: ratio, target_width_mm: 60, target_height_mm: 60 / ratio, sessionId: null, selectionDocument: null, regionReplacementCount: 0 });
      const project = await snapshot();
      useConverterStore.setState({ ...DEFAULT_STATE });
      await registry.restore(project, { projectId: "physical", revisionId: "r", runtimeEpoch: 1 });
      expect(useConverterStore.getState()).toMatchObject({ aspectRatio: ratio, target_width_mm: 60, target_height_mm: 60 / ratio });
      let restored = useConverterStore.getState().imageFile!;
      const size = getSvgImageRotation(restored)!;
      expect(size.width).toBeCloseTo((angle === 180 ? 20 : 10) * 96 / 25.4, 12);
      expect(size.height).toBeCloseTo((angle === 180 ? 10 : 20) * 96 / 25.4, 12);
      expect(new Uint8Array(await restored.arrayBuffer())).toEqual(new Uint8Array(await rotated.arrayBuffer()));
      for (let remaining = angle; remaining < 360; remaining += 90) restored = await rotateImageFile(restored, "", 90);
      expect(new Uint8Array(await restored.arrayBuffer())).toEqual(new Uint8Array(await original.arrayBuffer()));
    });
  });

  it("restores the unrotated SVG source so opposite rotations remain lossless across project save", async () => {
    const original = new File(['<?xml version="1.0"?>\n<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="800" viewBox="0 0 120 80"><path d="M0 0H20V20Z"/></svg>'], "original.svg", { type: "image/svg+xml" });
    const rotated = await rotateImageFile(original, "", 90);
    useConverterStore.setState({ imageFile: rotated, sessionId: null, selectionDocument: null, regionReplacementCount: 0 });
    const project = await snapshot();
    expect(project.documents["converter.main"].payload.imageRotations).toEqual({ "converter.image": { version: 1, degrees: 90, source: "converter.original" } });

    useConverterStore.setState({ ...DEFAULT_STATE });
    await registry.restore(project, { projectId: "rotation", revisionId: "r", runtimeEpoch: 1 });
    const restored = useConverterStore.getState().imageFile!;
    const zero = await rotateImageFile(restored, "", 270);
    expect(new Uint8Array(await zero.arrayBuffer())).toEqual(new Uint8Array(await original.arrayBuffer()));
    const twice = await rotateImageFile(restored, "", 90);
    expect(new DOMParser().parseFromString(await twice.text(), "image/svg+xml").querySelectorAll("svg")).toHaveLength(2);
  });

  it("rejects inconsistent project rotation provenance before replacing the current document", async () => {
    const original = new File(['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 80"><path d="M0 0H20V20Z"/></svg>'], "original.svg", { type: "image/svg+xml" });
    useConverterStore.setState({ imageFile: await rotateImageFile(original, "", 90), sessionId: null, selectionDocument: null, regionReplacementCount: 0 });
    const project = await snapshot();
    project.documents["converter.main"].payload.imageRotations = { "converter.image": { version: 1, degrees: 180, source: "converter.original" } };
    const previous = useConverterStore.getState().imageFile;
    await expect(registry.restore(project, { projectId: "invalid", revisionId: "r", runtimeEpoch: 1 })).rejects.toThrow(/rotation source/i);
    expect(useConverterStore.getState().imageFile).toBe(previous);
    expect(convertPreview).not.toHaveBeenCalled();
  });

  it("keeps each rotated batch image tied to its source through archive restore and return to single-image mode", async () => {
    const source = new File(['<svg xmlns="http://www.w3.org/2000/svg" width="120.5" height="80.25"><path d="M0 0H20V20Z"/></svg>'], "source.svg", { type: "image/svg+xml" });
    const extra = new File(['<svg xmlns="http://www.w3.org/2000/svg" width="40" height="30"><rect width="40" height="30"/></svg>'], "extra.svg", { type: "image/svg+xml" });
    useConverterStore.setState({ imageFile: await rotateImageFile(source, "", 90), sessionId: null, selectionDocument: null, regionReplacementCount: 0 });
    useConverterStore.getState().handleFilesSelect([extra]);
    expect(useConverterStore.getState()).toMatchObject({ batchMode: true, imageFile: null });
    const project = await parseProject(await serializeProject(await snapshot()));
    await registry.restore(project, { projectId: "batch", revisionId: "r", runtimeEpoch: 1 });
    useConverterStore.getState().removeBatchFile(1);
    const restored = useConverterStore.getState().imageFile!;
    const original = await rotateImageFile(restored, "", 270);
    expect(new Uint8Array(await original.arrayBuffer())).toEqual(new Uint8Array(await source.arrayBuffer()));
    const twice = await rotateImageFile(restored, "", 90);
    expect(new DOMParser().parseFromString(await twice.text(), "image/svg+xml").querySelectorAll("svg")).toHaveLength(2);
  });

  it("stores a shared batch rotation source once and restores its File identity", async () => {
    const source = new File(['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 80"><path d="M0 0H20V20Z"/></svg>'], "shared.svg", { type: "image/svg+xml" });
    const first = await rotateImageFile(source, "", 90);
    const second = await rotateImageFile(source, "", 180);
    useConverterStore.setState({ imageFile: null, batchMode: true, batchFiles: [first, second], sessionId: null, selectionDocument: null, regionReplacementCount: 0 });
    const project = await snapshot();
    const rotations = project.documents["converter.main"].payload.imageRotations as Record<string, { source: string }>;
    expect(rotations["converter.batch-0"].source).toBe(rotations["converter.batch-1"].source);
    await registry.restore(project, { projectId: "batch-shared", revisionId: "r", runtimeEpoch: 1 });
    const [a, b] = useConverterStore.getState().batchFiles;
    expect(await rotateImageFile(a, "", 270)).toBe(await rotateImageFile(b, "", 180));
  });

  it("retains the active X2D spool on a different default printer without exporting other palettes", async () => {
    const deviceProfileId = "BambuStudio:bbl:bambu-lab-x2d:0.4";
    const palette = externalSpoolPaletteKey(useConverterStore.getState());
    useConverterStore.setState({ projectSettings: null });
    useSettingsStore.setState({ printerModel: "bambu-lab-x2d", deviceProfileId,
      externalSpoolSelections: { [palette]: "Ocean PLA", another: "Private material" } });
    const project = await snapshot();
    expect(JSON.stringify(project.documents)).not.toContain("Private material");
    useSettingsStore.setState({ ...DEFAULT_SETTINGS, externalSpoolSelections: { [palette]: "Home PLA" } });
    await registry.restore(project, { projectId: "p", revisionId: "r", runtimeEpoch: 1 });
    const state = useConverterStore.getState();
    const params = buildGenerateParams(state, useSettingsStore.getState(), buildConversionSourceParams(state)!, undefined, undefined);
    expect(params).toMatchObject({ device_profile_id: deviceProfileId, external_spool_material: "Ocean PLA" });
    expect(useSettingsStore.getState()).toMatchObject({ deviceProfileId: DEFAULT_SETTINGS.deviceProfileId,
      externalSpoolSelections: { [palette]: "Home PLA" } });
  });

  it("restores zero tolerance from a legacy project without changing global settings", async () => {
    const project = await snapshot();
    const settings = project.documents["converter.main"].payload.settings as Record<string, unknown>;
    delete settings.materialCam16UcsTolerance;
    settings.materialDeltaE00Tolerance = 0;
    await registry.restore(project, { projectId: "p", revisionId: "r", runtimeEpoch: 1 });
    expect(useConverterStore.getState().projectSettings?.materialCam16UcsTolerance).toBe(0);
    expect(useSettingsStore.getState().materialCam16UcsTolerance).toBe(DEFAULT_SETTINGS.materialCam16UcsTolerance);
    const saved = (await snapshot()).documents["converter.main"].payload.settings;
    expect(saved).toMatchObject({ materialCam16UcsTolerance: 0 });
    expect(saved).not.toHaveProperty("materialDeltaE00Tolerance");
  });

  it("migrates an old ordered edit once and resaves the authoritative current checkpoint", async () => {
    const project = await snapshot();
    const doc = project.documents["converter.main"];
    const current = doc.payload;
    doc.schemaVersion = 1;
    doc.payload = {
      schemaVersion: 1, recipe: current.recipe,
      source: { primaryAssetId: "converter.image", projectLutAssetId: "converter.lut" },
      modelSurface: { enabled: false, sourceAssetId: null, modelRotation: {}, placement: {} },
      spatialEdits: { editOrder: [{ kind: "global-remap", mapping: { "112233": "aabbcc" } }], selectedRegions: [], recipeOverrides: [] },
    };
    vi.mocked(replaceColorsBatch).mockResolvedValue({ preview_url: "/api/files/migrated" } as never);
    vi.mocked(mutateEditorSelection).mockResolvedValue(selection);
    await registry.restore(project, { projectId: "p", revisionId: "r", runtimeEpoch: 1 });
    expect(replaceColorsBatch).toHaveBeenCalledWith("fresh", [{ selectedColor: "#112233", replacementColor: "#aabbcc" }]);
    expect(restoreEditorProject).not.toHaveBeenCalled();
    expect(useConverterStore.getState().previewBaseImageUrl).toBe("/api/files/migrated");
    const resaved = await snapshot();
    expect(resaved.documents["converter.main"].schemaVersion).toBe(2);
    expect(resaved.documents["converter.main"].payload).not.toHaveProperty("spatialEdits");
    expect(resaved.assets["converter.editor"]).toBeDefined();
  });
  it("restores in an empty library, retains project settings, and saves subsequent edits", async () => {
    const project = await snapshot();
    expect(exportEditorProject).toHaveBeenCalledWith("source", 3, 2);
    expect(JSON.stringify(project.documents)).not.toContain("/api/files/");
    expect(new TextDecoder().decode(project.assets["converter.editor"].data)).toBe("current editor");
    useConverterStore.setState({ ...DEFAULT_STATE, lutList: [], lutListFull: [], bedSizes: [
      { label: "Bambu Lab H2D", printer_id: "bambu-h2d", width_mm: 350, height_mm: 320, is_default: false },
    ] });
    await registry.restore(project, { projectId: project.project.projectId, revisionId: project.project.revisionId, runtimeEpoch: 1 });
    const restored = useConverterStore.getState();
    expect(restored.previewBaseImageUrl).toBe("/api/files/edited");
    expect(restored.regionReplacementCount).toBe(1);
    expect(restored.selectionDocument?.selected_pixel_count).toBe(2);
    expect(restored.projectSettings?.nozzleSize).toBe("0.2");
    expect(restored.bed_label).toBe("Bambu Lab H2D");
    expect(useSettingsStore.getState().nozzleSize).toBe(DEFAULT_SETTINGS.nozzleSize);
    expect(convertPreview).toHaveBeenCalledWith(expect.any(File), expect.objectContaining({ svg_pixels_per_mm: 18 }), undefined, expect.objectContaining({ lut: expect.any(File) }));
    expect(await restored.projectLutFile!.text()).toBe("real LUT snapshot bytes");
    vi.mocked(exportEditorProject).mockResolvedValue(new File(["edited again"], "editor.json.gz", { type: "application/gzip" }));
    const resaved = await snapshot();
    expect(new TextDecoder().decode(resaved.assets["converter.editor"].data)).toBe("edited again");
    expect(resaved.assets["converter.lut"].sha256).toBe(project.assets["converter.lut"].sha256);
  });

  it("leaves the previous editor intact and releases a failed fresh session", async () => {
    const project = await snapshot();
    useConverterStore.setState({ sessionId: "keep-me", imagePreviewUrl: "blob:keep" });
    vi.mocked(restoreEditorProject).mockRejectedValue(new Error("source binding differs"));
    await expect(registry.restore(project, { projectId: "p", revisionId: "r", runtimeEpoch: 1 })).rejects.toThrow("source binding differs");
    expect(useConverterStore.getState().sessionId).toBe("keep-me");
    expect(useConverterStore.getState().imagePreviewUrl).toBe("blob:keep");
    expect(closeSession).toHaveBeenCalledWith("fresh");
  });

  it("prepares a model-only draft using a fresh model and face selection", async () => {
    useConverterStore.setState({ imageFile: null, sessionId: null, regionReplacementCount: 0, selectionDocument: null,
      modelSurfaceEnabled: true, modelSurfaceFile: new File(["mesh"], "model.stl"),
      modelSurfaceModelFileId: "old-model-id", modelSurfaceSelection: { face_indices: [7], seed_face_index: 7, face_count: 1 },
      modelSurfaceModelRotation: { x_deg: 10, y_deg: 20, z_deg: 30 },
      modelSurfacePlacement: { ...DEFAULT_STATE.modelSurfacePlacement, scale: 2 },
    });
    const project = await snapshot();
    expect(JSON.stringify(project.documents)).not.toContain("old-model-id");
    vi.mocked(uploadModelSurface).mockResolvedValue({ status: "ok", model_file_id: "fresh-model", summary: {} as never, surface_candidates: [], warnings: [] });
    vi.mocked(selectModelSurface).mockResolvedValue({ status: "ok", selection_id: "fresh-face", selection: { face_indices: [7], face_count: 1 }, footprint: {}, warnings: [] });
    await registry.restore(project, { projectId: "p", revisionId: "r", runtimeEpoch: 1 });
    expect(selectModelSurface).toHaveBeenCalledWith("fresh-model", {
      face_index: 7,
      include_same_plane_disconnected: false,
      angle_tolerance_deg: DEFAULT_STATE.modelSurfaceAngleToleranceDeg,
      plane_tolerance_mm: DEFAULT_STATE.modelSurfacePlaneToleranceMm,
      model_transform: { rotation_deg: { x: 10, y: 20, z: 30 } },
    });
    expect(useConverterStore.getState().modelSurfaceSelectionId).toBe("fresh-face");
    expect(useConverterStore.getState().modelSurfacePlacement.scale).toBe(2);
    expect(useConverterStore.getState().imageFile).toBeNull();
    expect(convertPreview).not.toHaveBeenCalled();
  });

  it("rejects stale preparation before publishing its session", async () => {
    const project = await snapshot();
    let current = true;
    vi.mocked(convertPreview).mockImplementation(async () => { current = false; return preview; });
    await expect(registry.restore(project, { projectId: "p", revisionId: "r", runtimeEpoch: 1, isCurrent: () => current })).rejects.toThrow("no longer current");
    expect(useConverterStore.getState().sessionId).toBe("source");
    expect(closeSession).toHaveBeenCalledWith("fresh");
  });
});

it.each([[null, 0], ["Brand/Red", 0], ["Blue", 1], ["Backing/White", 2]] as const)(
  "restores backing %s without changing the recipe palette", async (backing, index) => {
    const names = ["Brand/Red", "Blue"];
    useConverterStore.setState({ source_version: "material", selectedMaterialDirNames: names,
      materialBackingMaterialDirName: backing, materialDynamicLayerCountEnabled: true });
    vi.mocked(captureConverterResources).mockResolvedValue({ lut: null, materials: new File(["data"], "materials.zip") });
    const project = await snapshot();
    useConverterStore.setState({ ...DEFAULT_STATE });
    await registry.restore(project, { projectId: "materials", revisionId: "r", runtimeEpoch: 1 });
    const state = useConverterStore.getState();
    const [, params, , files] = vi.mocked(convertPreview).mock.calls[0];
    expect(files?.materials).toBe(state.projectMaterialArchiveFile);
    for (const request of [params, buildGenerateParams(state, useSettingsStore.getState(),
      buildConversionSourceParams(state)!, undefined, undefined)]) {
      expect(request).toMatchObject({ selected_materials: names, material_backing_material_index: index });
      if (index === 2) expect(request).toMatchObject({ material_backing_material_dir_name: backing });
    }
  },
);

it("validates independent backing when a draft has no preview to reopen", async () => {
  useConverterStore.setState({ sessionId: null, source_version: "material", selectedMaterialDirNames: ["Red"],
    materialBackingMaterialDirName: "Backing/White", selectionDocument: null, regionReplacementCount: 0 });
  vi.mocked(captureConverterResources).mockResolvedValue({ lut: null, materials: new File(["data"], "materials.zip") });
  const project = await snapshot();
  await registry.restore(project, { projectId: "draft", revisionId: "r", runtimeEpoch: 1 });
  expect(validateProjectMaterials).toHaveBeenCalledWith(expect.any(File), ["Red", "Backing/White"]);
  expect(convertPreview).not.toHaveBeenCalled();
});
