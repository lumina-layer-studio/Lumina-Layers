import type { BoxKey, BoxLiveSample, PanelFrame } from "../api/luminaBoxPanel";
import type { LuminaBoxMeasurement } from "../api/luminaBoxSerial";
import { BACKED_GRADIENT_THICKNESSES } from "../api/luminaBoxBackedGradient";

/** Real firmware page IDs encoded in the high byte of WouoUIComponent::panel_location(). */
export const FIRMWARE_PAGE = {
  MAIN: 0x01,
  THICKNESS: 0x02,
  AUTO_XYZ: 0x03,
  REFLECT: 0x04,
  TRANSMIT: 0x05,
  TRANS_T: 0x06,
  TD: 0x07,
  NEED_CAL: 0x08,
  WHITE_CAL: 0x09,
  BLACK_CAL: 0x0a,
  TRANS_CAL: 0x0b,
  MANUAL: 0x0c,
  MESSAGE: 0x0d,
} as const;

export interface FirmwareOledSnapshot {
  /** 16-bit panel_location() from firmware: (pageId << 8) | selectItem. Defaults to 0x0100 (Main > Auto). */
  loc: number;
  /** 3-bit calibration mask from firmware: bit0=white, bit1=black, bit2=transmit baseline. */
  cal: number;
  /** True while measurement or calibration is running (drives MsgWin copy on 0x0d00). */
  busy: boolean;
  /** Structured live manual telemetry from firmware (xyz, lux, lights). Never reads panelFrame.pixels. */
  live?: BoxLiveSample | null;
  /** Optimistic light overrides for 0 ms virtual button responsiveness on Manual page. */
  lightOverride?: { l1: boolean; l2: boolean } | null;
  /** Last completed measurement (populates result pages 0x03..0x07). */
  lastMeasurement?: LuminaBoxMeasurement | null;
  /** Selected thickness index (0..6) for radio indicator on 0x02 and main_page Transmit status. */
  thicknessIndex?: number;
  /** Optional message override when on 0x0d00. */
  messageText?: string;
}

export interface FirmwareListRow {
  text: string;
  rightText?: string;
  checkbox?: { checked: boolean };
}

export interface FirmwareRenderedPage {
  kind: "list" | "manual" | "message";
  pageId: number;
  selectItem: number;
  rows?: FirmwareListRow[];
  scrollable?: boolean;
  manual?: {
    selected: 0 | 1;
    l1On: boolean;
    l2On: boolean;
    x: string;
    y: string;
    z: string;
    lux: string;
  };
  messageLines?: string[];
}

export interface LocalOledNavState {
  loc: number;
  thicknessIndex: number;
  l1On: boolean;
  l2On: boolean;
  /** Timestamp (ms) until which optimistic local key navigation leads stale polled frames. */
  optimisticUntil: number;
  /** Firmware frame revision observed when the local key press was issued. */
  baseRev: number | null;
}

export function createInitialLocalOledNavState(): LocalOledNavState {
  return {
    loc: (FIRMWARE_PAGE.MAIN << 8) | 0,
    thicknessIndex: 0,
    l1On: false,
    l2On: false,
    optimisticUntil: 0,
    baseRev: null,
  };
}

