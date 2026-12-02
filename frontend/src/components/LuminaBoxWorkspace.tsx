import DeviceToolsDrawer from "./LuminaBoxDeviceTools";
import { useCallback, useEffect, useRef, useState } from "react";
import { useLuminaBoxMaterialNavigation, type BoxWorkspaceTab as WorkspaceTab } from "../stores/luminaBoxMaterialNavigation";
import { createPortal } from "react-dom";
import { ChevronDownIcon, WrenchScrewdriverIcon } from "@heroicons/react/24/outline";
import { useI18n } from "../i18n/context";
import { useLuminaBoxBackedGradientSerialStore } from "../stores/luminaBoxBackedGradientSerialStore";
import { useLuminaBoxStackSerialStore } from "../stores/luminaBoxStackSerialStore";
import { useLuminaBoxGuidedSerialStore } from "../stores/luminaBoxGuidedSerialStore";
import LuminaBoxMaterialPanel from "./LuminaBoxMaterialPanel";
import LuminaBoxStackSamplesPanel from "./LuminaBoxStackSamplesPanel";
import LuminaBoxGuidedCapture, { type GuidedTopBarBridge } from "./LuminaBoxGuidedCapture";

const tabs: WorkspaceTab[] = ["guided", "material", "stack-samples"];
const tabLabels: Record<WorkspaceTab, string> = {
  material: "box_setup_advanced_tab",
  guided: "box_guide_title",
  "stack-samples": "lumina_box_workspace_stack_samples",
};
const tabShortLabels: Record<WorkspaceTab, string> = {
  material: "box_setup_advanced_tab_short",
  guided: "box_guide_title_short",
  "stack-samples": "lumina_box_workspace_stack_samples_short",
};
const tabStores = {
  material: useLuminaBoxBackedGradientSerialStore,
  guided: useLuminaBoxGuidedSerialStore,
  "stack-samples": useLuminaBoxStackSerialStore,
};

interface LuminaBoxWorkspaceProps {
  /** Right-hand slot inside the global secondary navigation bar; when provided, controls share that row with SubTabBar. */
  toolbarHost?: HTMLElement | null;
  /** True when hosted inside App.tsx so the inline fallback bar stays hidden during initial ref attachment. */
  useExternalToolbar?: boolean;
}

