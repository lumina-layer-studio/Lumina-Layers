// TODO: Split into light/dark variants via CSS custom properties or a
// theme-aware getter so these tokens respect the active theme.
export const UI_COLOR_TOKENS = {
  extractorMarkerFill: "rgba(255, 50, 50, 0.85)",
  extractorMarkerStroke: "#ffffff",
  extractorMarkerText: "#ffffff",
  extractorFixColorDefault: "#000000",
  extractorCellOverlayBorder: "2px solid rgba(96, 165, 250, 0.92)",
  extractorCellOverlayShadow: "0 0 0 1px rgba(255, 255, 255, 0.55)",
  fiveColorFallbackHex: "#666666",
} as const

/** Semantic 3D viewport tokens for the model-surface workflow (light & dark). */
export const MODEL_SURFACE_3D_TOKENS = {
  light: {
    body: "#c6cdd6",
    edge: "#64748b",
    edgeOpacity: 0.38,
    hoverFill: "#f59e0b",
    hoverOutline: "#d97706",
    hemiSky: "#f1f5f9",
    hemiGround: "#0f172a",
    candidateHintFill: "#0ea5e9",
    candidateHintOpacity: 0.12,
    selectedFill: "#38bdf8",
    selectedFillOpacity: 0.2,
    selectedOutline: "#0ea5e9",
  },
  dark: {
    body: "#b4bdc9",
    edge: "#cbd5e1",
    edgeOpacity: 0.36,
    hoverFill: "#fbbf24",
    hoverOutline: "#facc15",
    hemiSky: "#e2e8f0",
    hemiGround: "#090d16",
    candidateHintFill: "#38bdf8",
    candidateHintOpacity: 0.15,
    selectedFill: "#38bdf8",
    selectedFillOpacity: 0.2,
    selectedOutline: "#38bdf8",
  },
  lighting: {
    hemisphereIntensity: 0.28,
    keyIntensity: 0.72,
    keyPosition: [-110, 180, 300],
    fillIntensity: 0.16,
    fillPosition: [40, -190, -30],
  },
  material: {
    roughness: 0.62,
    metalness: 0.03,
  },
} as const


/** Stable preview palette for plate silhouettes and empty/failure states. These
 * are rendering colors, not selected filament colors. */
export const PLATE_PREVIEW_TOKENS = {
  mask: "#f2f1f0",
  slabReady: "#f4f3f2",
  slabPending: "#e5e1e0",
  coat: "#ffffff",
  placeholderError: "#e6b8b3",
  placeholder: "#e4e0df",
  frameActive: "#c73320",
  frameHover: "#c96f78",
  frameIdle: "#9a9594",
  layerPerimeter: "rgba(148, 163, 184, 0.35)",
  backgroundPickerDefault: "#f5f5f5",
  unknownMaterialSwatch: "#9E9E9E",
} as const
