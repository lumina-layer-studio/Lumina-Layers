import { describe, expect, it, vi, beforeEach } from "vitest";
import apiClient from "../api/client";
import {
  archiveToLibrary,
  getLibraryStatus,
  listLibraryWorks,
  reopenLibraryAssetInSlicer,
} from "../api/library";
import {
  attachLauncherImageImportBridge,
  type NativeImageImportPayload,
  type NativeLibraryBridge,
} from "../project/launcherBridge";

vi.mock("../api/client", () => ({
  default: {
    get: vi.fn(),
    post: vi.fn(),
  },
}));

const samplePayload: NativeImageImportPayload = {
  requestId: "req-1234",
  mode: "flat",
  workId: "work-cat-1",
  nonce: "nonce-12345678",
  filename: "cat.png",
  mimeType: "image/png",
  format: "png",
  sha256: "a".repeat(64),
  bytes: new Uint8Array([0x89, 0x50, 0x4e, 0x47]),
};

function createMockBridge() {
  let listener: ((payload: NativeImageImportPayload) => void) | null = null;
  const bridge: NativeLibraryBridge = {
    ready: vi.fn().mockResolvedValue({ managed: true, libraryRoot: "/tmp/lib/v1" }),
    progress: vi.fn().mockResolvedValue(true),
    complete: vi.fn().mockResolvedValue(true),
    onImageImport: vi.fn((fn) => {
      listener = fn;
      return () => {
        listener = null;
      };
    }),
  };
  return {
    bridge,
    emit: (payload: NativeImageImportPayload) => listener?.(payload),
  };
}

describe("library bridge API client", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("calls explicit archiveToLibrary endpoint with metadata", async () => {
    vi.mocked(apiClient.post).mockResolvedValueOnce({
      data: { status: "success", message: "已保存到本地作品库", delivery: { op_id: "op-1" } },
    });
    const res = await archiveToLibrary({
      download_url: "/api/files/abc",
      title: "Cat Keychain",
      mode: "flat",
      work_id: "work-1",
    });
    expect(apiClient.post).toHaveBeenCalledWith("/library/deliveries/archive", {
      download_url: "/api/files/abc",
      title: "Cat Keychain",
      mode: "flat",
      work_id: "work-1",
    });
    expect(res.status).toBe("success");
    expect(res.delivery?.op_id).toBe("op-1");
  });

  it("fetches library status, paginated works, and slicer reopen", async () => {
    vi.mocked(apiClient.get)
      .mockResolvedValueOnce({ data: { enabled: true, works_count: 2 } })
      .mockResolvedValueOnce({ data: { items: [], has_more: false, next_cursor: null } });
    vi.mocked(apiClient.post).mockResolvedValueOnce({
      data: { status: "success", message: "launched" },
    });

    const status = await getLibraryStatus();
    expect(status.enabled).toBe(true);

    const works = await listLibraryWorks({ limit: 24 });
    expect(works.has_more).toBe(false);

    const reopen = await reopenLibraryAssetInSlicer({
      asset_id: "asset-1",
      slicer_id: "bambu_studio",
    });
    expect(reopen.status).toBe("success");
    expect(apiClient.post).toHaveBeenCalledWith("/library/slicer/reopen", {
      asset_id: "asset-1",
      slicer_id: "bambu_studio",
    });
  });
});

