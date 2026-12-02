import { createLuminaBoxSerialStore } from "./luminaBoxSerialStore";

// Panel snapshots carry native Manual live samples. A formal measurement stays
// separate and is committed through the ordinary durable capture API.
export const useLuminaBoxGuidedSerialStore = createLuminaBoxSerialStore(undefined, {
  storageNamespace: "lumina-box-guided", panelOnly: true, panelMeasurements: true,
});
