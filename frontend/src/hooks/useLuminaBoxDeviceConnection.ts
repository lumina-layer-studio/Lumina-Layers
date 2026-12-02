import { useCallback, useEffect, useRef, useState } from "react";
import {
  getLuminaBoxSerialApi,
  LUMINA_BOX_USB_PRODUCT_ID,
  LUMINA_BOX_USB_VENDOR_ID,
  type LuminaBoxSerialPort,
} from "../api/luminaBoxSerial";
import { useLuminaBoxGuidedSerialStore as store } from "../stores/luminaBoxGuidedSerialStore";

export type BoxConnectionState = "waiting" | "connecting" | "connected" | "reconnecting"
  | "multiple" | "authorize" | "unsupported" | "failed" | "paused";

const DISCOVERY_INTERVAL_MS = 1500;
const HOTPLUG_DEBOUNCE_MS = 120;

const isOfficialUsbPort = (port: LuminaBoxSerialPort): boolean => {
  const info = port.getInfo?.();
  return !!info && info.usbVendorId === LUMINA_BOX_USB_VENDOR_ID && info.usbProductId === LUMINA_BOX_USB_PRODUCT_ID;
};

/** Filter out unrelated USB devices while preferring exact official ESP32-C3 (0x303a:0x1001) matches. */
function selectCandidatePorts(ports: LuminaBoxSerialPort[]): LuminaBoxSerialPort[] {
  const eligible = ports.filter((port) => {
    const info = port.getInfo?.();
    return !info || (info.usbVendorId === LUMINA_BOX_USB_VENDOR_ID && info.usbProductId === LUMINA_BOX_USB_PRODUCT_ID);
  });
  if (eligible.length <= 1) return eligible;
  const exactOfficial = eligible.filter(isOfficialUsbPort);
  return exactOfficial.length === 1 ? exactOfficial : eligible;
}

/** Discover silently on mount and USB hot-plug; confirm the BOX protocol before showing a ready device. */
export function useLuminaBoxDeviceConnection(acquisitionBusy: boolean) {
  const [enabled, setEnabled] = useState(true);
  const [state, setState] = useState<BoxConnectionState>("waiting");
  const locked = useRef(acquisitionBusy);
  locked.current = acquisitionBusy;
  const generation = useRef(0);
  useEffect(() => () => { generation.current++; }, []);
  const hadDevice = useRef(false);
  const retryAt = useRef(0);

  useEffect(() => {
    if (!enabled) { setState("paused"); return; }
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let connectedAt = 0;
    let visibleSince = 0;
    let attempted = false;
    let running = false;
    let rerunRequested = false;

    const schedule = (delayMs: number) => {
      if (cancelled) return;
      if (timer !== undefined) clearTimeout(timer);
      timer = setTimeout(() => { void tick(); }, delayMs);
    };

    const tick = async () => {
      if (cancelled || document.hidden) return;
      if (running) {
        rerunRequested = true;
        return;
      }
      running = true;
      rerunRequested = false;
      try {
        const serial = store.getState();
        if (serial.status === "connected") {
          connectedAt ||= Date.now();
          if (serial.panelFrame) {
            attempted = false;
            hadDevice.current = true;
            setState("connected");
            // Connected & verified: never call getPorts(); only run lightweight frame-silence watchdog.
            const silenceLimit = serial.panelFrame.busy ? 30000 : 5000;
            if (!locked.current && Date.now() - Math.max(visibleSince, serial.panelFrame.receivedAt) > silenceLimit) {
              await serial.disconnect("connection_lost");
              if (!cancelled) setState("reconnecting");
            }
          } else if (!locked.current && Date.now() - Math.max(visibleSince, connectedAt) > 3500) {
            await serial.disconnect("wrong_device");
            retryAt.current = Date.now() + 15000;
            if (!cancelled) setState("failed");
          } else {
            setState("connecting");
          }
          return;
        }
        connectedAt = 0;
        if (serial.status !== "disconnected") { setState("connecting"); return; }
        if (locked.current || Date.now() < retryAt.current) return;
        if (attempted && serial.issue) {
          attempted = false;
          retryAt.current = Date.now() + 5000;
          setState("failed");
          return;
        }
        const api = getLuminaBoxSerialApi();
        if (!api) { setState("unsupported"); return; }
        if (!api.getPorts) { setState("authorize"); return; }
        const ports = selectCandidatePorts(await api.getPorts());
        if (cancelled || document.hidden || store.getState().status !== "disconnected") return;
        if (ports.length > 1) { setState("multiple"); return; }
        if (!ports.length) {
          setState(hadDevice.current ? "reconnecting" : api.discovery === "native" ? "waiting" : "authorize");
          return;
        }
        setState("connecting");
        attempted = true;
        store.getState().connectPanel(ports[0]);
      } catch (error) {
        if (cancelled) return;
        setState(error instanceof Error && error.message === "serial_multiple_devices" ? "multiple" : "failed");
        retryAt.current = Date.now() + 5000;
      } finally {
        running = false;
        if (!cancelled) {
          schedule(rerunRequested ? HOTPLUG_DEBOUNCE_MS : DISCOVERY_INTERVAL_MS);
        }
      }
    };

    const serialApi = getLuminaBoxSerialApi();
    const handleHotplug = () => {
      if (cancelled || locked.current) return;
      retryAt.current = 0;
      attempted = false;
      schedule(HOTPLUG_DEBOUNCE_MS);
    };
    serialApi?.addEventListener?.("connect", handleHotplug);
    serialApi?.addEventListener?.("disconnect", handleHotplug);

    const visibility = () => {
      if (timer !== undefined) clearTimeout(timer);
      if (!document.hidden) {
        visibleSince = Date.now();
        schedule(0);
      }
    };
    document.addEventListener("visibilitychange", visibility);
    schedule(0);
    return () => {
      cancelled = true;
      document.removeEventListener("visibilitychange", visibility);
      if (timer !== undefined) clearTimeout(timer);
      serialApi?.removeEventListener?.("connect", handleHotplug);
      serialApi?.removeEventListener?.("disconnect", handleHotplug);
    };
  }, [enabled]);

  const choose = useCallback(() => {
    if (locked.current) return;
    const ticket = ++generation.current;
    retryAt.current = 0;
    setEnabled(true);
    const serial = store.getState();
    if (serial.status !== "disconnected") {
      void serial.disconnect().then(() => {
        if (ticket === generation.current && !locked.current && store.getState().status === "disconnected") store.getState().connectPanel();
      });
      return;
    }
    serial.connectPanel();
  }, []);
  const pause = useCallback(() => {
    generation.current++;
    setEnabled(false);
    setState("paused");
    void store.getState().disconnect();
  }, []);
  const resume = useCallback(() => {
    retryAt.current = 0;
    setEnabled(true);
  }, []);

  return { state, enabled, choose, pause, resume };
}
