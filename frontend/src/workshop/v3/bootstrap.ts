import { useConverterStore } from "../../stores/converter";
import {
  BUILTIN_FRAME_MANIFEST,
  BUILTIN_FRAME_PLUGIN_ID,
  frameReferencePluginExports,
} from "./builtin/frameReferencePlugin";
import { workshopV3Runtime } from "./loader";
import {
  buildWorkflowSnapshotFromConverter,
  resolveConverterWorkflowRevision,
} from "./workflowBridge";

let bootstrapped = false;
let bootstrapPromise: Promise<void> | null = null;

function readConverterWorkflowSnapshot() {
  const s = useConverterStore.getState();
  const targetHeightMm = s.aspectRatio ? s.target_width_mm / s.aspectRatio : s.target_width_mm;
  return buildWorkflowSnapshotFromConverter(
    {
      imageFile: s.imageFile,
      target_width_mm: s.target_width_mm,
      target_height_mm: targetHeightMm,
      face_orientation: s.face_orientation === "up" ? "up" : "down",
      layer_height_mm: s.layer_height_mm ?? 0.08,
      workshopForm: s.workshopForm,
      palette: (s.palette ?? []).map((entry, idx) => ({
        hex: entry.matched_hex || entry.quantized_hex || "",
        name: `Slot ${idx + 1}`,
      })),
    },
    resolveConverterWorkflowRevision(s),
  );
}

/**
 * Idempotently bootstrap the Workshop v3 runtime, workflow bridge, and built-in
 * reference creative-form plugin (`builtin.picture-frame`).
 * Returns a promise that resolves once the built-in plugin activation settles.
 */
export function ensureWorkshopV3Bootstrapped(): Promise<void> {
  if (!bootstrapped) {
    bootstrapped = true;

    workshopV3Runtime.configureWorkflowBridge(
      readConverterWorkflowSnapshot,
      (listener) =>
        useConverterStore.subscribe(() => {
          listener(readConverterWorkflowSnapshot());
        }),
    );

    workshopV3Runtime.registerBuiltinModule(
      BUILTIN_FRAME_PLUGIN_ID,
      frameReferencePluginExports,
    );
  }

  if (!workshopV3Runtime.getActiveInstance(BUILTIN_FRAME_PLUGIN_ID)) {
    if (!bootstrapPromise) {
      bootstrapPromise = workshopV3Runtime
        .activate(BUILTIN_FRAME_MANIFEST)
        .then(() => undefined)
        .catch(() => {
          // Built-in activation error is surfaced via error boundary / runtime diagnostics.
        })
        .finally(() => {
          if (!workshopV3Runtime.getActiveInstance(BUILTIN_FRAME_PLUGIN_ID)) {
            bootstrapPromise = null;
          }
        });
    }
    return bootstrapPromise;
  }

  return bootstrapPromise ?? Promise.resolve();
}
