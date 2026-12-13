import { describe, expect, it } from "vitest";
import { projectTranslations } from "../i18n/projects";
import { projectErrorMessage } from "../project/errors";

describe("desktop in-place save conflicts", () => {
  it.each([
    ["The project file has changed outside Lumina. Use Save As to preserve your changes, or reopen the file.", "project_error_external_change"],
    ["The project file is missing or unreadable. Use Save As to preserve your changes.", "project_error_source_unavailable"],
  ] as const)("explains the recovery path for %s", (message, key) => {
    const cause = new Error("Error invoking remote method 'projects-save': Error: " + message);
    expect(projectErrorMessage(cause, (k) => k)).toBe(key);
    for (const [language, saveAs] of [["zh", "另存为"], ["en", "Save As"]] as const) {
      const t = (k: string) => projectTranslations[k as keyof typeof projectTranslations]?.[language] ?? k;
      expect(projectErrorMessage(cause, t)).toContain(saveAs);
    }
  });

  it("keeps the retry guidance for changes made during capture", () => {
    expect(projectErrorMessage(new Error("Project changed while saving. Save again."), (k) => k))
      .toBe("project_error_changed");
  });
});
