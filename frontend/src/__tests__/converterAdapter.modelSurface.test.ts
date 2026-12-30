import { beforeEach, describe, expect, it, vi } from "vitest";
import * as converterApi from "../api/converter";
import {
  createConverterProjectAdapter,
  getCachedFileSha256,
  type ConverterPayload,
} from "../project/adapters/converterAdapter";
import { DEFAULT_STATE, useConverterStore } from "../stores/converter";
import {
  PROJECT_CONTAINER_VERSION,
  PROJECT_FORMAT,
  PROJECT_SCHEMA_VERSION,
  type JsonObject,
  type ProjectAsset,
  type ProjectSnapshot,
} from "../project/types";

const converterAdapter = createConverterProjectAdapter();

vi.mock("../api/converter", async () => {
  const actual = await vi.importActual<typeof import("../api/converter")>("../api/converter");
  return {
    ...actual,
    uploadModelSurface: vi.fn(),
    selectModelSurface: vi.fn(),
    recomputeModelSurfaceCandidates: vi.fn(),
  };
});

function buildSnapshot(payload: ConverterPayload, modelAsset: ProjectAsset): ProjectSnapshot {
  return {
    manifest: {
      format: PROJECT_FORMAT,
      containerVersion: PROJECT_CONTAINER_VERSION,
      schemaVersion: PROJECT_SCHEMA_VERSION,
      projectId: "proj-test",
      revisionId: "rev-1",
      name: "Test Project",
      workflowKinds: ["converter"],
      createdAt: "2026-12-19T00:00:00Z",
      modifiedAt: "2026-12-19T00:00:00Z",
      entryDocumentId: "converter.main",
      documents: [
        {
          documentId: "converter.main",
          kind: "converter",
          schemaVersion: 2,
          path: "documents/converter.main.json",
        },
      ],
      resources: [],
      thumbnail: null,
      requiredCapabilities: ["converter.recipe-v5"],
      degradedFields: [],
      warnings: [],
    },
    documents: {
      "converter.main": {
        documentId: "converter.main",
        kind: "converter",
        schemaVersion: 2,
        payload: payload as unknown as JsonObject,
        inputRevisionIds: [],
        resourceRefs: [modelAsset.assetId],
        requiredCapabilities: ["converter.recipe-v5"],
      },
    },
    assets: {
      [modelAsset.assetId]: modelAsset,
    },
    project: {
      name: "Test Project",
      activeWorkspace: "converter",
      notes: "",
    },
    thumbnail: null,
  } as unknown as ProjectSnapshot;
}

