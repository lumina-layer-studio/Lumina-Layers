import { beforeEach, describe, expect, it, vi } from "vitest";
import { ColorMode, ModelingMode } from "../../api/types";
import {
  DEFAULT_STATE,
  useConverterStore,
} from "../../stores/converter";

const mocks = vi.hoisted(() => ({
  convertGenerate: vi.fn(),
  convertPreview: vi.fn(),
  uploadModelSurface: vi.fn(),
  selectModelSurface: vi.fn(),
  recomputeModelSurfaceCandidates: vi.fn(),
  fetchGradientGroups: vi.fn(),
  getGlbStatus: vi.fn(),
}));

vi.mock("../../api/converter", async () => {
  const actual = await vi.importActual<typeof import("../../api/converter")>(
    "../../api/converter",
  );
  return {
    ...actual,
    fetchExportMaterialSelection: vi.fn(async () => (await import("../../__tests__/fixtures/exportMaterialSelection")).READY_EXPORT_MATERIAL_SELECTION),
    convertGenerate: mocks.convertGenerate,
    convertPreview: mocks.convertPreview,
    uploadModelSurface: mocks.uploadModelSurface,
    selectModelSurface: mocks.selectModelSurface,
    recomputeModelSurfaceCandidates: mocks.recomputeModelSurfaceCandidates,
    fetchGradientGroups: mocks.fetchGradientGroups,
    getGlbStatus: mocks.getGlbStatus,
  };
});

vi.mock("../../api/lut", async () => {
  const actual = await vi.importActual<typeof import("../../api/lut")>(
    "../../api/lut",
  );
  return {
    ...actual,
    fetchSessionLutInfo: vi.fn().mockRejectedValue(new Error("not needed")),
  };
});

function resetStore(): void {
  useConverterStore.setState({
    ...DEFAULT_STATE,
    source_version: "legacy",
    lut_name: "default",
    imageFile: new File(["image"], "art.png", { type: "image/png" }),
    imagePreviewUrl: "blob:image",
    color_mode: ColorMode.FOUR_COLOR_RYBW,
    modeling_mode: ModelingMode.HIGH_FIDELITY,
  });
}

function previewResponse() {
  return {
    session_id: "session-1",
    status: "ok",
    message: "ok",
    preview_url: "/api/files/preview",
    preview_glb_url: null,
    palette: [],
    dimensions: { width: 20, height: 10 },
    warnings: [],
  };
}

function modelSurfaceFootprint() {
  return {
    bounds_width_mm: 20,
    bounds_height_mm: 10,
    frame: {
      origin: [0, 0, 1],
      normal: [0, 0, 1],
      u_axis: [1, 0, 0],
      v_axis: [0, 1, 0],
    },
    outer: [[-10, -5], [10, -5], [10, 5], [-10, 5], [-10, -5]],
    holes: [],
  };
}

function deferred<T>() {
  let resolve!: (value: T | PromiseLike<T>) => void;
  const promise = new Promise<T>((resolvePromise) => {
    resolve = resolvePromise;
  });
  return { promise, resolve };
}

