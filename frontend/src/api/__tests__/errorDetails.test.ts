import { AxiosError, AxiosHeaders } from "axios";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { useSettingsStore } from "../../stores/settingsStore";
import { converterFailure } from "../errorDetails";

function httpError(status: number, detail: unknown, requestId = "request-123") {
  const config = { headers: new AxiosHeaders() };
  return new AxiosError("Request failed", undefined, config, undefined, {
    config, data: { detail }, status, statusText: "",
    headers: new AxiosHeaders({ "X-Request-ID": requestId }),
  });
}

describe("structured converter failures", () => {
  const initialLanguage = useSettingsStore.getState().language;
  beforeEach(() => useSettingsStore.setState({ language: "en" }));
  afterEach(() => {
    useSettingsStore.setState({ language: initialLanguage });
    localStorage.removeItem("lumina-settings");
  });

  it.each([
    ["svg_preview_budget_exceeded", 422, "original bitmap", "原始位图"],
    ["preview_worker_crashed", 503, "settings are intact", "当前设置已保留"],
  ] as const)("localizes %s in both languages", (code, status, english, chinese) => {
    const error = httpError(status, { code, recoverable: true });
    expect(converterFailure(error).error).toContain(english);
    useSettingsStore.setState({ language: "zh" });
    expect(converterFailure(error).error).toContain(chinese);
  });

  it("preserves preview recovery metadata and the source-specific recovery hint", () => {
    const failure = converterFailure(httpError(409, {
      code: "preview_session_expired",
      message: "Source image is unavailable. Re-upload the image, run preview, and try again.",
      recoverable: true,
      action: "rerun_preview",
    }, " source-preview "));
    expect(failure.error).toContain("Select the image again and run preview");
    expect(failure.errorMeta).toEqual({
      code: "preview_session_expired", statusCode: 409, recoverable: true,
      action: "rerun_preview", stage: null, requestId: "source-preview",
    });
  });

  it("keeps an unknown internal stage generic while retaining the request ID", () => {
    const failure = converterFailure(httpError(500, {
      code: "internal_processing_error",
      stage: "unrecognized_stage",
      message: "Private worker diagnostics",
      recoverable: false,
    }, "failure-origin"));
    expect(failure.error).toContain("Request ID: failure-origin");
    expect(failure.error).not.toMatch(/unrecognized_stage|Private worker diagnostics|api_stage_/);
    expect(failure.errorMeta).toMatchObject({
      code: "internal_processing_error", stage: "unrecognized_stage",
      statusCode: 500, recoverable: false, action: null, requestId: "failure-origin",
    });
  });

  it("combines nested FastAPI errors without exposing rejected values", () => {
    const failure = converterFailure(httpError(422, [
      { loc: ["body", "params", "target_width_mm"], type: "greater_than", msg: "Input should be greater than 0", input: -1 },
      { loc: ["body", "params", "material_layer_count"], type: "int_parsing", msg: "Input should be a valid integer", input: "bad layer value" },
      { loc: ["body", "session_id"], type: "missing", msg: "Field required" },
    ]));
    expect(failure.error).toMatch(/width.*greater than 0/i);
    expect(failure.error).toMatch(/whole number.*color layers/i);
    expect(failure.error).toMatch(/enter a value.*preview session/i);
    expect(failure.error).not.toContain("bad layer value");
  });

  it("keeps the backend's material position for an invalid P3C manual hotend index", () => {
    // The backend checks the installed slots, including zero-based slot 6 on a seven-hotend
    // inventory. An assignment using index 7 returns this layout error shape.
    const failure = converterFailure(httpError(422, {
      code: "template_layout_error",
      field: "filament_nozzle_map",
      domain: "material",
      material_position: 2,
      source_slicer: "BambuStudio",
      source_version: "02.09.02.62",
      reason: "Material 2 requires an integer nozzle index from the installed slots [0, 1, 2, 3, 4, 5, 6].",
      message: "模板 BambuStudio 02.09.02.62 的 filament_nozzle_map 在第 2 种耗材处有无效值，请检查该槽位的喷头编号。 / Template BambuStudio 02.09.02.62 has an invalid nozzle index for material 2 in filament_nozzle_map.",
    }));
    expect(failure.error).toContain("invalid nozzle index for material 2 in filament_nozzle_map");
    expect(failure.errorMeta).toMatchObject({
      code: "template_layout_error", statusCode: 422, recoverable: true, action: null,
    });
  });

  it("maps an empty imported template to zero available material slots", () => {
    const failure = converterFailure(httpError(422, {
      code: "template_slot_capacity", required_slots: 2, available_slots: 0,
    }));
    expect(failure.error).toContain("needs 2 material slots");
    expect(failure.error).toContain("template has 0");
  });
});