describe("attachLauncherImageImportBridge", () => {
  it("degrades cleanly to a no-op in pure browser / standalone mode", () => {
    const dispose = attachLauncherImageImportBridge(
      { openDraftFromImage: vi.fn() },
      null
    );
    expect(typeof dispose).toBe("function");
    expect(() => dispose()).not.toThrow();
  });

  it("completes with opened only after draft creation succeeds and preserves workId", async () => {
    const { bridge, emit } = createMockBridge();
    const openDraftFromImage = vi.fn().mockResolvedValue({ workId: "work-cat-1" });

    const dispose = attachLauncherImageImportBridge({ openDraftFromImage }, bridge);
    expect(bridge.ready).toHaveBeenCalledTimes(1);

    emit(samplePayload);
    await vi.waitFor(() => {
      expect(bridge.complete).toHaveBeenCalledWith("req-1234", "opened", {
        workId: "work-cat-1",
      });
    });
    expect(bridge.progress).toHaveBeenCalledWith("req-1234", "opening");
    expect(openDraftFromImage).toHaveBeenCalledWith(samplePayload);
    dispose();
  });

  it("prompts on unsaved changes and cancels without overwriting canvas when user declines", async () => {
    const { bridge, emit } = createMockBridge();
    const openDraftFromImage = vi.fn();

    const dispose = attachLauncherImageImportBridge(
      {
        hasUnsavedChanges: () => true,
        confirmDiscardUnsaved: vi.fn().mockResolvedValue(false),
        openDraftFromImage,
      },
      bridge
    );

    emit(samplePayload);
    await vi.waitFor(() => {
      expect(bridge.complete).toHaveBeenCalledWith("req-1234", "cancelled", {
        workId: "work-cat-1",
        code: "user_cancelled_unsaved",
      });
    });
    expect(bridge.progress).toHaveBeenCalledWith("req-1234", "awaiting-user");
    expect(openDraftFromImage).not.toHaveBeenCalled();
    dispose();
  });

  it("reports failed receipt if draft initialization throws", async () => {
    const { bridge, emit } = createMockBridge();
    const openDraftFromImage = vi.fn().mockRejectedValue(new Error("decode error"));

    const dispose = attachLauncherImageImportBridge({ openDraftFromImage }, bridge);
    emit(samplePayload);
    await vi.waitFor(() => {
      expect(bridge.complete).toHaveBeenCalledWith("req-1234", "failed", {
        workId: "work-cat-1",
        code: "draft_init_failed",
        error: "decode error",
      });
    });
    dispose();
  });

  it("wires real openDraftFromImage to converter store with cloisonne mode and workId, and preserves canvas on corrupt PNG", async () => {
    const { openDraftFromImage, useProjectUi } = await import("../project/controller");
    const { useConverterStore } = await import("../stores/converter");
    // Valid 1x1 PNG (signature + IHDR with 1x1 dimensions + IDAT + IEND)
    const validPngBytes = new Uint8Array([
      0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a,
      0x00, 0x00, 0x00, 0x0d, 0x49, 0x48, 0x44, 0x52,
      0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00, 0x01,
      0x08, 0x02, 0x00, 0x00, 0x00, 0x90, 0x77, 0x53,
      0xde, 0x00, 0x00, 0x00, 0x0c, 0x49, 0x44, 0x41,
      0x54, 0x08, 0xd7, 0x63, 0xf8, 0xcf, 0xc0, 0x00,
      0x00, 0x03, 0x01, 0x01, 0x00, 0x18, 0xdd, 0x8d,
      0xb0, 0x00, 0x00, 0x00, 0x00, 0x49, 0x45, 0x4e,
      0x44, 0xae, 0x42, 0x60, 0x82,
    ]);
    const res = await openDraftFromImage({
      ...samplePayload,
      bytes: validPngBytes,
      requestId: "req-real-open-1",
      mode: "cloisonne",
      workId: "550e8400-e29b-41d4-a716-446655440000",
    });
    expect(res.workId).toBe("550e8400-e29b-41d4-a716-446655440000");
    expect(useProjectUi.getState().activeWorkId).toBe("550e8400-e29b-41d4-a716-446655440000");
    expect(useProjectUi.getState().name).toBe("cat");
    expect(useConverterStore.getState().imageFile?.name).toBe("cat.png");
    expect(useConverterStore.getState().enable_cloisonne).toBe(true);

    // P1-5: Truncated 8-byte PNG header MUST fail BEFORE resetting existing workspace!
    await expect(
      openDraftFromImage({
        ...samplePayload,
        bytes: new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
        requestId: "req-corrupt-png-2",
        filename: "broken.png",
        workId: "660e8400-e29b-41d4-a716-446655440000",
      })
    ).rejects.toThrow(/truncated|corrupted/i);
    // Original canvas & workId preserved untouched!
    expect(useProjectUi.getState().activeWorkId).toBe("550e8400-e29b-41d4-a716-446655440000");
    expect(useProjectUi.getState().name).toBe("cat");

    // P1-5 R3: If host progress("opening") returns false, draft MUST NOT be replaced and complete("opened") MUST NOT be called!
    let emitRejected: ((p: NativeImageImportPayload) => void) | null = null;
    const progressRejected = vi.fn().mockResolvedValue(false);
    const completeRejected = vi.fn().mockResolvedValue(true);
    const rejectedBridge: NativeLibraryBridge = {
      ready: vi.fn().mockResolvedValue({ managed: true, libraryRoot: "/tmp/lib/v1" }),
      progress: progressRejected,
      complete: completeRejected,
      onImageImport: (listener) => {
        emitRejected = listener;
        return () => {};
      },
    };
    const openSpy = vi.fn().mockResolvedValue({ workId: "770e8400-e29b-41d4-a716-446655440000" });
    const disposeRejected = attachLauncherImageImportBridge(
      { openDraftFromImage: openSpy },
      rejectedBridge
    );
    emitRejected!({ ...samplePayload, requestId: "req-host-rejected-progress" });
    await vi.waitFor(() => expect(progressRejected).toHaveBeenCalledWith("req-host-rejected-progress", "opening"));
    await new Promise((r) => setTimeout(r, 10));
    expect(openSpy).not.toHaveBeenCalled();
    expect(completeRejected).not.toHaveBeenCalled();
    disposeRejected();

    // P1-5 R3: If converter.setImageFile throws inside openDraftFromImage, draft name & activeWorkId MUST roll back!
    const origSetImageFile = useConverterStore.getState().setImageFile;
    useConverterStore.setState({
      setImageFile: () => {
        throw new Error("injected setImageFile failure");
      },
    });
    try {
      await expect(
        openDraftFromImage({
          ...samplePayload,
          bytes: validPngBytes,
          requestId: "req-set-image-throws",
          filename: "next_image.png",
          workId: "880e8400-e29b-41d4-a716-446655440000",
        })
      ).rejects.toThrow("injected setImageFile failure");
      expect(useProjectUi.getState().name).toBe("cat");
      expect(useProjectUi.getState().activeWorkId).toBe("550e8400-e29b-41d4-a716-446655440000");
      // P1-5 R5: Full canvas & mode rollback — imageFile and cloisonne switch MUST be restored!
      expect(useConverterStore.getState().imageFile?.name).toBe("cat.png");
      expect(useConverterStore.getState().enable_cloisonne).toBe(true);
    } finally {
      useConverterStore.setState({ setImageFile: origSetImageFile });
    }
  });

  it("P1-9: freezes artifact source provenance (workId, sessionId, savedRevisionId) so later draft saves do not re-attribute old artifacts", async () => {
    const { useSlicerStore } = await import("../stores/slicerStore");
    const { useProjectSessionStore } = await import("../stores/projectSessionStore");
    const { useProjectUi } = await import("../project/controller");

    vi.mocked(apiClient.post).mockResolvedValue({
      data: { status: "success", message: "launched", library_delivery: null },
    });

    useSlicerStore.setState({
      slicers: [{ id: "bambu_studio", display_name: "Bambu Studio", exe_path: "/app/bambu", source: "auto" }],
      selectedSlicerId: "bambu_studio",
      artifactProvenanceBySource: {},
    });
    useProjectUi.setState({ activeWorkId: "work-A", name: "Draft A" });
    useProjectSessionStore.setState({
      activeProjectId: "proj-A",
      savedRevisionId: "rev-A",
      dirty: false,
    });

    // Artifact lands under rev-A / session-A / work-A
    const artifactUrl = "/api/files/same-file-id";
    useSlicerStore.getState().freezeArtifactProvenance(artifactUrl, {
      mode: "flat",
      workId: "work-A",
      taskId: "session-A",
      title: "Draft A",
    });

    // User saves a newer draft revision B and switches workId/session
    useProjectUi.setState({ activeWorkId: "work-B", name: "Draft B" });
    useProjectSessionStore.setState({
      activeProjectId: "proj-A",
      savedRevisionId: "rev-B",
      dirty: false,
    });

    // Direct slicer launch on the older artifact MUST still carry frozen rev-A / work-A / session-A!
    await useSlicerStore.getState().launchSlicer(artifactUrl, "bambu_studio", {
      mode: "cloisonne",
      workId: "work-B",
      taskId: "session-B",
      title: "Draft B",
    });

    expect(apiClient.post).toHaveBeenCalledWith(
      "/slicer/launch",
      expect.objectContaining({
        slicer_id: "bambu_studio",
        download_url: artifactUrl,
        work_id: "work-A",
        task_id: "session-A",
        revision_id: "rev-A",
        project_id: "proj-A",
        mode: "flat",
        title: "Draft A",
      }),
    );
  });

  it("R6 P1-5: failed openDraftFromImage preserves real undo/redo stack and unsaved draft dirty/revisionId", async () => {
    const { useConverterStore, converterDocumentHistory } = await import("../stores/converter");
    const { useProjectSessionStore } = await import("../stores/projectSessionStore");
    const { useProjectUi, openDraftFromImage } = await import("../project/controller");

    const validPngBytes = new Uint8Array([
      137, 80, 78, 71, 13, 10, 26, 10,
      0, 0, 0, 13, 73, 72, 68, 82, 0, 0, 0, 1, 0, 0, 0, 1, 8, 6, 0, 0, 0, 31, 21, 196, 137,
      0, 0, 0, 10, 73, 68, 65, 84, 120, 156, 99, 0, 1, 0, 0, 5, 0, 1, 13, 10, 45, 180,
      0, 0, 0, 0, 73, 69, 78, 68, 174, 66, 96, 130,
    ]);
    const catFile = new File([validPngBytes], "cat.png", { type: "image/png" });

    useConverterStore.setState({ imageFile: catFile, enable_cloisonne: false });
    converterDocumentHistory.reset();
    // Make a real documented change: flip cloisonne from false -> true so undo stack has 1 entry
    useConverterStore.getState().setEnableCloisonne(true);
    expect(useConverterStore.getState().enable_cloisonne).toBe(true);
    expect(converterDocumentHistory.store.getState().canUndo).toBe(true);

    // Unsaved draft with snapshot === null, dirty === true, and a valid savedRevisionId
    useProjectSessionStore.setState({
      snapshot: null,
      activeProjectId: "unsaved-proj-1",
      savedRevisionId: "rev-unsaved-1",
      dirty: true,
    });
    useProjectUi.setState({
      name: "cat",
      activeWorkId: "550e8400-e29b-41d4-a716-446655440000",
    });

    const origSetImageFile = useConverterStore.getState().setImageFile;
    useConverterStore.setState({
      setImageFile: () => {
        throw new Error("injected setImageFile failure");
      },
    });
    try {
      await expect(
        openDraftFromImage({
          ...samplePayload,
          bytes: validPngBytes,
          requestId: "req-r6-p1-5",
          filename: "next.png",
          workId: "880e8400-e29b-41d4-a716-446655440000",
        }),
      ).rejects.toThrow("injected setImageFile failure");

      // Session dirty & revisionId MUST remain intact for unsaved draft (snapshot === null)
      expect(useProjectSessionStore.getState().dirty).toBe(true);
      expect(useProjectSessionStore.getState().savedRevisionId).toBe("rev-unsaved-1");
      expect(useConverterStore.getState().imageFile?.name).toBe("cat.png");
      expect(useConverterStore.getState().enable_cloisonne).toBe(true);
      expect(converterDocumentHistory.store.getState().canUndo).toBe(true);

      // Real undo() MUST actually revert enable_cloisonne to false, and redo() back to true!
      await converterDocumentHistory.undo();
      expect(useConverterStore.getState().enable_cloisonne).toBe(false);
      await converterDocumentHistory.redo();
      expect(useConverterStore.getState().enable_cloisonne).toBe(true);
    } finally {
      useConverterStore.setState({ setImageFile: origSetImageFile });
    }
  });

  it("R6 P1-9: freezes artifact provenance in converter store even when SlicerSelector is unmounted and >64 cache entries are evicted", async () => {
    const { useConverterStore } = await import("../stores/converter");
    const { useSlicerStore } = await import("../stores/slicerStore");
    const { useProjectSessionStore } = await import("../stores/projectSessionStore");
    const { useProjectUi } = await import("../project/controller");

    vi.mocked(apiClient.post).mockResolvedValue({
      data: { status: "success", message: "launched", library_delivery: null },
    });

    useSlicerStore.setState({
      slicers: [{ id: "bambu_studio", display_name: "Bambu Studio", exe_path: "/app/bambu", source: "auto" }],
      selectedSlicerId: "bambu_studio",
      artifactProvenanceBySource: {},
    });

    // 1) In state C (with SlicerSelector completely unmounted), write downloadUrl into converter store
    useProjectUi.setState({ activeWorkId: "work-C", name: "Draft C" });
    useProjectSessionStore.setState({
      activeProjectId: "proj-C",
      savedRevisionId: "rev-C",
      dirty: false,
    });
    useConverterStore.setState({
      enable_cloisonne: false,
      sessionId: "session-C",
      downloadUrl: "/api/files/artifact-C",
    });

    expect(useConverterStore.getState().generatedArtifactSource).toEqual(
      expect.objectContaining({
        artifactSource: "/api/files/artifact-C",
        workId: "work-C",
        projectId: "proj-C",
        revisionId: "rev-C",
        taskId: "session-C",
        title: "Draft C",
      }),
    );

    // 2) Save D, overflow slicerStore's 64-entry cache with 66 entries, then save E
    useProjectUi.setState({ activeWorkId: "work-D", name: "Draft D" });
    useProjectSessionStore.setState({
      activeProjectId: "proj-D",
      savedRevisionId: "rev-D",
      dirty: false,
    });
    for (let i = 0; i < 66; i += 1) {
      useSlicerStore.getState().freezeArtifactProvenance(`/api/files/other-${i}`, {
        workId: `work-other-${i}`,
      });
    }
    useProjectUi.setState({ activeWorkId: "work-E", name: "Draft E" });
    useProjectSessionStore.setState({
      activeProjectId: "proj-E",
      savedRevisionId: "rev-E",
      dirty: false,
    });

    // 3) Launch artifact-C -> MUST still carry frozen C provenance (never D or E!)
    await useSlicerStore.getState().launchSlicer("/api/files/artifact-C", "bambu_studio");

    expect(apiClient.post).toHaveBeenCalledWith(
      "/slicer/launch",
      expect.objectContaining({
        slicer_id: "bambu_studio",
        download_url: "/api/files/artifact-C",
        work_id: "work-C",
        task_id: "session-C",
        revision_id: "rev-C",
        project_id: "proj-C",
        title: "Draft C",
      }),
    );

    // 4) Clearing downloadUrl MUST clear generatedArtifactSource in sync
    useConverterStore.setState({ downloadUrl: null, threemfDiskPath: null });
    expect(useConverterStore.getState().generatedArtifactSource).toBeNull();
  });

  it("R7 P1-4: failed openDraftFromImage preserves other workspaces (e.g. vectorizerStore imageFile and num_colors)", async () => {
    const { useConverterStore } = await import("../stores/converter");
    const { useVectorizerStore } = await import("../stores/vectorizerStore");
    const { useProjectUi, openDraftFromImage } = await import("../project/controller");

    const validPngBytes = new Uint8Array([
      137, 80, 78, 71, 13, 10, 26, 10,
      0, 0, 0, 13, 73, 72, 68, 82, 0, 0, 0, 1, 0, 0, 0, 1, 8, 6, 0, 0, 0, 31, 21, 196, 137,
      0, 0, 0, 10, 73, 68, 65, 84, 120, 156, 99, 0, 1, 0, 0, 5, 0, 1, 13, 10, 45, 180,
      0, 0, 0, 0, 73, 69, 78, 68, 174, 66, 96, 130,
    ]);
    const catFile = new File([validPngBytes], "cat.png", { type: "image/png" });
    const otherFile = new File([validPngBytes], "other.png", { type: "image/png" });

    useConverterStore.setState({ imageFile: catFile, enable_cloisonne: true });
    useVectorizerStore.setState({
      imageFile: otherFile,
      params: { ...useVectorizerStore.getState().params, num_colors: 7 },
    });
    useProjectUi.setState({
      name: "cat",
      activeWorkId: "550e8400-e29b-41d4-a716-446655440000",
    });

    const origSetImageFile = useConverterStore.getState().setImageFile;
    useConverterStore.setState({
      setImageFile: () => {
        throw new Error("injected setImageFile failure");
      },
    });
    try {
      await expect(
        openDraftFromImage({
          ...samplePayload,
          bytes: validPngBytes,
          requestId: "req-r7-p1-4-fail",
          filename: "next.png",
          workId: "880e8400-e29b-41d4-a716-446655440000",
        }),
      ).rejects.toThrow("injected setImageFile failure");

      // Converter AND other workspaces (vectorizer) MUST remain completely intact on failure
      expect(useConverterStore.getState().imageFile?.name).toBe("cat.png");
      expect(useConverterStore.getState().enable_cloisonne).toBe(true);
      expect(useVectorizerStore.getState().imageFile?.name).toBe("other.png");
      expect(useVectorizerStore.getState().params.num_colors).toBe(7);
    } finally {
      useConverterStore.setState({ setImageFile: origSetImageFile });
    }
  });
});
