import { shallow } from "zustand/shallow";
import { useConverterStore, type ConverterState } from "../../stores/converter";
import { workshopV3Runtime } from "./loader";
import {
  buildWorkflowSnapshotFromConverter,
  resolveConverterWorkflowRevision,
} from "./workflowBridge";

let bootstrapped = false;

function selectConverterWorkflowInputs(s: ConverterState) {
  return {
    imageFile: s.imageFile,
    aspectRatio: s.aspectRatio,
    target_width_mm: s.target_width_mm,
    face_orientation: s.face_orientation,
    layer_height_mm: s.layer_height_mm,
    workshopForm: s.workshopForm,
    palette: s.palette,
  };
}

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

export function ensureWorkshopV3Bootstrapped(): Promise<void> {
  if (!bootstrapped) {
    bootstrapped = true;

    workshopV3Runtime.configureWorkflowBridge(
      readConverterWorkflowSnapshot,
      (listener) =>
        useConverterStore.subscribe(
          selectConverterWorkflowInputs,
          () => {
            listener(readConverterWorkflowSnapshot());
          },
          { equalityFn: shallow },
        ),
    );
  }
  return Promise.resolve();
}