describe("converterAdapter model-surface save/reopen (P1-2)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useConverterStore.setState({ ...DEFAULT_STATE });
  });

  it.each([2, 1])("checks original seed and tolerances with %i restored faces", async (faceCount) => {
    const modelFile = new File(["solid two"], "two.stl", {
      type: "application/octet-stream",
    });
    useConverterStore.setState({
      ...DEFAULT_STATE,
      modelSurfaceEnabled: true,
      modelSurfaceFile: modelFile,
      modelSurfaceModelFileId: "model-orig",
      modelSurfaceAngleToleranceDeg: 10,
      modelSurfacePlaneToleranceMm: 2,
      modelSurfaceSelection: {
        face_indices: [12, 14], // cleaned indices shifted by -1
        normal: [-1, 0, 0],
        plane_origin: [25, 0, 0],
        area_mm2: 100,
        face_count: 2,
        seed_mode: "face",
        seed_face_index: 13, // original uncleaned face index
        candidate_id: null,
        angle_tolerance_deg: 10,
        plane_tolerance_mm: 2,
      },
    });

    const captured = await converterAdapter.capture();
    const payload = captured.document.payload as unknown as ConverterPayload;
    expect(payload.model.faceIndex).toBe(13);
    expect(payload.model.angleToleranceDeg).toBe(10);
    expect(payload.model.planeToleranceMm).toBe(2);
    expect(payload.model.selectionSeed).toMatchObject({
      version: 1,
      mode: "face",
      seedFaceIndex: 13,
      candidateId: null,
      angleToleranceDeg: 10,
      planeToleranceMm: 2,
      expectedFaceCount: 2,
      expectedAreaMm2: 100,
      expectedNormal: [-1, 0, 0],
    });

    vi.mocked(converterApi.uploadModelSurface).mockResolvedValueOnce({
      status: "ok",
      model_file_id: "model-reopened",
      summary: {
        vertex_count: 16,
        face_count: 24,
        bounds_min_mm: [-5, -5, -5],
        bounds_max_mm: [35, 5, 5],
        extents_mm: [40, 10, 10],
        is_watertight: true,
        is_winding_consistent: true,
        body_count: 2,
        unit_warning: null,
        cleanup: {
          welded_vertices: 0,
          removed_degenerate_faces: 1,
          repaired_winding: false,
        },
      },
      surface_candidates: [],
      warnings: [],
    });
    vi.mocked(converterApi.recomputeModelSurfaceCandidates).mockResolvedValueOnce({
      status: "ok",
      model_file_id: "model-reopened",
      angle_tolerance_deg: 10,
      plane_tolerance_mm: 2,
      surface_candidates: [],
    });
    vi.mocked(converterApi.selectModelSurface).mockResolvedValueOnce({
      status: "ok",
      selection_id: "sel-reopened",
      selection: {
        face_indices: [12, 14].slice(0, faceCount),
        normal: [-1, 0, 0],
        plane_origin: [25, 0, 0],
        area_mm2: 100,
        face_count: faceCount,
        seed_mode: "face",
        seed_face_index: 13,
        candidate_id: null,
        angle_tolerance_deg: 10,
        plane_tolerance_mm: 2,
      },
      footprint: {
        frame: {
          origin: [25, 0, 0],
          normal: [-1, 0, 0],
          u_axis: [0, 1, 0],
          v_axis: [0, 0, 1],
        },
        outer: [
          [-5, -5],
          [5, -5],
          [5, 5],
          [-5, 5],
        ],
        holes: [],
        bounds_min: [-5, -5],
        bounds_max: [5, 5],
        bounds_width_mm: 10,
        bounds_height_mm: 10,
        area_mm2: 100,
        hole_count: 0,
      },
      warnings: [],
    });

    const modelAsset = captured.assets.find((a) => a.assetId === payload.files.model)!;
    const snapshot = buildSnapshot(payload, modelAsset);
    const prepared = (await converterAdapter.prepareRestore(snapshot, {
      projectId: "proj-test",
      revisionId: "rev-1",
      runtimeEpoch: 1,
      isCurrent: () => true,
    })) as unknown as { state: ReturnType<typeof useConverterStore.getState> };

    expect(converterApi.recomputeModelSurfaceCandidates).toHaveBeenCalledWith(
      "model-reopened",
      { angle_tolerance_deg: 10, plane_tolerance_mm: 2 },
    );
    expect(converterApi.selectModelSurface).toHaveBeenCalledWith(
      "model-reopened",
      expect.objectContaining({
        face_index: 13,
        angle_tolerance_deg: 10,
        plane_tolerance_mm: 2,
      }),
    );
    expect(prepared.state.modelSurfaceAngleToleranceDeg).toBe(10);
    expect(prepared.state.modelSurfacePlaneToleranceMm).toBe(2);
    if (faceCount !== 2) {
      expect(prepared.state.modelSurfaceSelection).toBeNull();
      expect(prepared.state.modelSurfaceError).toBeTruthy();
      return;
    }
    expect(prepared.state.modelSurfaceSelection?.normal).toEqual([-1, 0, 0]);
    expect(prepared.state.modelSurfaceError).toBeNull();
  });

  it.each([0, 1])("requires re-selection without a seed after removing %i faces", async (removed) => {
    const modelFile = new File(["solid legacy"], "two.stl", {
      type: "application/octet-stream",
    });
    useConverterStore.setState({
      ...DEFAULT_STATE,
      modelSurfaceEnabled: true,
      modelSurfaceFile: modelFile,
      modelSurfaceModelFileId: "model-legacy",
      modelSurfaceSelection: {
        face_indices: [12, 14], // legacy selection without seed_face_index
        normal: [-1, 0, 0],
        plane_origin: [25, 0, 0],
        area_mm2: 100,
        face_count: 2,
      },
    });

    const captured = await converterAdapter.capture();
    const payload = captured.document.payload as unknown as ConverterPayload;
    // Simulate legacy project lacking selectionSeed
    delete payload.model.selectionSeed;

    vi.mocked(converterApi.uploadModelSurface).mockResolvedValueOnce({
      status: "ok",
      model_file_id: "model-legacy-reopen",
      summary: {
        vertex_count: 16,
        face_count: 24,
        bounds_min_mm: [-5, -5, -5],
        bounds_max_mm: [35, 5, 5],
        extents_mm: [40, 10, 10],
        is_watertight: true,
        is_winding_consistent: true,
        body_count: 2,
        unit_warning: null,
        cleanup: {
          welded_vertices: 0,
          removed_degenerate_faces: removed,
          repaired_winding: false,
        },
      },
      surface_candidates: [],
      warnings: [],
    });

    const modelAsset = captured.assets.find((a) => a.assetId === payload.files.model)!;
    const snapshot = buildSnapshot(payload, modelAsset);
    const prepared = (await converterAdapter.prepareRestore(snapshot, {
      projectId: "proj-test",
      revisionId: "rev-1",
      runtimeEpoch: 1,
      isCurrent: () => true,
    })) as unknown as { state: ReturnType<typeof useConverterStore.getState> };

    expect(converterApi.selectModelSurface).not.toHaveBeenCalled();
    expect(prepared.state.modelSurfaceSelection).toBeNull();
    expect(prepared.state.modelSurfaceError).toBeTruthy();
  });

  it.each([true, false])(
    "restores an unlisted legacy candidate via seedFaceIndex when geometry matches (%s)",
    async (geometryMatches) => {
      const modelFile = new File(["solid tile"], "tile.stl", {
        type: "application/octet-stream",
      });
      useConverterStore.setState({
        ...DEFAULT_STATE,
        modelSurfaceEnabled: true,
        modelSurfaceFile: modelFile,
        modelSurfaceModelFileId: "model-tile",
        modelSurfaceSelection: {
          face_indices: [4121, 4124],
          normal: [0, 0, 1],
          plane_origin: [55.5, 0, -0.6],
          area_mm2: 121,
          face_count: 2,
          seed_mode: "candidate",
          seed_face_index: 4121,
          candidate_id: "surface-4121",
          angle_tolerance_deg: 5,
          plane_tolerance_mm: 0.25,
        },
      });

      const captured = await converterAdapter.capture();
      const payload = captured.document.payload as unknown as ConverterPayload;
      delete payload.model.selectionSeed?.includeSamePlaneDisconnected;

      vi.mocked(converterApi.uploadModelSurface).mockResolvedValueOnce({
        status: "ok",
        model_file_id: "model-tile-reopen",
        summary: {
          vertex_count: 100,
          face_count: 4128,
          bounds_min_mm: [-50, -50, -1],
          bounds_max_mm: [61, 50, 4],
          extents_mm: [111, 100, 5],
          is_watertight: true,
          is_winding_consistent: true,
          body_count: 1,
          unit_warning: null,
          cleanup: {
            welded_vertices: 0,
            removed_degenerate_faces: 0,
            repaired_winding: false,
          },
        },
        surface_candidates: [
          { id: "surface-0", face_index: 0, area_mm2: 10000 } as never,
        ],
        warnings: [],
      });
      vi.mocked(converterApi.selectModelSurface).mockResolvedValueOnce({
        status: "ok",
        selection_id: "sel-tile-reopen",
        selection: {
          face_indices: [4121, 4124],
          normal: geometryMatches ? [0, 0, 1] : [0, 1, 0],
          plane_origin: [55.5, 0, -0.6],
          area_mm2: geometryMatches ? 121 : 40,
          face_count: 2,
          seed_mode: "face",
          seed_face_index: 4121,
          candidate_id: null,
          include_same_plane_disconnected: false,
          angle_tolerance_deg: 5,
          plane_tolerance_mm: 0.25,
        },
        footprint: {
          frame: {
            origin: [55.5, 0, -0.6],
            normal: [0, 0, 1],
            u_axis: [1, 0, 0],
            v_axis: [0, 1, 0],
          },
          outer: [
            [-5.5, -5.5],
            [5.5, -5.5],
            [5.5, 5.5],
            [-5.5, 5.5],
          ],
          holes: [],
          bounds_min: [-5.5, -5.5],
          bounds_max: [5.5, 5.5],
          bounds_width_mm: 11,
          bounds_height_mm: 11,
          area_mm2: 121,
          hole_count: 0,
        },
        warnings: [],
      });

      const modelAsset = captured.assets.find((a) => a.assetId === payload.files.model)!;
      const snapshot = buildSnapshot(payload, modelAsset);
      const prepared = (await converterAdapter.prepareRestore(snapshot, {
        projectId: "proj-tile",
        revisionId: "rev-1",
        runtimeEpoch: 1,
        isCurrent: () => true,
      })) as unknown as { state: ReturnType<typeof useConverterStore.getState> };

      const calledHit = vi.mocked(converterApi.selectModelSurface).mock.calls[0][1];
      expect(calledHit).toMatchObject({
        face_index: 4121,
        include_same_plane_disconnected: false,
        angle_tolerance_deg: 5,
        plane_tolerance_mm: 0.25,
      });
      expect(calledHit).not.toHaveProperty("candidate_id");
      if (geometryMatches) {
        expect(prepared.state.modelSurfaceSelectionId).toBe("sel-tile-reopen");
        expect(prepared.state.modelSurfaceError).toBeNull();
      } else {
        expect(prepared.state.modelSurfaceSelectionId).toBeNull();
        expect(prepared.state.modelSurfaceError).toBeTruthy();
      }
    },
  );

  it("reuses WeakMap SHA-256 across repeated captures of the same File and evicts failed digests", async () => {
    const modelFile = new File(["cached-stl-payload"], "cached.stl", {
      type: "application/octet-stream",
    });
    const digestSpy = vi.spyOn(globalThis.crypto.subtle, "digest");
    try {
      const firstHash = await getCachedFileSha256(modelFile);
      const callsAfterFirst = digestSpy.mock.calls.length;
      expect(callsAfterFirst).toBe(1);
      const secondHash = await getCachedFileSha256(modelFile);
      expect(secondHash).toBe(firstHash);
      expect(digestSpy.mock.calls.length).toBe(1);

      const flakyFile = new File(["retry-me"], "flaky.stl", {
        type: "application/octet-stream",
      });
      let failOnce = true;
      const origArrayBuffer = flakyFile.arrayBuffer.bind(flakyFile);
      vi.spyOn(flakyFile, "arrayBuffer").mockImplementation(async () => {
        if (failOnce) {
          failOnce = false;
          throw new Error("transient read failure");
        }
        return origArrayBuffer();
      });

      await expect(getCachedFileSha256(flakyFile)).rejects.toThrow("transient read failure");
      const recoveredHash = await getCachedFileSha256(flakyFile);
      expect(recoveredHash).toMatch(/^[0-9a-f]{64}$/);

      const onceFile = new File(["single-read-payload"], "once.stl", {
        type: "application/octet-stream",
      });
      const readSpy = vi.spyOn(onceFile, "arrayBuffer");
      const onceHash = await getCachedFileSha256(onceFile);
      expect(readSpy).toHaveBeenCalledTimes(1);
      expect(onceHash).toMatch(/^[0-9a-f]{64}$/);
      expect(await getCachedFileSha256(onceFile)).toBe(onceHash);
      expect(readSpy).toHaveBeenCalledTimes(1);

      const captureFile = new File(["capture-once"], "capture.stl", {
        type: "application/octet-stream",
      });
      const captureSpy = vi.spyOn(captureFile, "arrayBuffer");
      useConverterStore.setState({
        ...DEFAULT_STATE,
        modelSurfaceEnabled: true,
        modelSurfaceFile: captureFile,
      });
      await converterAdapter.capture();
      expect(captureSpy).toHaveBeenCalledTimes(1);
    } finally {
      digestSpy.mockRestore();
    }
  });
});
