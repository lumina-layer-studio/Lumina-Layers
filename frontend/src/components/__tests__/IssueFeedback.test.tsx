import { afterEach, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { strFromU8, unzipSync } from "fflate";
import { I18nProvider } from "../../i18n/context";
import { useSettingsStore } from "../../stores/settingsStore";
import { useActionHistoryStore } from "../../stores/actionHistoryStore";
import { downloadBlob } from "../../utils/downloadBlob";
import { IssueFeedbackDialog } from "../IssueFeedback";

vi.unmock("../../i18n/context");
vi.mock("../../utils/downloadBlob", () => ({ downloadBlob: vi.fn() }));

afterEach(() => {
  useActionHistoryStore.getState()._resetForTests();
  useSettingsStore.setState({ language: "zh" });
  vi.resetAllMocks();
});

it("downloads exactly the previewed diagnostics without raw errors, IDs or file data", async () => {
  useActionHistoryStore.getState().pushAction({
    action_type: "api_error",
    changed_fields: { image: { from: null, to: "private.png" } },
    error: { status_code: 503, path: "/private", request_id: "private-id", error_message: "private" },
  });
  render(<I18nProvider><IssueFeedbackDialog onClose={vi.fn()} /></I18nProvider>);
  const preview = screen.getByText(/"app_version"/).textContent;
  useActionHistoryStore.getState().pushAction({ action_type: "download" });
  fireEvent.click(screen.getByRole("button", { name: "下载脱敏诊断包" }));
  const [blob, name] = vi.mocked(downloadBlob).mock.calls[0];
  expect(name).toBe("lumina-diagnostics.zip");
  const buffer = await new Promise<ArrayBuffer>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as ArrayBuffer);
    reader.onerror = () => reject(reader.error);
    reader.readAsArrayBuffer(blob);
  });
  const files = unzipSync(new Uint8Array(buffer));
  expect(Object.keys(files)).toEqual(["diagnostics.json"]);
  const text = strFromU8(files["diagnostics.json"]);
  expect(text).toEqual(preview);
  expect(JSON.parse(text)).toEqual({
    app_version: expect.any(String),
    active_tab: "converter",
    actions: [{ action_type: "api_error", status_code: 503 }],
  });
});

it("keeps the issue link and preview available if the download fails", () => {
  useSettingsStore.setState({ language: "en" });
  vi.mocked(downloadBlob).mockImplementationOnce(() => { throw new Error("download blocked"); });
  render(<I18nProvider><IssueFeedbackDialog onClose={vi.fn()} /></I18nProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Download redacted ZIP" }));
  expect(screen.getByRole("alert")).toHaveTextContent("Download failed");
  expect(screen.getByText("Preview diagnostics")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Open GitHub Issues" })).toHaveAttribute(
    "href", "https://github.com/lumina-layer-studio/Lumina-Layers/issues",
  );
});
