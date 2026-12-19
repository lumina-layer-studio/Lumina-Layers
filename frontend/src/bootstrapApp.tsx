import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App.tsx";
import { installLuminaUmami, trackLuminaEvent } from "./analytics/umami.ts";
import { installGlobalClientLogCapture } from "./utils/clientLog.ts";

export function mountApp(): void {
  installGlobalClientLogCapture();
  installLuminaUmami();
  trackLuminaEvent("lumina_app_open");

  const rootElement = document.getElementById("root");
  if (!rootElement) return;

  createRoot(rootElement).render(
    <StrictMode>
      <App />
    </StrictMode>,
  );
}