/** Switch between guided capture, detailed measurement, and stack samples after releasing the USB port. */
export default function LuminaBoxWorkspace({
  toolbarHost = null,
  useExternalToolbar = false,
}: LuminaBoxWorkspaceProps = {}) {
  const { t, lang } = useI18n();
  const requestedTab = useLuminaBoxMaterialNavigation(state => state.requestedTab);
  const [tab, setTab] = useState<WorkspaceTab>(() => requestedTab ?? "guided");
  const [switching, setSwitching] = useState(false);
  const [switchFailed, setSwitchFailed] = useState(false);
  const [toolsOpen, setToolsOpen] = useState(false);
  const [guidedBridge, setGuidedBridge] = useState<GuidedTopBarBridge | null>(null);

  const buttons = useRef<Array<HTMLButtonElement | null>>([]);
  const switchRef = useRef<AbortController | null>(null);
  const focusTabRef = useRef<WorkspaceTab | null>(null);

  // Narrow top-bar subscriptions for the active tab's serial store (never triggers on live XYZ frames).
  const activeStore = tabStores[tab];
  const activeStatus = activeStore((s) => s.status);
  const activeCal = activeStore((s) => (s.panelFrame ? s.panelFrame.cal : null));

  useEffect(() => () => { switchRef.current?.abort(); }, []);
  useEffect(() => {
    if (!switching && focusTabRef.current === tab) {
      buttons.current[tabs.indexOf(tab)]?.focus();
      focusTabRef.current = null;
    }
  }, [tab, switching]);

  const chooseTab = useCallback(async (next: WorkspaceTab, focus = false) => {
    if (next === tab || switchRef.current) return;
    const controller = new AbortController();
    switchRef.current = controller;
    setSwitching(true);
    setSwitchFailed(false);
    setToolsOpen(false);
    const store = tabStores[tab];
    try {
      await store.getState().disconnect();
      if (controller.signal.aborted) return;
      // A timed-out disconnect can resolve while the physical port remains busy.
      if (store.getState().status !== "disconnected") {
        setSwitchFailed(true);
        return;
      }
      if (focus) focusTabRef.current = next;
      setTab(next);
    } catch {
      if (!controller.signal.aborted) setSwitchFailed(true);
    } finally {
      if (!controller.signal.aborted) setSwitching(false);
      if (switchRef.current === controller) switchRef.current = null;
    }
  }, [tab]);

  useEffect(() => {
    if (!requestedTab) return;
    if (requestedTab === tab) useLuminaBoxMaterialNavigation.setState({ requestedTab: null });
    else if (!switching && !switchFailed) void chooseTab(requestedTab);
  }, [requestedTab, tab, chooseTab, switching, switchFailed]);

  const isGuided = tab === "guided";
  const isConnected = isGuided
    ? (guidedBridge?.fresh ?? activeStatus === "connected")
    : activeStatus === "connected";
  const effectiveCal = isGuided ? (guidedBridge?.cal ?? activeCal) : activeCal;
  const whiteCalReady = effectiveCal !== null && (effectiveCal & 1) !== 0;
  const blackCalReady = effectiveCal !== null && (effectiveCal & 2) !== 0;

  const statusText = isGuided && guidedBridge
    ? t("box_device_" + guidedBridge.state)
    : activeStatus === "connected"
      ? t("box_device_connected")
      : activeStatus === "connecting" || activeStatus === "handshaking"
        ? t("box_device_connecting")
        : activeStatus === "recovering"
          ? t("box_device_reconnecting")
          : activeStatus === "disconnecting"
            ? t("lumina_box_serial_disconnecting")
            : t("lumina_box_connection_status_disconnected");

  const compactStatusText = isGuided && guidedBridge
    ? t("box_device_short_" + guidedBridge.state)
    : activeStatus === "connected"
      ? t("box_device_short_connected")
      : activeStatus === "connecting" || activeStatus === "handshaking"
        ? t("box_device_short_connecting")
        : activeStatus === "recovering"
          ? t("box_device_short_reconnecting")
          : activeStatus === "disconnecting"
            ? t("box_device_short_disconnecting")
            : t("box_device_short_disconnected");

  const statusDotClass = isConnected
    ? "bg-emerald-500"
    : (isGuided && guidedBridge && (guidedBridge.state === "connecting" || guidedBridge.state === "reconnecting"))
      || activeStatus === "connecting"
      || activeStatus === "handshaking"
      || activeStatus === "recovering"
      ? "bg-blue-500 animate-pulse"
      : "bg-slate-400 dark:bg-slate-500";

  // Single primary device action button in the shared secondary-bar slot (minimal, automatic-first).
  const primaryAction = (() => {
    if (isGuided && guidedBridge) {
      if (guidedBridge.state === "authorize") {
        return { label: t("box_device_authorize_action"), onClick: guidedBridge.choose, primary: true, disabled: guidedBridge.busy };
      }
      if (guidedBridge.state === "multiple") {
        return { label: t("box_device_choose"), onClick: guidedBridge.choose, primary: true, disabled: guidedBridge.busy };
      }
      if (guidedBridge.state === "failed") {
        return { label: t("box_device_choose"), onClick: guidedBridge.choose, primary: false, disabled: guidedBridge.busy || activeStatus !== "disconnected" };
      }
      if (guidedBridge.state === "paused") {
        return { label: t("box_device_connect_short"), onClick: guidedBridge.resume, primary: true, disabled: guidedBridge.busy };
      }
      if (activeStatus === "connected") {
        // Explicit user disconnect pauses auto-reconnect so the box is not immediately grabbed again.
        return { label: t("box_device_disconnect_short"), onClick: guidedBridge.pause, primary: false, disabled: guidedBridge.busy };
      }
      return null;
    }
    if (activeStatus !== "disconnected") {
      return {
        label: t("box_device_disconnect_short"),
        onClick: () => { void activeStore.getState().disconnect(); },
        primary: false,
        disabled: activeStatus === "disconnecting",
      };
    }
    return null;
  })();

  const toolbarContent = (
    <div
      className="flex h-9 max-w-full items-center gap-2.5 sm:gap-3"
      data-testid="lumina-box-shared-toolbar"
    >
      {/* Left: Lightweight Underline Mode Tabs (visually distinct from the pill SubTabBar on the left) */}
      <div
        role="tablist"
        aria-label={t("lumina_box_workspace_tabs")}
        className={`inline-flex max-w-full items-center overflow-x-auto ${lang === "en" ? "gap-2.5 2xl:gap-4" : "gap-3.5 2xl:gap-5"}`}
      >
        {tabs.map((item, index) => {
          const selected = tab === item;
          return (
            <button
              key={item}
              type="button"
              role="tab"
              id={`lumina-box-${item}-tab`}
              ref={(element) => { buttons.current[index] = element; }}
              aria-selected={selected}
              aria-controls={`lumina-box-${item}-tabpanel`}
              tabIndex={selected ? 0 : -1}
              disabled={switching}
              className={`relative inline-flex h-8 shrink-0 items-center whitespace-nowrap outline-none transition-colors focus-visible:rounded focus-visible:ring-2 focus-visible:ring-[var(--focus-ring)] disabled:cursor-wait disabled:opacity-60 ${
                lang === "en" ? "text-xs 2xl:text-[13px]" : "text-[13px]"
              } ${
                selected
                  ? "font-semibold text-slate-900 dark:text-slate-50"
                  : "font-medium text-slate-500 hover:text-slate-800 dark:text-slate-400 dark:hover:text-slate-200"
              }`}
              onClick={() => void chooseTab(item)}
              onKeyDown={(event) => {
                if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
                event.preventDefault();
                const next = event.key === "Home"
                  ? 0
                  : event.key === "End"
                    ? tabs.length - 1
                    : (index + (event.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length;
                void chooseTab(tabs[next], true);
              }}
              data-testid={`lumina-box-workspace-${item}`}
              title={t(tabLabels[item])}
            >
              {lang === "en" ? (
                <>
                  <span className="2xl:hidden">{t(tabShortLabels[item])}</span>
                  <span className="hidden 2xl:inline">{t(tabLabels[item])}</span>
                </>
              ) : (
                <span>{t(tabLabels[item])}</span>
              )}
              {selected && (
                <span
                  aria-hidden="true"
                  className="absolute inset-x-0 bottom-0 h-[2px] rounded-full bg-blue-600 dark:bg-blue-400"
                />
              )}
            </button>
          );
        })}
      </div>

      {/* Hairline 1px Vertical Divider */}
      <span
        aria-hidden="true"
        className="h-4 w-px shrink-0 bg-slate-300/80 dark:bg-slate-700/80"
      />

      {/* Right: Compact Hardware Status Dot + Short Tooltip/Label + Action + Tools Toggle */}
      <div className="flex shrink-0 items-center gap-2" data-testid="lumina-box-topbar-status">
        <div
          className="inline-flex h-7 items-center gap-1.5 text-xs font-medium text-slate-600 dark:text-slate-300"
          title={statusText}
          aria-label={statusText}
        >
          <span className={`h-2 w-2 shrink-0 rounded-full ${statusDotClass}`} aria-hidden="true" />
          <span className={`whitespace-nowrap ${lang === "en" ? "hidden 2xl:inline" : "hidden sm:inline"}`}>
            {compactStatusText}
          </span>
        </div>

        {effectiveCal !== null && (
          <div className="hidden items-center gap-2 text-[11px] font-medium 2xl:inline-flex">
            <span aria-hidden="true" className="text-slate-300 dark:text-slate-700">·</span>
            <span
              className={`inline-flex items-center gap-1 ${
                whiteCalReady
                  ? "text-emerald-700 dark:text-emerald-300"
                  : "text-amber-700 dark:text-amber-300"
              }`}
            >
              <span className={`h-1.5 w-1.5 rounded-full ${whiteCalReady ? "bg-emerald-500" : "bg-amber-500"}`} />
              {t("box_virtual_cal_white")}
            </span>
            <span
              className={`inline-flex items-center gap-1 ${
                blackCalReady
                  ? "text-emerald-700 dark:text-emerald-300"
                  : "text-amber-700 dark:text-amber-300"
              }`}
            >
              <span className={`h-1.5 w-1.5 rounded-full ${blackCalReady ? "bg-emerald-500" : "bg-amber-500"}`} />
              {t("box_virtual_cal_black")}
            </span>
          </div>
        )}

        {primaryAction && (
          <button
            type="button"
            disabled={primaryAction.disabled || switching}
            onClick={primaryAction.onClick}
            className={`inline-flex h-7 items-center whitespace-nowrap rounded-lg px-2.5 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-4 focus-visible:ring-[var(--focus-ring)] disabled:cursor-not-allowed disabled:opacity-45 ${
              primaryAction.primary
                ? "bg-blue-600 text-white hover:bg-blue-700"
                : "border border-[var(--surface-card-outline)] bg-transparent text-slate-600 hover:bg-[var(--surface-well)] hover:text-slate-900 dark:text-slate-300 dark:hover:text-white"
            }`}
          >
            {primaryAction.label}
          </button>
        )}

        <button
          type="button"
          aria-expanded={toolsOpen}
          title={t(toolsOpen ? "box_device_tools_close" : "box_device_tools_open")}
          data-testid="lumina-box-tools-toggle"
          onClick={() => setToolsOpen((value) => !value)}
          className={`inline-flex h-7 items-center gap-1 whitespace-nowrap rounded-lg px-2 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-4 focus-visible:ring-[var(--focus-ring)] ${
            toolsOpen
              ? "bg-blue-600/12 text-blue-700 dark:bg-blue-500/20 dark:text-blue-300"
              : "text-slate-500 hover:bg-[var(--surface-well)] hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-100"
          }`}
        >
          <WrenchScrewdriverIcon className="h-3.5 w-3.5 shrink-0" />
          <span>{t(toolsOpen ? "box_device_tools_close_short" : "box_device_tools_short")}</span>
          <ChevronDownIcon className={`h-3.5 w-3.5 shrink-0 transition-transform duration-200 ${toolsOpen ? "rotate-180" : ""}`} />
        </button>
      </div>
    </div>
  );

  return (
    <div className="flex h-full min-h-0 flex-col" data-testid="lumina-box-workspace">
      {/* Share the global secondary navigation row when mounted in App; fall back to inline row in standalone renders. */}
      {useExternalToolbar
        ? (toolbarHost ? createPortal(toolbarContent, toolbarHost) : null)
        : (
          <div className="shrink-0 px-3 pt-2.5 pb-1 sm:px-4 lg:px-6">
            <div className="flex w-full items-center justify-end">
              {toolbarContent}
            </div>
          </div>
        )}

      {(switching || switchFailed) && (
        <div className="shrink-0 px-3 pt-2 sm:px-4 lg:px-6">
          <p
            className="w-full text-xs text-slate-500 dark:text-slate-400"
            role="status"
            data-testid="lumina-box-workspace-switch-status"
          >
            {t(switchFailed ? "lumina_box_workspace_switch_failed" : "lumina_box_workspace_disconnecting")}
          </p>
        </div>
      )}

      {/* Collapsible Device Tools & Diagnostics Drawer (Remote OLED + Calibration + Logs) */}
      {toolsOpen && tab !== "guided" && <DeviceToolsDrawer store={activeStore} tab={tab} guidedBridge={guidedBridge} />}

      {/* Active Tab Content — Full Viewport Height, Zero Third Header Bar */}
      <div
        role="tabpanel"
        id={`lumina-box-${tab}-tabpanel`}
        aria-labelledby={`lumina-box-${tab}-tab`}
        className="flex min-h-0 flex-1 flex-col overflow-hidden"
        inert={switching}
        aria-busy={switching}
      >
        {tab === "guided" ? (
          <div
            className={`dock-scrollbar h-full min-h-0 overflow-y-auto ${toolsOpen ? "" : "[@media(min-width:1024px)_and_(min-height:700px)]:overflow-y-hidden"}`}
            data-testid="box-guide-scroll"
          >
            {toolsOpen && <DeviceToolsDrawer store={activeStore} tab={tab} guidedBridge={guidedBridge} />}
            <LuminaBoxGuidedCapture
              fitViewport={!toolsOpen}
              onBridgeChange={setGuidedBridge}
            />
          </div>
        ) : (
          <div className="min-h-0 flex-1 overflow-hidden">
            {tab === "material" ? <LuminaBoxMaterialPanel inWorkspace /> : <LuminaBoxStackSamplesPanel inWorkspace />}
          </div>
        )}
      </div>
    </div>
  );
}
