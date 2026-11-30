import { ModelingMode, type VectorPreviewRenderer } from "../api/types";
import { isSvgImageFile } from "./imageRotation";

export interface PreviewGlbRender {
  url: string;
  renderer: VectorPreviewRenderer;
  fallbackReason: string | null;
}

/** Keep diagnostics attached to the displayed asset across edits and session changes. */
export function currentPreviewGlbRender(state: {
  previewGlbUrl: string | null;
  previewGlbRender: PreviewGlbRender | null;
}): PreviewGlbRender | null {
  const result = state.previewGlbRender;
  return result && result.url === state.previewGlbUrl ? result : null;
}

export interface VectorPreviewRendererState {
  imageFile: File | null;
  modeling_mode: ModelingMode;
  modelSurfaceEnabled: boolean;
  largeFormatEnabled: boolean;
  batchPreviewItems: ReadonlyArray<unknown>;
}

/**
 * Resolve the lightweight SVG renderer, or null when another flow owns its view.
 * 解析当前轻量 SVG renderer；若画面由其他流程负责则返回 null。
 */
export function resolveVectorPreviewRenderer(
  state: VectorPreviewRendererState,
  enableSmoothVectorPreview: boolean,
): VectorPreviewRenderer | null {
  if (
    !isSvgImageFile(state.imageFile) ||
    state.modeling_mode !== ModelingMode.VECTOR ||
    state.modelSurfaceEnabled ||
    state.largeFormatEnabled ||
    state.batchPreviewItems.length > 0
  ) {
    return null;
  }
  return enableSmoothVectorPreview ? "vector_analytic" : "segmented";
}
