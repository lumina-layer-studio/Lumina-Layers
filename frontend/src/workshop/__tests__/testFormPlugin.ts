import { ensureWorkshopV3Bootstrapped } from "../v3/bootstrap";
import { workshopV3Runtime } from "../v3/loader";
import type { WorkshopFormSelection } from "../v3/workflowTypes";

export const testForm: WorkshopFormSelection = {
  formId: "lab.forms/tile",
  providerId: "lab.forms/tile-v1",
  providerVersion: "1.0.0",
  schemaVersion: 1,
  params: { depth: 2 },
  managedAssetRefs: [],
};

export async function activateTestForm() {
  await ensureWorkshopV3Bootstrapped();
  await workshopV3Runtime.activate({
    manifestVersion: 3,
    id: "lab.forms",
    version: "1.0.0",
    entry: "index.js",
    nativeApi: { min: "1.0.0", maxExclusive: "2.0.0" },
    requiredCapabilities: ["ui", "workflow/1"],
    source: "registry",
  }, {
    moduleLoader: async () => ({
      activate(host) {
        host.ui.register({
          id: "tile", slot: "converter.form", title: "Tile", titleByLocale: { zh: "方砖", en: "Tile" },
          requiredCapabilities: ["ui", "workflow/1"], supportedInputs: ["raster", "svg"], paramsSchemaVersion: 1,
        });
        host.workflow!.registerProvider(testForm.providerId, {
          id: testForm.providerId, formId: testForm.formId, version: "1.0.0",
          schemaVersion: 1, defaultParams: testForm.params,
          generatePlan({ revision, targetWidthMm: width, targetHeightMm: height }, params) {
            const depth = Number(params.depth);
            return {
              planVersion: 1, formId: testForm.formId, providerId: testForm.providerId,
              providerVersion: "1.0.0", sourceRevision: revision, coordinateUnit: "mm", positiveFace: "front",
              contentLayers: [], boundingBoxMm: { width, height, depth },
              parts: [{ partId: "tile", kind: "box", materialSlotIndex: 0, originMm: [0, 0, 0], sizeMm: [width, height, depth] }],
            };
          },
        });
      },
    }),
  });
}
