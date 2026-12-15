import { afterEach, expect, it, vi } from "vitest";
import apiClient from "../api/client";
import { projectErrorMessage } from "../project/errors";
import { captureConverterResources } from "../project/resources";
import { useConverterStore } from "../stores/converter";
import { converterSourceKey } from "../stores/converter/project";
import { useSettingsStore } from "../stores/settingsStore";
import { translations } from "../i18n/translations";

const language = useSettingsStore.getState().language;
afterEach(() => {
  vi.restoreAllMocks();
  useSettingsStore.setState({ language });
});

it("captures the backing once without expanding solver slots and reuses the embedded archive offline", async () => {
  const post = vi.spyOn(apiClient, "post").mockResolvedValue({ data: new Blob(["bundle"]) });
  const state = { ...useConverterStore.getState(), source_version: "material" as const,
    selectedMaterialDirNames: ["P家/红", "蓝"], materialBackingMaterialDirName: "底板/白" };
  const { materials } = await captureConverterResources(state);
  expect(post).toHaveBeenCalledWith("/projects/material-source",
    { directory_names: ["P家/红", "蓝", "底板/白"] }, expect.objectContaining({ responseType: "blob" }));
  expect(state.selectedMaterialDirNames).toEqual(["P家/红", "蓝"]);
  const restored = { ...state, projectMaterialArchiveFile: materials, projectSourceKey: converterSourceKey(state) };
  expect((await captureConverterResources(restored)).materials).toBe(materials);
  expect(post).toHaveBeenCalledTimes(1);
  await captureConverterResources({ ...restored, materialBackingMaterialDirName: "蓝" });
  expect(post).toHaveBeenLastCalledWith("/projects/material-source",
    { directory_names: state.selectedMaterialDirNames }, expect.anything());
});

it.each(["corrupt_archive", "missing_material_file", "integrity_mismatch", "material_not_in_project", "filesystem_error"])(
  "explains %s on save and restore", (code) => {
    const error = { response: { status: 422, data: { detail: { stage: "project_material", code } } } };
    for (const lang of ["zh", "en"] as const) {
      useSettingsStore.setState({ language: lang });
      expect(projectErrorMessage(error, key => key)).toBe(translations[`project_material_${code}`][lang]);
    }
  },
);
