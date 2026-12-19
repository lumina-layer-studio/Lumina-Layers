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
    body: "#cbd5e1",
    edge: "#334155",
    hoverFill: "#f59e0b",
    hoverOutline: "#d97706",
    hemiSky: "#f8fafc",
    hemiGround: "#334155",
  },
  dark: {
    body: "#8899ae",
    edge: "#e2e8f0",
    hoverFill: "#fbbf24",
    hoverOutline: "#facc15",
    hemiSky: "#f8fafc",
    hemiGround: "#334155",
  },
} as const