describe("model surface overlay store flow", () => {
  beforeEach(() => {
    resetStore();
    mocks.convertGenerate.mockReset();
    mocks.convertPreview.mockReset();
    mocks.uploadModelSurface.mockReset();
    mocks.selectModelSurface.mockReset();
    mocks.fetchGradientGroups.mockReset();
    mocks.getGlbStatus.mockReset();
    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:model");
    vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => undefined);
  });

  it("uploads a model and stores the model surface file id", async () => {
    useConverterStore.setState({ backing_infill_density_percent: 20 });
    mocks.uploadModelSurface.mockResolvedValueOnce({
      status: "ok",
      model_file_id: "model-file-1",
      summary: {
        vertex_count: 8,
        face_count: 12,
        bounds_min_mm: [0, 0, 0],
        bounds_max_mm: [20, 10, 2],
        extents_mm: [20, 10, 2],
        is_watertight: true,
        is_winding_consistent: true,
        body_count: 1,
        unit_warning: null,
      },
      surface_candidates: [
        {
          id: "surface-4",
          face_index: 4,
          face_count: 2,
          area_mm2: 200,
          normal: [0, 0, 1],
          footprint: { area_mm2: 200 },
        },
      ],
      warnings: [],
    });

    const file = new File(["solid"], "plate.stl", {
      type: "application/octet-stream",
    });
    await useConverterStore.getState().uploadModelSurfaceFile(file);

    const state = useConverterStore.getState();
    expect(state.modelSurfaceEnabled).toBe(true);
    expect(state.backing_infill_density_percent).toBe(100);
    expect(state.modelSurfaceFile).toBe(file);
    expect(state.modelSurfaceModelFileId).toBe("model-file-1");
    expect(state.modelSurfaceSummary?.extents_mm).toEqual([20, 10, 2]);
    expect(state.modelSurfaceCandidates).toEqual([
      expect.objectContaining({ id: "surface-4", face_index: 4 }),
    ]);
  });

  it("keeps the source aspect ratio when a model is imported before Image.onload", async () => {
    const originalImage = globalThis.Image;
    const pendingImages: Array<{
      naturalWidth: number;
      naturalHeight: number;
      onload: (() => void) | null;
      onerror: (() => void) | null;
      src: string;
    }> = [];
    class DeferredImage {
      naturalWidth = 80;
      naturalHeight = 40;
      onload: (() => void) | null = null;
      onerror: (() => void) | null = null;
      private _src = "";

      get src(): string {
        return this._src;
      }

      set src(value: string) {
        this._src = value;
        pendingImages.push(this);
      }
    }
    Object.defineProperty(window, "Image", {
      configurable: true,
      writable: true,
      value: DeferredImage,
    });
    vi.stubGlobal("Image", DeferredImage);
    mocks.uploadModelSurface.mockResolvedValueOnce({
      status: "ok",
      model_file_id: "model-file-mixed-import",
      summary: null,
      surface_candidates: [],
      warnings: [],
    });

    try {
      const sourceFile = new File(["source"], "source.png", { type: "image/png" });
      const modelFile = new File(["solid"], "plate.stl", {
        type: "application/octet-stream",
      });

      useConverterStore.setState({ imageFile: null, imagePreviewUrl: null });
      useConverterStore.getState().handleFilesSelect([sourceFile]);
      const upload = useConverterStore.getState().uploadModelSurfaceFile(modelFile);

      expect(useConverterStore.getState().aspectRatio).toBeNull();
      expect(pendingImages).toHaveLength(1);

      pendingImages[0].onload?.();
      await upload;

      expect(useConverterStore.getState().imageFile).toBe(sourceFile);
      expect(useConverterStore.getState().aspectRatio).toBe(2);
    } finally {
      Object.defineProperty(window, "Image", {
        configurable: true,
        writable: true,
        value: originalImage,
      });
      vi.stubGlobal("Image", originalImage);
    }
  });

  it("clears the old aspect ratio before a replacement image finishes loading", () => {
    const originalImage = globalThis.Image;
    const pendingImages: Array<{
      naturalWidth: number;
      naturalHeight: number;
      onload: (() => void) | null;
      onerror: (() => void) | null;
      src: string;
    }> = [];
    class DeferredImage {
      naturalWidth = pendingImages.length === 0 ? 80 : 40;
      naturalHeight = pendingImages.length === 0 ? 40 : 80;
      onload: (() => void) | null = null;
      onerror: (() => void) | null = null;
      private _src = "";

      get src(): string {
        return this._src;
      }

      set src(value: string) {
        this._src = value;
        pendingImages.push(this);
      }
    }
    Object.defineProperty(window, "Image", {
      configurable: true,
      writable: true,
      value: DeferredImage,
    });
    vi.stubGlobal("Image", DeferredImage);

    try {
      const firstFile = new File(["first"], "first.png", { type: "image/png" });
      const secondFile = new File(["second"], "second.png", { type: "image/png" });

      useConverterStore.getState().setImageFile(firstFile);
      pendingImages[0].onload?.();
      expect(useConverterStore.getState().aspectRatio).toBe(2);

      useConverterStore.getState().setImageFile(secondFile);
      expect(useConverterStore.getState().aspectRatio).toBeNull();

      pendingImages[0].onload?.();
      expect(useConverterStore.getState().aspectRatio).toBeNull();

      pendingImages[1].onload?.();
      expect(useConverterStore.getState().imageFile).toBe(secondFile);
      expect(useConverterStore.getState().aspectRatio).toBe(0.5);
    } finally {
      Object.defineProperty(window, "Image", {
        configurable: true,
        writable: true,
        value: originalImage,
      });
      vi.stubGlobal("Image", originalImage);
    }
  });

  it.each([
    {
      label: "artwork placement",
      mutate: async () => {
        useConverterStore.getState().updateModelSurfacePlacement({
          offset_y_mm: 2,
          scale: 1.25,
        });
      },
    },
    {
      label: "source image",
      mutate: async () => {
        useConverterStore.getState().setImageFile(
          new File(["replacement"], "replacement.png", { type: "image/png" }),
        );
      },
    },
    {
      label: "model file",
      mutate: async () => {
        mocks.uploadModelSurface.mockResolvedValueOnce({
          status: "ok",
          model_file_id: "model-file-next",
          summary: null,
          surface_candidates: [],
          warnings: [],
        });
        await useConverterStore.getState().uploadModelSurfaceFile(
          new File(["solid"], "replacement.stl", { type: "application/octet-stream" }),
        );
      },
    },
    {
      label: "selected face",
      mutate: async () => {
        mocks.selectModelSurface.mockResolvedValueOnce({
          status: "ok",
          selection_id: "selection-next",
          selection: { face_indices: [2], face_count: 1 },
          footprint: modelSurfaceFootprint(),
          warnings: [],
        });
        await useConverterStore.getState().selectModelSurfaceFace(2, "surface-next");
      },
    },
  ])("rejects a late preview after changing $label", async ({ mutate }) => {
    const imageFile = new File(["image"], "art.png", { type: "image/png" });
    useConverterStore.setState({
      imageFile,
      imagePreviewUrl: "blob:image",
      aspectRatio: 2,
      source_version: "legacy",
      lut_name: "default",
      lut_names: ["default"],
      enableCrop: false,
      cropModalOpen: false,
      batchFiles: [],
      batchMode: false,
      modelSurfaceEnabled: true,
      modelSurfaceModelFileId: "model-file-1",
      modelSurfaceFile: new File(["solid"], "plate.stl"),
      modelSurfaceSelectionId: "selection-1",
      modelSurfaceSelection: { face_indices: [0], face_count: 1 },
      modelSurfaceFootprint: modelSurfaceFootprint(),
      sessionId: null,
      previewImageUrl: null,
      previewGlbUrl: null,
      isLoading: false,
    } as never);

    const pending = deferred<ReturnType<typeof previewResponse>>();
    mocks.convertPreview.mockReturnValueOnce(pending.promise);
    const request = useConverterStore.getState().submitPreview();
    expect(mocks.convertPreview).toHaveBeenCalledOnce();

    await mutate();
    pending.resolve({
      ...previewResponse(),
      session_id: "stale-session",
      preview_url: "/api/files/stale-preview",
    });
    await request;

    expect(useConverterStore.getState().sessionId).toBeNull();
    expect(useConverterStore.getState().previewImageUrl).toBeNull();
    expect(useConverterStore.getState().previewGlbUrl).toBeNull();
  });

  it("commits the newer preview and rejects the older response when responses return out of order", async () => {
    const imageFile = new File(["image"], "art.png", { type: "image/png" });
    useConverterStore.setState({
      imageFile,
      imagePreviewUrl: "blob:image",
      aspectRatio: 2,
      source_version: "legacy",
      lut_name: "default",
      lut_names: ["default"],
      enableCrop: false,
      cropModalOpen: false,
      batchFiles: [],
      batchMode: false,
      sessionId: null,
      previewImageUrl: null,
      previewGlbUrl: null,
      isLoading: false,
    } as never);
    const first = deferred<ReturnType<typeof previewResponse>>();
    const second = deferred<ReturnType<typeof previewResponse>>();
    mocks.convertPreview
      .mockReturnValueOnce(first.promise)
      .mockReturnValueOnce(second.promise);

    const firstRequest = useConverterStore.getState().submitPreview();
    const secondRequest = useConverterStore.getState().submitPreview();
    expect(mocks.convertPreview).toHaveBeenCalledTimes(2);

    second.resolve({ ...previewResponse(), session_id: "session-b", preview_url: "/api/files/b" });
    await secondRequest;
    first.resolve({ ...previewResponse(), session_id: "session-a", preview_url: "/api/files/a" });
    await firstRequest;

    expect(useConverterStore.getState().sessionId).toBe("session-b");
    expect(useConverterStore.getState().previewImageUrl).toBe("/api/files/b");
  });

  it("ignores surface selection while the model upload is still pending", async () => {
    useConverterStore.setState({
      modelSurfaceEnabled: true,
      modelSurfaceFile: new File(["solid"], "plate.stl"),
      modelSurfaceLoading: true,
      modelSurfaceModelFileId: null,
      modelSurfaceError: null,
    } as never);

    await useConverterStore.getState().selectModelSurfaceFace(4, "surface-4");

    expect(mocks.selectModelSurface).not.toHaveBeenCalled();
    expect(useConverterStore.getState().modelSurfaceError).toBeNull();
  });

  it("selects a model face and sends surface config with preview", async () => {
    const selection = { face_indices: [0, 1], face_count: 2 };
    const footprint = {
      bounds_width_mm: 20,
      bounds_height_mm: 10,
      frame: {
        origin: [0, 0, 1],
        normal: [0, 0, 1],
        u_axis: [1, 0, 0],
        v_axis: [0, 1, 0],
      },
      outer: [[-10, -5], [10, -5], [10, 5], [-10, 5], [-10, -5]],
      holes: [],
    };
    mocks.selectModelSurface.mockResolvedValueOnce({
      status: "ok",
      selection_id: "selection-1",
      selection,
      footprint,
      warnings: [],
    });
    mocks.convertPreview.mockResolvedValueOnce(previewResponse());
    mocks.fetchGradientGroups.mockResolvedValueOnce({ groups: [] });

    useConverterStore.setState({
      modelSurfaceEnabled: true,
      modelSurfaceModelFileId: "model-file-1",
      modelSurfaceFile: new File(["solid"], "plate.stl"),
      modelSurfaceModelRotation: {
        x_deg: 10,
        y_deg: 20,
        z_deg: 30,
      },
    } as never);

    await useConverterStore.getState().selectModelSurfaceFace(4, "surface-4");
    await useConverterStore.getState().submitPreview();

    expect(mocks.selectModelSurface).toHaveBeenCalledWith("model-file-1", {
      face_index: 4,
      candidate_id: "surface-4",
      model_transform: {
        rotation_deg: {
          x: 10,
          y: 20,
          z: 30,
        },
      },
    });
    const [, params] = mocks.convertPreview.mock.calls[0];
    expect(params.surface_model_file_id).toBe("model-file-1");
    expect(JSON.parse(params.surface_selection_json)).toEqual(selection);
    expect(JSON.parse(params.surface_footprint_json)).toEqual(footprint);
    expect(JSON.parse(params.surface_placement_json)).toEqual({
      mode: "edge_to_edge",
      offset_x_mm: 0,
      offset_y_mm: 0,
      scale: 1,
      rotation_deg: 0,
      inset_mm: 0,
    });
    expect(JSON.parse(params.surface_model_transform_json)).toEqual({
      rotation_deg: {
        x: 10,
        y: 20,
        z: 30,
      },
    });
  });

  it("uses the latest model rotation when previewing after a selected face is rotated", async () => {
    const selection = { face_indices: [0, 1], face_count: 2 };
    const footprint = {
      bounds_width_mm: 20,
      bounds_height_mm: 10,
      frame: {
        origin: [0, 0, 1],
        normal: [0, 0, 1],
        u_axis: [1, 0, 0],
        v_axis: [0, 1, 0],
      },
      outer: [[-10, -5], [10, -5], [10, 5], [-10, 5], [-10, -5]],
      holes: [],
    };
    mocks.selectModelSurface.mockResolvedValueOnce({
      status: "ok",
      selection_id: "selection-1",
      selection,
      footprint,
      warnings: [],
    });
    mocks.convertPreview.mockResolvedValueOnce(previewResponse());
    mocks.fetchGradientGroups.mockResolvedValueOnce({ groups: [] });

    useConverterStore.setState({
      modelSurfaceEnabled: true,
      modelSurfaceModelFileId: "model-file-1",
      modelSurfaceFile: new File(["solid"], "plate.stl"),
    } as never);

    await useConverterStore.getState().selectModelSurfaceFace(4, "surface-4");
    useConverterStore.getState().updateModelSurfaceModelRotation({ x_deg: 45 });
    await useConverterStore.getState().submitPreview();

    const [, params] = mocks.convertPreview.mock.calls[0];
    expect(JSON.parse(params.surface_model_transform_json)).toEqual({
      rotation_deg: {
        x: 45,
        y: 0,
        z: 0,
      },
    });
  });

  it("uses the latest artwork placement when previewing after the artwork is adjusted", async () => {
    const selection = { face_indices: [0, 1], face_count: 2 };
    const footprint = {
      bounds_width_mm: 20,
      bounds_height_mm: 10,
      frame: {
        origin: [0, 0, 1],
        normal: [0, 0, 1],
        u_axis: [1, 0, 0],
        v_axis: [0, 1, 0],
      },
      outer: [[-10, -5], [10, -5], [10, 5], [-10, 5], [-10, -5]],
      holes: [],
    };
    mocks.selectModelSurface.mockResolvedValueOnce({
      status: "ok",
      selection_id: "selection-1",
      selection,
      footprint,
      warnings: [],
    });
    mocks.convertPreview.mockResolvedValueOnce(previewResponse());
    mocks.fetchGradientGroups.mockResolvedValueOnce({ groups: [] });

    useConverterStore.setState({
      modelSurfaceEnabled: true,
      modelSurfaceModelFileId: "model-file-1",
      modelSurfaceFile: new File(["solid"], "plate.stl"),
    } as never);

    await useConverterStore.getState().selectModelSurfaceFace(4, "surface-4");
    useConverterStore.getState().updateModelSurfacePlacement({
      offset_x_mm: 3,
      offset_y_mm: -2,
      scale: 1.5,
      rotation_deg: 25,
      inset_mm: 1,
    });
    await useConverterStore.getState().submitPreview();

    const [, params] = mocks.convertPreview.mock.calls[0];
    expect(JSON.parse(params.surface_placement_json)).toEqual({
      mode: "edge_to_edge",
      offset_x_mm: 3,
      offset_y_mm: -2,
      scale: 1.5,
      rotation_deg: 25,
      inset_mm: 1,
    });
  });

  it("sends the selected surface, artwork placement, and model rotation with final 3MF generation", async () => {
    const selection = { face_indices: [0, 1], face_count: 2 };
    const footprint = {
      bounds_width_mm: 20,
      bounds_height_mm: 10,
      frame: {
        origin: [0, 0, 1],
        normal: [0, 0, 1],
        u_axis: [1, 0, 0],
        v_axis: [0, 1, 0],
      },
      outer: [[-10, -5], [10, -5], [10, 5], [-10, 5], [-10, -5]],
      holes: [],
    };
    mocks.convertGenerate.mockResolvedValueOnce({
      status: "ok",
      message: "generated",
      download_url: "/api/files/surface-output.3mf",
      preview_3d_url: "/api/files/surface-output.glb",
    });

    useConverterStore.setState({
      sessionId: "session-1",
      modelSurfaceEnabled: true,
      modelSurfaceModelFileId: "model-file-1",
      modelSurfaceFile: new File(["solid"], "plate.stl"),
      modelSurfaceSelectionId: "selection-1",
      modelSurfaceSelection: selection,
      modelSurfaceFootprint: footprint,
      modelSurfacePlacement: {
        mode: "edge_to_edge",
        offset_x_mm: 3,
        offset_y_mm: -2,
        scale: 1.5,
        rotation_deg: 25,
        inset_mm: 1,
      },
      modelSurfaceModelRotation: {
        x_deg: 10,
        y_deg: 20,
        z_deg: 30,
      },
    } as never);

    await useConverterStore.getState().submitGenerate();

    expect(mocks.convertGenerate).toHaveBeenCalledTimes(1);
    const [, params] = mocks.convertGenerate.mock.calls[0];
    expect(params.surface_model_file_id).toBe("model-file-1");
    expect(JSON.parse(params.surface_selection_json)).toEqual(selection);
    expect(JSON.parse(params.surface_footprint_json)).toEqual(footprint);
    expect(JSON.parse(params.surface_placement_json)).toEqual({
      mode: "edge_to_edge",
      offset_x_mm: 3,
      offset_y_mm: -2,
      scale: 1.5,
      rotation_deg: 25,
      inset_mm: 1,
    });
    expect(JSON.parse(params.surface_model_transform_json)).toEqual({
      rotation_deg: {
        x: 10,
        y: 20,
        z: 30,
      },
    });
  });

  it("resets artwork placement when selecting a different surface face", async () => {
    const selection = { face_indices: [2, 3], face_count: 2 };
    const footprint = {
      bounds_width_mm: 40,
      bounds_height_mm: 20,
      frame: {
        origin: [0, 0, 1],
        normal: [0, 0, 1],
        u_axis: [1, 0, 0],
        v_axis: [0, 1, 0],
      },
      outer: [[-20, -10], [20, -10], [20, 10], [-20, 10], [-20, -10]],
      holes: [],
    };
    mocks.selectModelSurface.mockResolvedValueOnce({
      status: "ok",
      selection_id: "selection-2",
      selection,
      footprint,
      warnings: [],
    });

    useConverterStore.setState({
      modelSurfaceEnabled: true,
      modelSurfaceModelFileId: "model-file-1",
      modelSurfaceFile: new File(["solid"], "plate.stl"),
      modelSurfaceSelectionId: "selection-1",
      modelSurfacePlacement: {
        mode: "inset",
        offset_x_mm: 9,
        offset_y_mm: 5,
        scale: 1.8,
        rotation_deg: 30,
        inset_mm: 2,
      },
    } as never);

    await useConverterStore.getState().selectModelSurfaceFace(8, "surface-8");

    expect(useConverterStore.getState().modelSurfacePlacement).toEqual({
      mode: "edge_to_edge",
      offset_x_mm: 0,
      offset_y_mm: 0,
      scale: 1,
      rotation_deg: 0,
      inset_mm: 0,
    });
  });

  it("invalidates the stale preview session when artwork placement changes", () => {
    useConverterStore.setState({
      sessionId: "stale-session",
      previewImageUrl: "/api/files/stale-preview.png",
      originalPreviewUrl: "/api/files/stale-original.png",
      previewGlbUrl: "/api/files/stale-preview.glb",
      modelUrl: "/api/files/stale-model.glb",
      downloadUrl: "/api/files/stale.3mf",
      threemfDiskPath: "/tmp/stale.3mf",
      palette: [{ quantized_hex: "ff0000" }],
    } as never);

    useConverterStore.getState().updateModelSurfacePlacement({
      offset_x_mm: 4,
      scale: 1.25,
      rotation_deg: 12,
    });

    const state = useConverterStore.getState();
    expect(state.modelSurfacePlacement).toMatchObject({
      offset_x_mm: 4,
      scale: 1.25,
      rotation_deg: 12,
    });
    expect(state.sessionId).toBeNull();
    expect(state.previewImageUrl).toBeNull();
    expect(state.originalPreviewUrl).toBeNull();
    expect(state.previewGlbUrl).toBeNull();
    expect(state.modelUrl).toBeNull();
    expect(state.downloadUrl).toBeNull();
    expect(state.threemfDiskPath).toBeNull();
    expect(state.palette).toEqual([]);
  });

  it("resets artwork placement to edge-to-edge fit when replacing the artwork image", () => {
    useConverterStore.setState({
      modelSurfaceEnabled: true,
      modelSurfaceSelectionId: "selection-1",
      modelSurfaceFootprint: {
        bounds_width_mm: 200,
        bounds_height_mm: 200,
      },
      modelSurfacePlacement: {
        mode: "inset",
        offset_x_mm: 18,
        offset_y_mm: -9,
        scale: 2.25,
        rotation_deg: 37,
        inset_mm: 4,
      },
      sessionId: "stale-session",
      previewImageUrl: "/api/files/stale-preview.png",
      downloadUrl: "/api/files/stale.3mf",
    } as never);

    const nextImage = new File(["next"], "next-art.png", { type: "image/png" });
    useConverterStore.getState().setImageFile(nextImage);

    const state = useConverterStore.getState();
    expect(state.imageFile).toBe(nextImage);
    expect(state.modelSurfacePlacement).toEqual({
      mode: "edge_to_edge",
      offset_x_mm: 0,
      offset_y_mm: 0,
      scale: 1,
      rotation_deg: 0,
      inset_mm: 0,
    });
    expect(state.sessionId).toBeNull();
    expect(state.previewImageUrl).toBeNull();
    expect(state.downloadUrl).toBeNull();
  });

  it("resets artwork placement when loading a vectorized SVG into the surface flow", () => {
    useConverterStore.setState({
      modelSurfaceEnabled: true,
      modelSurfacePlacement: {
        mode: "inset",
        offset_x_mm: -7,
        offset_y_mm: 13,
        scale: 0.45,
        rotation_deg: -22,
        inset_mm: 3,
      },
      sessionId: "stale-session",
      previewImageUrl: "/api/files/stale-preview.png",
      downloadUrl: "/api/files/stale.3mf",
    } as never);

    const svgFile = new File(["<svg/>"], "vectorized.svg", { type: "image/svg+xml" });
    useConverterStore.getState().loadVectorizedSvgIntoConverter(svgFile);

    const state = useConverterStore.getState();
    expect(state.imageFile).toBe(svgFile);
    expect(state.modelSurfacePlacement).toEqual({
      mode: "edge_to_edge",
      offset_x_mm: 0,
      offset_y_mm: 0,
      scale: 1,
      rotation_deg: 0,
      inset_mm: 0,
    });
    expect(state.sessionId).toBeNull();
    expect(state.previewImageUrl).toBeNull();
    expect(state.downloadUrl).toBeNull();
  });

  it("invalidates the stale preview session when model rotation changes", () => {
    useConverterStore.setState({
      sessionId: "stale-session",
      previewImageUrl: "/api/files/stale-preview.png",
      originalPreviewUrl: "/api/files/stale-original.png",
      previewGlbUrl: "/api/files/stale-preview.glb",
      modelUrl: "/api/files/stale-model.glb",
      downloadUrl: "/api/files/stale.3mf",
      threemfDiskPath: "/tmp/stale.3mf",
      palette: [{ quantized_hex: "ff0000" }],
    } as never);

    useConverterStore.getState().updateModelSurfaceModelRotation({
      x_deg: 15,
      y_deg: 30,
      z_deg: 45,
    });

    const state = useConverterStore.getState();
    expect(state.modelSurfaceModelRotation).toEqual({
      x_deg: 15,
      y_deg: 30,
      z_deg: 45,
    });
    expect(state.sessionId).toBeNull();
    expect(state.previewImageUrl).toBeNull();
    expect(state.originalPreviewUrl).toBeNull();
    expect(state.previewGlbUrl).toBeNull();
    expect(state.modelUrl).toBeNull();
    expect(state.downloadUrl).toBeNull();
    expect(state.threemfDiskPath).toBeNull();
    expect(state.palette).toEqual([]);
  });

  it("P1-8: discards stale 6-deg tolerance failure after 7-deg recompute succeeds", async () => {
    useConverterStore.setState({
      modelSurfaceEnabled: true,
      modelSurfaceModelFileId: "model-file-race",
      modelSurfaceFile: new File(["solid"], "race.stl"),
      modelSurfaceCandidates: [],
      modelSurfaceError: null,
      error: null,
    } as never);

    let rejectDeg6!: (err: unknown) => void;
    const deg6Promise = new Promise<{
      status: string;
      model_file_id: string;
      angle_tolerance_deg: number;
      plane_tolerance_mm: number;
      surface_candidates: Array<{ id: string }>;
    }>((_resolve, reject) => {
      rejectDeg6 = reject;
    });
    const deg7 = deferred<{
      status: string;
      model_file_id: string;
      angle_tolerance_deg: number;
      plane_tolerance_mm: number;
      surface_candidates: Array<{ id: string }>;
    }>();
    mocks.recomputeModelSurfaceCandidates
      .mockReturnValueOnce(deg6Promise)
      .mockReturnValueOnce(deg7.promise);

    const req6 = useConverterStore.getState().setModelSurfaceTolerances({ angleToleranceDeg: 6 });
    const req7 = useConverterStore.getState().setModelSurfaceTolerances({ angleToleranceDeg: 7 });

    deg7.resolve({
      status: "ok",
      model_file_id: "model-file-race",
      angle_tolerance_deg: 7,
      plane_tolerance_mm: 0.25,
      surface_candidates: [{ id: "surface-7deg" }],
    });
    await req7;

    rejectDeg6(new Error("stale 6-deg network failure"));
    await req6;

    const state = useConverterStore.getState();
    expect(state.modelSurfaceAngleToleranceDeg).toBe(7);
    expect(state.modelSurfaceCandidates).toEqual([{ id: "surface-7deg" }]);
    expect(state.modelSurfaceError).toBeNull();
    expect(state.error).toBeNull();
    expect(state.modelSurfaceRecomputingCandidates).toBe(false);
  });

  it("P1-8: discards stale 5-deg selection that resolves after 7-deg tolerance recompute", async () => {
    useConverterStore.setState({
      modelSurfaceEnabled: true,
      modelSurfaceModelFileId: "model-file-race-2",
      modelSurfaceFile: new File(["solid"], "race2.stl"),
      modelSurfaceCandidates: [{ id: "surface-old" }],
      modelSurfaceSelectionId: null,
      modelSurfaceError: null,
      error: null,
    } as never);

    const pendingSelect = deferred<{
      status: string;
      selection_id: string;
      selection: { face_indices: number[]; face_count: number };
      footprint: ReturnType<typeof modelSurfaceFootprint>;
      warnings: string[];
    }>();
    const pendingRecompute = deferred<{
      status: string;
      model_file_id: string;
      angle_tolerance_deg: number;
      plane_tolerance_mm: number;
      surface_candidates: Array<{ id: string }>;
    }>();
    mocks.selectModelSurface.mockReturnValueOnce(pendingSelect.promise);
    mocks.recomputeModelSurfaceCandidates.mockReturnValueOnce(pendingRecompute.promise);

    const selectReq = useConverterStore.getState().selectModelSurfaceFace(0, "surface-old");
    const tolReq = useConverterStore.getState().setModelSurfaceTolerances({ angleToleranceDeg: 7 });

    // Clicking a stale candidate while recomputing must be ignored.
    await useConverterStore.getState().selectModelSurfaceFace(1, "surface-old");
    expect(mocks.selectModelSurface).toHaveBeenCalledTimes(1);

    pendingRecompute.resolve({
      status: "ok",
      model_file_id: "model-file-race-2",
      angle_tolerance_deg: 7,
      plane_tolerance_mm: 0.25,
      surface_candidates: [{ id: "surface-new-7" }],
    });
    await tolReq;

    pendingSelect.resolve({
      status: "ok",
      selection_id: "stale-selection-5deg",
      selection: { face_indices: [0], face_count: 1 },
      footprint: modelSurfaceFootprint(),
      warnings: [],
    });
    await selectReq;

    const state = useConverterStore.getState();
    expect(state.modelSurfaceCandidates).toEqual([{ id: "surface-new-7" }]);
    expect(state.modelSurfaceSelectionId).toBeNull();
    expect(state.modelSurfaceSelecting).toBe(false);
    expect(state.modelSurfaceRecomputingCandidates).toBe(false);
  });

  it("P1-8: rolls back tolerances when recompute fails so stale candidate never submits with failed tolerance", async () => {
    useConverterStore.setState({
      modelSurfaceEnabled: true,
      modelSurfaceModelFileId: "model-file-rollback",
      modelSurfaceFile: new File(["solid"], "rollback.stl"),
      modelSurfaceCandidates: [{ id: "surface-0", face_count: 2 }],
      modelSurfaceAngleToleranceDeg: 5,
      modelSurfacePlaneToleranceMm: 0.25,
      modelSurfaceRecomputingCandidates: false,
      modelSurfaceSelecting: false,
      modelSurfaceError: null,
      error: null,
    } as never);

    mocks.recomputeModelSurfaceCandidates.mockRejectedValueOnce(new Error("recompute failed"));
    await useConverterStore.getState().setModelSurfaceTolerances({ angleToleranceDeg: 7 });

    const afterFail = useConverterStore.getState();
    expect(afterFail.modelSurfaceRecomputingCandidates).toBe(false);
    expect(afterFail.modelSurfaceAngleToleranceDeg).toBe(5);
    expect(afterFail.modelSurfacePlaneToleranceMm).toBe(0.25);
    expect(afterFail.modelSurfaceCandidates).toEqual([{ id: "surface-0", face_count: 2 }]);
    expect(afterFail.modelSurfaceError).toBeTruthy();

    mocks.selectModelSurface.mockResolvedValueOnce({
      status: "ok",
      selection_id: "sel-5deg",
      selection: { face_indices: [0, 1], face_count: 2 },
      footprint: modelSurfaceFootprint(),
      warnings: [],
    });
    await useConverterStore.getState().selectModelSurfaceFace(0, "surface-0");
    expect(mocks.selectModelSurface).toHaveBeenCalledTimes(1);
    const selectPayload = mocks.selectModelSurface.mock.calls[0]?.[1] as Record<string, unknown>;
    expect(selectPayload.candidate_id).toBe("surface-0");
    expect(selectPayload.angle_tolerance_deg).toBeUndefined();
  });

  it("P1-8: rolls back to last committed tolerance when a superseded recompute is followed by a failed recompute", async () => {
    useConverterStore.setState({
      modelSurfaceEnabled: true,
      modelSurfaceModelFileId: "model-file-rollback-chain",
      modelSurfaceFile: new File(["solid"], "chain.stl"),
      modelSurfaceCandidates: [{ id: "surface-0", face_count: 2 }],
      modelSurfaceAngleToleranceDeg: 5,
      modelSurfacePlaneToleranceMm: 0.25,
      modelSurfaceRecomputingCandidates: false,
      modelSurfaceSelecting: false,
      modelSurfaceError: null,
      error: null,
    } as never);

    const pendingSix = deferred<{
      status: string;
      model_file_id: string;
      angle_tolerance_deg: number;
      plane_tolerance_mm: number;
      surface_candidates: Array<{ id: string }>;
    }>();
    mocks.recomputeModelSurfaceCandidates
      .mockReturnValueOnce(pendingSix.promise)
      .mockRejectedValueOnce(new Error("7 deg failed"));

    const req6 = useConverterStore.getState().setModelSurfaceTolerances({ angleToleranceDeg: 6 });
    const req7 = useConverterStore.getState().setModelSurfaceTolerances({ angleToleranceDeg: 7 });
    await req7;

    expect(useConverterStore.getState().modelSurfaceAngleToleranceDeg).toBe(5);
    expect(useConverterStore.getState().modelSurfaceRecomputingCandidates).toBe(false);

    pendingSix.resolve({
      status: "ok",
      model_file_id: "model-file-rollback-chain",
      angle_tolerance_deg: 6,
      plane_tolerance_mm: 0.25,
      surface_candidates: [{ id: "surface-6" }],
    });
    await req6;
    expect(useConverterStore.getState().modelSurfaceAngleToleranceDeg).toBe(5);
    expect(useConverterStore.getState().modelSurfaceCandidates).toEqual([
      { id: "surface-0", face_count: 2 },
    ]);
  });

  it("P2-15: maps new model-surface error codes through errorDetails localization", async () => {
    const { apiErrorToVisibleMessage } = await import("../../api/errorDetails");
    for (const code of [
      "model_surface_no_planar_region",
      "model_surface_area_too_small",
      "model_surface_invalid_face_index",
      "model_surface_multi_island_unsupported",
    ]) {
      const msg = apiErrorToVisibleMessage(
        { response: { status: 422, data: { detail: { error: code, message: "fallback" } } } },
        "fallback",
      );
      expect(msg).not.toBe("fallback");
      expect(msg.length).toBeGreaterThan(5);
    }
  });
});
