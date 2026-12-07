import { AxiosError } from "axios";
import { describe, expect, it } from "vitest";
import apiClient from "../api/client";
import { extractApiErrorMeta } from "../api/errorDetails";
import { useSettingsStore } from "../stores/settingsStore";

describe("binary download errors", () => {
  it.each([
    [JSON.stringify({ detail: "Project edit source image is unavailable; run preview again" }), "Project edit source image is unavailable; run preview again"],
    ["Snapshot storage is unavailable", "Snapshot storage is unavailable"],
  ])("decodes error text before normalizing a Blob response", async (body, message) => {
    const error = await apiClient.get("/convert/editor-project/example", {
      responseType: "blob", suppressClientLog: true,
      adapter: async config => { throw new AxiosError("request failed", "ERR_BAD_REQUEST", config, null, {
        data: new Blob([body], { type: "application/json" }), status: 422, statusText: "", headers: {}, config,
      }); },
    }).catch(error => error);
    expect(error.message).toBe(message);
    expect(error.message).not.toMatch(/无效值|invalid values/);
  });

  it("retains structured error metadata and localized guidance", async () => {
    useSettingsStore.setState({ language: "en" });
    const detail = { code: "editor_project_export_failed", message: "unsafe data", recoverable: false };
    const error = await apiClient.get("/download", {
      responseType: "blob", suppressClientLog: true,
      adapter: async config => { throw new AxiosError("request failed", "ERR_BAD_REQUEST", config, null, {
        data: new Blob([JSON.stringify({ detail })]), status: 422, statusText: "", headers: {}, config,
      }); },
    }).catch(error => error);
    expect(extractApiErrorMeta(error)).toMatchObject({ code: detail.code, recoverable: false });
    expect(error.message).toMatch(/snapshot/i);
    expect(error.message).not.toMatch(/invalid values/i);
  });

  it("decodes JSON from an ArrayBuffer download error", async () => {
    const body = new TextEncoder().encode(JSON.stringify({ detail: "Model download is unavailable" })).buffer;
    const error = await apiClient.get("/download", { responseType: "arraybuffer", suppressClientLog: true,
      adapter: async config => { throw new AxiosError("request failed", "ERR_BAD_RESPONSE", config, null, {
        data: body, status: 503, statusText: "", headers: {}, config,
      }); },
    }).catch(error => error);
    expect(error.message).toBe("Model download is unavailable");
  });
});
