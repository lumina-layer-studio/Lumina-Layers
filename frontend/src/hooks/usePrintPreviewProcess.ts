import { useEffect, useMemo, useState } from "react";

import { getCustom3mfTemplates, type Custom3mfPrintProcess } from "../api/system";
import { useSettingsStore } from "../stores/settingsStore";
import {
  resolvePrintPreviewProcess,
  type ResolvedPrintPreviewProcess,
} from "../utils/printResolutionPreview";

export function formatPrintProcessSourceLabel(
  process: ResolvedPrintPreviewProcess,
  t: (key: string) => string,
): string {
  const template = process.source === "template";
  const classic = process.wallGenerator === "classic";
  const key = template
    ? classic
      ? "color_2d_process_source_template_classic"
      : "color_2d_process_source_template_arachne"
    : classic
      ? "color_2d_process_source_default_classic"
      : "color_2d_process_source_default_arachne";
  return t(key).replace("{pct}", String(Math.round(process.minFeatureSizePct)));
}

export function usePrintPreviewProcess(): ResolvedPrintPreviewProcess & {
  enabled: boolean;
} {
  const enabled = useSettingsStore((s) => s.enablePrintResolutionPreview);
  const templateId = useSettingsStore((s) => s.custom3mfTemplateId);
  const [printProcess, setPrintProcess] = useState<Custom3mfPrintProcess | null>(
    null,
  );

  useEffect(() => {
    if (!templateId) {
      setPrintProcess(null);
      return;
    }
    let cancelled = false;
    getCustom3mfTemplates()
      .then((templates) => {
        if (cancelled) return;
        const selected = templates.find((item) => item.id === templateId);
        setPrintProcess(selected?.print_process ?? null);
      })
      .catch(() => {
        if (!cancelled) setPrintProcess(null);
      });
    return () => {
      cancelled = true;
    };
  }, [templateId]);

  const resolved = useMemo(
    () => resolvePrintPreviewProcess(printProcess),
    [printProcess],
  );

  return { enabled, ...resolved };
}
