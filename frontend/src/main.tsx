import "./index.css";
import { registerDomainLoaders } from "./domains/loaderRegistry";
import { DEFAULT_DOMAIN_LOADERS } from "./domains/defaultLoaders";

registerDomainLoaders(DEFAULT_DOMAIN_LOADERS);

void import("./bootstrapApp")
  .then((mod) => mod.mountApp())
  .catch((error) => {
    console.error("Failed to load Lumina Studio application shell:", error);
    const root = document.getElementById("root");
    if (root && root.childElementCount === 0) {
      const container = document.createElement("div");
      container.setAttribute("role", "alert");
      container.className =
        "flex min-h-screen flex-col items-center justify-center gap-3 p-6 text-center";
      const msg = document.createElement("p");
      msg.className = "text-sm text-[var(--surface-text-muted)]";
      msg.textContent = String(error instanceof Error ? error.message : error);
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "action-control rounded-lg px-4 py-2 text-xs font-medium";
      btn.textContent = "↻";
      btn.addEventListener("click", () => window.location.reload());
      container.append(msg, btn);
      root.append(container);
    }
  });
