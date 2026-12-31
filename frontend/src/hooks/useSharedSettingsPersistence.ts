import { useEffect } from "react";
import { getPrinters, getSettings } from "../api/system";
import { useSettingsStore } from "../stores/settingsStore";
import { captureProjectSettings, resolveProjectDeviceSettings } from "../stores/converter/project";
import { invalidateGeneratedArtifacts } from "../stores/generatedArtifactInvalidation";
import { synchronizePrinterBedLabel } from "../stores/printerBedLabelSync";
import type { PrinterInfo } from "../api/types";

const SETTINGS_SYNC_DEBOUNCE_MS = 150;

function alignDevice(printers: PrinterInfo[]) {
  const state = useSettingsStore.getState();
  const next = resolveProjectDeviceSettings(captureProjectSettings(state), {}, printers, state.buildPlateSelections);
  if (state.printerModel === next.printerModel && state.slicerSoftware === next.slicerSoftware &&
      state.nozzleSize === next.nozzleSize && state.deviceProfileId === next.deviceProfileId &&
      (!state.buildPlateId || state.buildPlateId === next.buildPlateId)) return;

  useSettingsStore.setState(next);
  if (state.printerModel !== next.printerModel) synchronizePrinterBedLabel(next.printerModel);
  invalidateGeneratedArtifacts({ source: "defaults" });
}

/**
 * Hydrate settings from the launcher-owned backend file and keep later
 * changes synchronized. The backend copy survives origin or port differences
 * between launch environments.
 *
 * 从启动器托管的后端文件恢复设置，并持续同步后续更改。即使启动环境使用
 * 不同来源地址或本机端口，后端副本仍能跨版本保留。
 */
export function useSharedSettingsPersistence(): void {
  useEffect(() => {
    let cancelled = false;
    let unsubscribe: (() => void) | null = null;
    let timer: number | null = null;

    let printers: PrinterInfo[] = [];
    const subscribeAfterHydration = (): void => {
      if (cancelled || unsubscribe) return;
      if (printers.length) alignDevice(printers);
      unsubscribe = useSettingsStore.subscribe((state, previous) => {
        if (printers.length && (state.slicerSoftware !== previous.slicerSoftware ||
            state.printerModel !== previous.printerModel || state.nozzleSize !== previous.nozzleSize ||
            state.deviceProfileId !== previous.deviceProfileId)) {
          alignDevice(printers);
        }
        if (timer !== null) {
          window.clearTimeout(timer);
        }
        timer = window.setTimeout(() => {
          timer = null;
          void useSettingsStore.getState().syncToBackend();
        }, SETTINGS_SYNC_DEBOUNCE_MS);
      });
    };

    void getSettings({ suppressClientLog: true })
      .then(async (response) => {
        if (!cancelled && response?.settings) {
          useSettingsStore
            .getState()
            .hydrateDeviceSettingsFromBackend(response.settings);
          subscribeAfterHydration();
          // Launch environments can use different browser origins.
          // Copy any origin-local preferences that won precedence
          // during hydration into the launcher-owned settings file now,
          // rather than waiting for the user to edit another setting.
          await useSettingsStore.getState().syncToBackend();
        }
      })
      .catch(() => {
        /* best effort */
      })
      .finally(subscribeAfterHydration);

    // Settings can change through the launch picker without mounting SettingsPanel.
    void getPrinters().then((options) => {
      if (!cancelled && options.length) {
        printers = options;
        if (unsubscribe) alignDevice(printers);
      }
    }).catch(() => { /* SettingsPanel offers a retry when the catalog is offline. */ });

    return () => {
      cancelled = true;
      unsubscribe?.();
      if (timer !== null) {
        window.clearTimeout(timer);
        timer = null;
        void useSettingsStore.getState().syncToBackend();
      }
    };
  }, []);
}
