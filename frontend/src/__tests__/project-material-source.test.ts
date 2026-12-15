import { afterEach, expect, it, vi } from "vitest";
import apiClient from "../api/client";
import { projectErrorMessage } from "../project/errors";
import { captureConverterResources } from "../project/resources";
import { useConverterStore } from "../stores/converter";
import { buildMaterialSourceParams } from "../stores/converter/sources";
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
  for (const [backing, index] of [[null, 0], ["P家/红", 0], ["蓝", 1], ["底板/白", 2]] as const) {
    const current = { ...restored, materialBackingMaterialDirName: backing };
    expect((await captureConverterResources(current)).materials).toBe(materials);
    const params = buildMaterialSourceParams(current);
    expect(params.selected_materials).toEqual(["P家/红", "蓝"]);
    expect(params.material_backing_material_index).toBe(index);
    expect(params.material_backing_material_dir_name).toBe(index === 2 ? backing : undefined);
  }
  expect(post).toHaveBeenCalledTimes(1);
  await captureConverterResources({ ...restored, materialBackingMaterialDirName: "新" });
  expect(post).toHaveBeenCalledTimes(2);
});

it.each(["corrupt_archive", "missing_material_file", "integrity_mismatch", "material_not_in_project", "filesystem_error"])(
  "explains %s on save and restore", (code) => {
    const error = { response: { status: 422, data: { detail: { stage: "project_material", code } } } };
    for (const lang of ["zh", "en"] as const) {
      useSettingsStore.setState({ language: lang });
      const message = translations[`project_material_${code}`][lang];
      expect(projectErrorMessage(new Error(message), key => translations[key][lang])).toBe(message);
      expect(projectErrorMessage(error, key => key)).toBe(translations[`project_material_${code}`][lang]);
    }
  },
);
