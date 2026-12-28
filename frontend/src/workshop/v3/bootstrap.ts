import { shallow } from "zustand/shallow";
import { useConverterStore, type ConverterState } from "../../stores/converter";
import { useSettingsStore } from "../../stores/settingsStore";
import { hostUiContextEqual, type WorkshopHostUiContext } from "./hostApi";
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

function parseBedLabelDimensions(label: string): { width: number; height: number } | null {
  const match = label.match(/(\d+(?:\.\d+)?)\s*[×xX]\s*(\d+(?:\.\d+)?)/);
  if (!match) return null;
  const [width, height] = [Number(match[1]), Number(match[2])];
  return Number.isFinite(width) && Number.isFinite(height) && width > 0 && height > 0 ? { width, height } : null;
}

export function readWorkshopHostUiContext(): WorkshopHostUiContext {
  const settings = useSettingsStore.getState();
  const converter = useConverterStore.getState();
  const theme: "light" | "dark" = settings.theme === "dark" ? "dark" : "light";
  const lang: "zh" | "en" = settings.language === "en" ? "en" : "zh";
  const printerId = converter.projectSettings?.printerModel ?? settings.printerModel;
  const matchedBed =
    converter.bedSizes.find((item) => item.printer_id === printerId)
    ?? converter.bedSizes.find((item) => item.label === converter.bed_label);
  const labelFallback = converter.bed_label || settings.lastBedLabel || printerId || "256×256 mm";
  const parsedFallback = matchedBed ? null : parseBedLabelDimensions(labelFallback);
  const bedWidth = matchedBed?.width_mm ?? parsedFallback?.width ?? 256;
  const bedHeight = matchedBed?.height_mm ?? parsedFallback?.height ?? 256;
  const widthMm = Number.isFinite(converter.target_width_mm) ? converter.target_width_mm : 100;
  const heightMm = converter.aspectRatio && converter.aspectRatio > 0
    ? widthMm / converter.aspectRatio
    : (Number.isFinite(converter.target_height_mm) ? converter.target_height_mm : widthMm);
  return Object.freeze({
    theme,
    locale: lang,
    language: lang,
    printerBed: Object.freeze({ width: bedWidth, height: bedHeight, name: matchedBed?.label || labelFallback }),
    printerBedMm: Object.freeze({ width: bedWidth, height: bedHeight }),
    artworkSnapshot: converter.imageFile || converter.imagePreviewUrl
      ? Object.freeze({
          hasImage: true, widthMm, heightMm,
          aspectRatio: converter.aspectRatio ?? null,
          previewUrl: converter.imagePreviewUrl ?? null,
          fileName: converter.imageFile?.name ?? null,
        })
      : null,
  });
}

function subscribeWorkshopHostUiContext(listener: (context: WorkshopHostUiContext) => void): () => void {
  let last = readWorkshopHostUiContext();
  const emit = () => {
    const next = readWorkshopHostUiContext();
    if (hostUiContextEqual(last, next)) return;
    last = next;
    listener(next);
  };
  const unsubSettings = useSettingsStore.subscribe(emit);
  const unsubConverter = useConverterStore.subscribe(emit);
  return () => { unsubSettings(); unsubConverter(); };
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
    { printerBedMm: readWorkshopHostUiContext().printerBedMm },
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

    workshopV3Runtime.configureUiContextBridge(
      readWorkshopHostUiContext,
      subscribeWorkshopHostUiContext,
    );
  }
  return Promise.resolve();
}
