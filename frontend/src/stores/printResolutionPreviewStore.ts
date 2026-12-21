/**
 * Lightweight UI store for 2D print-resolution preview mode and small-format hint dismissal.
 * 2D 实打预估视图与小画幅选模提示状态管理（纯前端视觉状态，绝不影响导出参数或原始文件）。
 */

import { create } from "zustand";

export type Preview2DViewMode = "design" | "print";

export interface PrintResolutionPreviewUiState {
  viewMode: Preview2DViewMode;
  previewNozzleOverrideMm: number | null;
  dismissedRecommendationKey: string | null;
  setViewMode: (mode: Preview2DViewMode) => void;
  setPreviewNozzleOverrideMm: (nozzleMm: number | null) => void;
  dismissRecommendation: (key: string) => void;
  resetPrintResolutionPreviewUi: () => void;
}

export const usePrintResolutionPreviewStore =
  create<PrintResolutionPreviewUiState>((set) => ({
    viewMode: "design",
    previewNozzleOverrideMm: null,
    dismissedRecommendationKey: null,
    setViewMode: (mode) => set({ viewMode: mode }),
    setPreviewNozzleOverrideMm: (nozzleMm) =>
      set({ previewNozzleOverrideMm: nozzleMm }),
    dismissRecommendation: (key) => set({ dismissedRecommendationKey: key }),
    resetPrintResolutionPreviewUi: () =>
      set({
        viewMode: "design",
        previewNozzleOverrideMm: null,
        dismissedRecommendationKey: null,
      }),
  }));
