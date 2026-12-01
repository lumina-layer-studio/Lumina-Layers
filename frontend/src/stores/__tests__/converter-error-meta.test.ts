import { afterEach, describe, expect, it, vi } from "vitest";
import * as converterApi from "../../api/converter";
import { useConverterStore as store } from "../converter";

afterEach(() => {
  vi.restoreAllMocks();
  store.setState(store.getInitialState(), true);
});

describe("converter diagnostic state", () => {
  it("publishes the layer error and its action together, and clears both on reset", async () => {
    store.setState({ sessionId: "expired-layer-session" });
    vi.spyOn(converterApi, "fetchLayerImages").mockRejectedValue({
      response: {
        status: 409, headers: { "X-Request-ID": "layers-17" },
        data: { detail: { code: "preview_session_expired", action: "rerun_preview", recoverable: true } },
      },
    });
    await store.getState().fetchLayerImages();
    expect(store.getState().error).toBeTruthy();
    expect(store.getState().errorMeta).toEqual({
      code: "preview_session_expired", action: "rerun_preview", recoverable: true,
      statusCode: 409, stage: null, requestId: "layers-17",
    });
    expect(store.getState().layerImagesExpiredSourceKey).toContain("expired-layer-session");
    store.getState().setError(null);
    expect(store.getState().errorMeta).toBeNull();
  });

  it("replaces old diagnostic metadata when an imperative edit sets a local error", () => {
    const meta = { code: "internal_processing_error", statusCode: 500, recoverable: false,
      stage: "model_surface", action: null, requestId: "model-12" };
    store.setState({ error: "Import failed", errorMeta: meta });
    expect(store.getState().errorMeta).toEqual(meta);
    store.getState().setError("Choose a model");
    expect(store.getState().errorMeta).toMatchObject({ requestId: null, code: null, recoverable: true });
    store.setState({ error: null, errorMeta: meta });
    expect(store.getState().errorMeta).toBeNull();
  });
});