/** 1:1 faithful local WouoUI menu state transition for 0 ms virtual button responsiveness. */
export function applySimulatedButtonKey(
  state: LocalOledNavState,
  key: BoxKey,
  cal: number,
  now: number,
  baseRev: number | null,
): LocalOledNavState {
  const pageId = (state.loc >>> 8) & 0xff;
  const sel = state.loc & 0xff;
  const whiteCal = (cal & 1) !== 0;
  const blackCal = (cal & 2) !== 0;
  const transCal = (cal & 4) !== 0;
  const reflectCal = whiteCal && blackCal;

  let nextLoc = state.loc;
  let nextThickness = state.thicknessIndex;
  let nextL1 = state.l1On;
  let nextL2 = state.l2On;

  if (key === "back") {
    // Matches WouoUIComponent::send_back() -> show_main() keeping main selection
    nextLoc = (FIRMWARE_PAGE.MAIN << 8) | (pageId === FIRMWARE_PAGE.MAIN ? sel : 0);
  } else if (pageId === FIRMWARE_PAGE.MAIN) {
    if (key === "up") {
      nextLoc = (FIRMWARE_PAGE.MAIN << 8) | ((sel + 6) % 7);
    } else if (key === "down") {
      nextLoc = (FIRMWARE_PAGE.MAIN << 8) | ((sel + 1) % 7);
    } else if (key === "ok") {
      switch (sel) {
        case 0: // > Auto
          nextLoc = !reflectCal
            ? (FIRMWARE_PAGE.NEED_CAL << 8)
            : !transCal
              ? (FIRMWARE_PAGE.TRANS_CAL << 8)
              : (FIRMWARE_PAGE.THICKNESS << 8) | nextThickness;
          break;
        case 1: // > Reflect
          nextLoc = !reflectCal
            ? (FIRMWARE_PAGE.NEED_CAL << 8)
            : (FIRMWARE_PAGE.THICKNESS << 8) | nextThickness;
          break;
        case 2: // > Transmit
          nextLoc = !transCal
            ? (FIRMWARE_PAGE.TRANS_CAL << 8)
            : (FIRMWARE_PAGE.THICKNESS << 8) | nextThickness;
          break;
        case 3: // > Manual
          nextLoc = (FIRMWARE_PAGE.MANUAL << 8) | 0;
          nextL1 = false;
          nextL2 = false;
          break;
        case 4: // > White Cal
          nextLoc = FIRMWARE_PAGE.WHITE_CAL << 8;
          break;
        case 5: // > Black Cal
          nextLoc = FIRMWARE_PAGE.BLACK_CAL << 8;
          break;
        case 6: // > Trans Cal
          nextLoc = FIRMWARE_PAGE.TRANS_CAL << 8;
          break;
        default:
          break;
      }
    }
  } else if (pageId === FIRMWARE_PAGE.THICKNESS) {
    const count = BACKED_GRADIENT_THICKNESSES.length;
    if (key === "up") {
      nextLoc = (FIRMWARE_PAGE.THICKNESS << 8) | ((sel + count - 1) % count);
    } else if (key === "down") {
      nextLoc = (FIRMWARE_PAGE.THICKNESS << 8) | ((sel + 1) % count);
    } else if (key === "ok") {
      nextThickness = sel;
      nextLoc = FIRMWARE_PAGE.MESSAGE << 8;
    }
  } else if (pageId === FIRMWARE_PAGE.MANUAL) {
    if (key === "up" || key === "down") {
      nextLoc = (FIRMWARE_PAGE.MANUAL << 8) | (sel === 0 ? 1 : 0);
    } else if (key === "ok") {
      if (sel === 0) nextL1 = !nextL1;
      else nextL2 = !nextL2;
    }
  } else if (
    pageId === FIRMWARE_PAGE.AUTO_XYZ
    || pageId === FIRMWARE_PAGE.REFLECT
    || pageId === FIRMWARE_PAGE.TRANSMIT
    || pageId === FIRMWARE_PAGE.TRANS_T
    || pageId === FIRMWARE_PAGE.TD
  ) {
    if (key === "ok") {
      nextLoc = (FIRMWARE_PAGE.THICKNESS << 8) | nextThickness;
    } else if (key === "down") {
      const cycle = [
        FIRMWARE_PAGE.AUTO_XYZ,
        FIRMWARE_PAGE.REFLECT,
        FIRMWARE_PAGE.TRANS_T,
        FIRMWARE_PAGE.TD,
        FIRMWARE_PAGE.TRANSMIT,
      ];
      const idx = cycle.indexOf(pageId as (typeof cycle)[number]);
      nextLoc = (cycle[(idx + 1) % cycle.length] << 8) | 0;
    } else if (key === "up") {
      const cycle = [
        FIRMWARE_PAGE.AUTO_XYZ,
        FIRMWARE_PAGE.REFLECT,
        FIRMWARE_PAGE.TRANS_T,
        FIRMWARE_PAGE.TD,
        FIRMWARE_PAGE.TRANSMIT,
      ];
      const idx = cycle.indexOf(pageId as (typeof cycle)[number]);
      nextLoc = (cycle[(idx + cycle.length - 1) % cycle.length] << 8) | 0;
    }
  } else if (
    pageId === FIRMWARE_PAGE.NEED_CAL
    || pageId === FIRMWARE_PAGE.WHITE_CAL
    || pageId === FIRMWARE_PAGE.BLACK_CAL
    || pageId === FIRMWARE_PAGE.TRANS_CAL
  ) {
    if (key === "ok") {
      nextLoc = FIRMWARE_PAGE.MESSAGE << 8;
    }
  }

  return {
    loc: nextLoc,
    thicknessIndex: nextThickness,
    l1On: nextL1,
    l2On: nextL2,
    optimisticUntil: now + 900,
    baseRev,
  };
}

/** Extract a FirmwareOledSnapshot from serial store fields + local optimistic nav state.
 * Never reads panelFrame.pixels. */
export function resolveFirmwareOledSnapshot(
  frame: Pick<PanelFrame, "loc" | "cal" | "busy" | "rev" | "live"> | null | undefined,
  lastMeasurement: LuminaBoxMeasurement | null | undefined,
  localNav: LocalOledNavState,
  now: number,
): FirmwareOledSnapshot {
  const thicknessFromMeasurement = lastMeasurement
    ? BACKED_GRADIENT_THICKNESSES.findIndex((t) => Math.abs(t - lastMeasurement.thickness_mm) < 0.005)
    : -1;
  const effectiveThickness = thicknessFromMeasurement >= 0 ? thicknessFromMeasurement : localNav.thicknessIndex;

  if (!frame) {
    return {
      loc: localNav.loc,
      cal: 0,
      busy: false,
      live: null,
      lightOverride: { l1: localNav.l1On, l2: localNav.l2On },
      lastMeasurement: lastMeasurement ?? null,
      thicknessIndex: effectiveThickness,
    };
  }

  const hwMoved = localNav.baseRev !== null && frame.rev !== localNav.baseRev;
  const useOptimistic = !hwMoved && now < localNav.optimisticUntil;
  const effectiveLoc = useOptimistic
    ? localNav.loc
    : (frame.loc > 0 ? frame.loc : (FIRMWARE_PAGE.MAIN << 8));

  return {
    loc: effectiveLoc,
    cal: frame.cal,
    busy: useOptimistic ? (effectiveLoc >>> 8) === FIRMWARE_PAGE.MESSAGE : frame.busy,
    live: frame.live ?? null,
    lightOverride: useOptimistic ? { l1: localNav.l1On, l2: localNav.l2On } : null,
    lastMeasurement: lastMeasurement ?? null,
    thicknessIndex: effectiveThickness,
  };
}
