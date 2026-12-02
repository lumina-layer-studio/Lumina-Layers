import { cleanup, render, screen, fireEvent, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { listLuminaBoxBackingMaterials } from "../api/luminaBoxMaterials";
import { useLuminaBoxMaterialSetup } from "../hooks/useLuminaBoxMaterialSetup";
import LuminaBoxMaterialSetup from "../components/LuminaBoxMaterialSetup";
import { I18nProvider } from "../i18n/context";

vi.mock("../api/luminaBoxMaterials", async (original) => ({ ...await original<typeof import("../api/luminaBoxMaterials")>(),
  createLuminaBoxBlackWhitePair: vi.fn(), createLuminaBoxMaterialDataset: vi.fn(), listLuminaBoxBackingMaterials: vi.fn() }));
vi.mock("../api/luminaBoxBackedGradient", async (original) => ({ ...await original<typeof import("../api/luminaBoxBackedGradient")>(), listBackedGradientDatasets: vi.fn() }));
const ready = [
  { material_id: "white-actual", name: "White PLA", role: "W" as const, status: "ready" as const },
  { material_id: "black-actual", name: "Black PLA", role: "K" as const, status: "ready" as const },
];
beforeEach(() => { localStorage.clear(); vi.clearAllMocks(); vi.mocked(listLuminaBoxBackingMaterials).mockResolvedValue(ready); });
afterEach(cleanup);

describe("guided material form", () => {
  it("explains why start is disabled for missing backings (with one-click jump) and missing filament name", async () => {
    vi.mocked(listLuminaBoxBackingMaterials).mockResolvedValue([]);
    function Form({ ready = true, blockedReason = "" }: { ready?: boolean; blockedReason?: string }) {
      const setup = useLuminaBoxMaterialSetup();
      return <I18nProvider><LuminaBoxMaterialSetup setup={setup} ready={ready} blockedReason={blockedReason} onStart={vi.fn()} /></I18nProvider>;
    }
    const view = render(<Form />);
    await waitFor(() => expect(screen.getByTestId("box-setup-blocked-reason")).toHaveTextContent(/还没有已测完的黑白底材/));
    expect(screen.getByRole("button", { name: "开始自动采集" })).toBeDisabled();

    // Clicking the one-click CTA switches straight to black/white backing pair setup.
    fireEvent.click(screen.getByRole("button", { name: "先测黑白底材" }));
    expect(screen.getByTestId("box-setup-blocked-reason")).toHaveTextContent(/请先填好白色与黑色两卷耗材名称/);
    expect(screen.queryByRole("button", { name: "先测黑白底材" })).not.toBeInTheDocument();
    view.unmount();

    // When ready backings exist but filament name is empty, explain missing name without showing "先测黑白底材".
    vi.mocked(listLuminaBoxBackingMaterials).mockResolvedValue(ready);
    render(<Form />);
    await waitFor(() => expect(screen.getByTestId("box-setup-blocked-reason")).toHaveTextContent(/请输入本次耗材名称/));
    expect(screen.queryByRole("button", { name: "先测黑白底材" })).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("耗材名称"), { target: { value: "天空蓝" } });
    expect(screen.queryByTestId("box-setup-blocked-reason")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "开始自动采集" })).toBeEnabled();
  });

  it("lets a person type a name and brand instead of selecting an old capture record", async () => {
    const start = vi.fn();
    function Form() {
      const setup = useLuminaBoxMaterialSetup();
      return <I18nProvider><LuminaBoxMaterialSetup setup={setup} ready blockedReason="" onStart={start} /></I18nProvider>;
    }
    render(<Form />);
    expect(screen.getByLabelText("耗材名称")).toHaveValue("");
    expect(screen.getByRole("button", { name: "开始自动采集" })).toBeDisabled();
    fireEvent.change(screen.getByLabelText("耗材名称"), { target: { value: "用户输入的颜色" } });
    fireEvent.change(screen.getByLabelText("品牌"), { target: { value: "用户输入的品牌" } });
    await waitFor(() => expect(screen.getByRole("button", { name: "开始自动采集" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "开始自动采集" }));
    expect(start).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("combobox", { name: "本次耗材" })).not.toBeInTheDocument();
  });
});
