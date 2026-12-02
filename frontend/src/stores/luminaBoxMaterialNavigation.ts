import { create } from "zustand";
import { persist } from "zustand/middleware";
import type { BackedGradientSymbol } from "../api/luminaBoxBackedGradient";
import { useConverterStore } from "./converter";
import { useWidgetStore } from "./widgetStore";

export type BoxWorkspaceTab = "guided" | "material" | "stack-samples";
interface LuminaBoxMaterialNavigation {
  requestedTab: BoxWorkspaceTab | null;

  libraryProfileKind: "stage_a" | "lumina_box";
  creationKind: "material" | "backing";
  createProfile: (kind: "material" | "backing") => void;
  captureRequest: { datasetId: string; materialSymbol: BackedGradientSymbol; archive?: LuminaBoxArchiveIdentity } | null;
  lastCaptureArchive: { datasetId: string; materialSymbol: BackedGradientSymbol; archive: LuminaBoxArchiveIdentity } | null;
  showLibrary: () => void;
  resumeCapture: (datasetId: string, materialSymbol: BackedGradientSymbol, archive?: LuminaBoxArchiveIdentity) => void;
  useForConversion: (directoryName: string, materialSymbol?: BackedGradientSymbol) => void;
}

export interface LuminaBoxArchiveIdentity {
  name: string;
  brand: string;
  material_type: string;
  directoryName: string;
}

/** Route saved material actions to their working screens.
 * 将已保存耗材的操作连接到对应工作页面。 */
export const useLuminaBoxMaterialNavigation = create<LuminaBoxMaterialNavigation>()(persist((set) => ({
  requestedTab: null,
  libraryProfileKind: "stage_a",
  creationKind: "material",
  createProfile: (kind) => {
    set({ requestedTab: "material", creationKind: kind, captureRequest: null });
    useWidgetStore.getState().setActiveTab("lumina-box");
  },
  captureRequest: null,
  lastCaptureArchive: null,
  showLibrary: () => {
    set({ libraryProfileKind: "lumina_box" });
    useWidgetStore.getState().setActiveTab("material-library");
  },
  resumeCapture: (datasetId, materialSymbol, archive) => {
    set({ requestedTab: "material", captureRequest: { datasetId, materialSymbol, ...(archive ? { archive } : {}) },
      lastCaptureArchive: archive ? { datasetId, materialSymbol, archive } : null });
    useWidgetStore.getState().setActiveTab("lumina-box");
  },
  useForConversion: (directoryName, materialSymbol) => {
    const converter = useConverterStore.getState();
    converter.setSourceVersion("lumina_box");
    const selected = useConverterStore.getState().selectedMaterialDirNames;
    converter.setSelectedMaterialDirNames([...new Set([...selected, directoryName])]);
    if (materialSymbol === "W") converter.setMaterialBackingMaterialDirName(directoryName);
    useWidgetStore.getState().setActiveTab("converter");
  },
}), { name: "lumina-box-material-navigation", partialize: (state) => ({ lastCaptureArchive: state.lastCaptureArchive }) }));


export function openBoxLink(hash: string) {
  const targets: Record<string, BoxWorkspaceTab> = {
    "#box-panel": "guided", "#box-guide": "guided", "#box-materials": "material", "#box-stack": "stack-samples",
  };
  const tab = targets[hash];
  if (tab) {
    useLuminaBoxMaterialNavigation.setState({ requestedTab: tab });
    useWidgetStore.getState().setActiveTab("lumina-box");
  }
}
