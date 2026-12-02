import type { BoxPanelSerialStore } from "../hooks/useLuminaBoxPanelController";
import type { BoxWorkspaceTab as WorkspaceTab } from "../stores/luminaBoxMaterialNavigation";
import type { GuidedTopBarBridge } from "./LuminaBoxGuidedCapture";
import { useI18n } from "../i18n/context";
import LuminaBoxDevicePanel, { ManualDevicePanel } from "./LuminaBoxDevicePanel";
import LuminaBoxConnectionDiagnostics from "./LuminaBoxConnectionDiagnostics";
import { cardClass, wellClass } from "./ui/panelPrimitives";

export default function DeviceToolsDrawer({
  tab,
  guidedBridge,
  store,
}: {
  tab: WorkspaceTab;
  guidedBridge: GuidedTopBarBridge | null;
  store: BoxPanelSerialStore;
}) {
  const { t } = useI18n();

  const status = store(s => s.status);
  return (
    <div className="shrink-0 px-3 pt-3 pb-0 sm:px-4 lg:px-6" data-testid="lumina-box-tools-drawer">
      <div className={`${cardClass} grid w-full gap-4 p-4 lg:grid-cols-[minmax(0,1.15fr)_minmax(0,0.85fr)]`}>
        {tab === "guided"
          ? guidedBridge?.remote && <LuminaBoxDevicePanel store={store} remote={guidedBridge.remote} />
          : <ManualDevicePanel store={store} />}

        <div className={`${wellClass} flex flex-col justify-between gap-3 p-4`}>
          <div className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                {t("lumina_box_serial_diagnostics_view")}
              </h3>
              {tab === "guided" && guidedBridge && (
                <div className="flex flex-wrap gap-2">
                  <button
                    type="button"
                    disabled={guidedBridge.busy}
                    onClick={guidedBridge.toggleAuto}
                    className="min-h-8 rounded-lg border border-[var(--surface-card-outline)] bg-[var(--surface-panel-strong)] px-2.5 py-1 text-xs font-medium text-slate-700 transition-colors hover:bg-slate-100 disabled:opacity-45 dark:text-slate-200 dark:hover:bg-slate-800"
                  >
                    {t(guidedBridge.autoEnabled ? "box_device_pause" : "box_device_resume")}
                  </button>
                  <button
                    type="button"
                    disabled={guidedBridge.busy || status === "connecting" || status === "disconnecting"}
                    onClick={guidedBridge.choose}
                    className="min-h-8 rounded-lg border border-[var(--surface-card-outline)] bg-[var(--surface-panel-strong)] px-2.5 py-1 text-xs font-medium text-slate-700 transition-colors hover:bg-slate-100 disabled:opacity-45 dark:text-slate-200 dark:hover:bg-slate-800"
                  >
                    {t("box_device_switch_port")}
                  </button>
                </div>
              )}
            </div>
            <LuminaBoxConnectionDiagnostics snapshot={store.getState} />
          </div>
        </div>
      </div>
    </div>
  );
}
