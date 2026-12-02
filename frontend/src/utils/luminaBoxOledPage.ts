import { BACKED_GRADIENT_THICKNESSES } from "../api/luminaBoxBackedGradient";
import { FIRMWARE_PAGE, type FirmwareListRow, type FirmwareOledSnapshot, type FirmwareRenderedPage } from "./luminaBoxOledNavigation";

function formatReflectValue(value: number | undefined, percent: boolean): string {
  if (value === undefined || !Number.isFinite(value)) return "—";
  const str = value.toFixed(1);
  if (str.length > 6) return "OVER";
  return percent ? `${str}%` : str;
}

function formatFloat1(value: number | undefined): string {
  if (value === undefined || !Number.isFinite(value)) return "—";
  return value.toFixed(1);
}

function xyzToDisplayRgb(xyz: readonly [number, number, number]): { r: number; g: number; b: number; hex: string; clipped: boolean } {
  const x = xyz[0] / 100;
  const y = xyz[1] / 100;
  const z = xyz[2] / 100;
  const rLin = 3.2406 * x - 1.5372 * y - 0.4986 * z;
  const gLin = -0.9689 * x + 1.8758 * y + 0.0415 * z;
  const bLin = 0.0557 * x - 0.204 * y + 1.057 * z;
  const clipped = rLin < 0 || rLin > 1 || gLin < 0 || gLin > 1 || bLin < 0 || bLin > 1;
  const gamma = (c: number) => {
    const cl = Math.min(1, Math.max(0, c));
    return cl <= 0.0031308 ? 12.92 * cl : 1.055 * Math.pow(cl, 1 / 2.4) - 0.055;
  };
  const r = Math.round(gamma(rLin) * 255);
  const g = Math.round(gamma(gLin) * 255);
  const b = Math.round(gamma(bLin) * 255);
  const hex = `#${[r, g, b].map((c) => c.toString(16).padStart(2, "0").toUpperCase()).join("")}`;
  return { r, g, b, hex, clipped };
}

/** Build the 1:1 firmware page model matching components/wououi/wououi_component.cpp. */
export function buildFirmwareRenderedPage(snapshot: FirmwareOledSnapshot): FirmwareRenderedPage {
  const pageId = ((snapshot.loc >>> 8) & 0xff) || FIRMWARE_PAGE.MAIN;
  const rawSel = snapshot.loc & 0xff;
  const whiteCal = (snapshot.cal & 1) !== 0;
  const blackCal = (snapshot.cal & 2) !== 0;
  const transCal = (snapshot.cal & 4) !== 0;
  const reflectCal = whiteCal && blackCal;
  const thicknessIdx = Math.max(0, Math.min(BACKED_GRADIENT_THICKNESSES.length - 1, snapshot.thicknessIndex ?? 0));
  const thicknessMm = BACKED_GRADIENT_THICKNESSES[thicknessIdx] ?? 0.08;

  // 0x0c: Manual page (exact manual_page_show layout)
  if (pageId === FIRMWARE_PAGE.MANUAL) {
    const lights = snapshot.live?.lights;
    const l1On = snapshot.lightOverride
      ? snapshot.lightOverride.l1
      : (lights === "transmit" || lights === "mixed");
    const l2On = snapshot.lightOverride
      ? snapshot.lightOverride.l2
      : (lights === "reflect" || lights === "mixed");
    const xyz = snapshot.live?.xyz;
    return {
      kind: "manual",
      pageId,
      selectItem: rawSel === 1 ? 1 : 0,
      manual: {
        selected: rawSel === 1 ? 1 : 0,
        l1On,
        l2On,
        x: formatFloat1(xyz?.[0]),
        y: formatFloat1(xyz?.[1]),
        z: formatFloat1(xyz?.[2]),
        lux: formatFloat1(snapshot.live?.lux),
      },
    };
  }

  // 0x0d: Message window (WouoUI_MsgWin)
  if (pageId === FIRMWARE_PAGE.MESSAGE) {
    const rawMsg = snapshot.messageText ?? (snapshot.busy ? "Detecting...\nPlease wait" : "LuminaBox");
    return {
      kind: "message",
      pageId,
      selectItem: 0,
      messageLines: rawMsg.split("\n"),
    };
  }

  // 0x02: Thickness radio list
  if (pageId === FIRMWARE_PAGE.THICKNESS) {
    const rows: FirmwareListRow[] = BACKED_GRADIENT_THICKNESSES.map((t, index) => ({
      text: `# ${t.toFixed(2)} mm`,
      checkbox: { checked: index === thicknessIdx },
    }));
    return {
      kind: "list",
      pageId,
      selectItem: Math.min(rawSel, rows.length - 1),
      rows,
      scrollable: true,
    };
  }

  // Extract latest measurement channels for result pages (0x03..0x07)
  const meas = snapshot.lastMeasurement;
  const refl = meas && (meas.mode === "auto" || meas.mode === "reflect") ? meas.reflectance_xyz : undefined;
  const trans = meas && (meas.mode === "auto" || meas.mode === "transmit") ? meas.transmittance_xyz : undefined;
  const aboveRef = refl?.some((v) => Number.isFinite(v) && v > 100);

  if (pageId === FIRMWARE_PAGE.AUTO_XYZ) {
    const rows: FirmwareListRow[] = [
      { text: aboveRef ? "- R>100% / T (%)" : "- R/T (%)" },
      { text: `> X R${formatReflectValue(refl?.[0], true)}`, rightText: `T${formatFloat1(trans?.[0])}%` },
      { text: `> Y R${formatReflectValue(refl?.[1], true)}`, rightText: `T${formatFloat1(trans?.[1])}%` },
      { text: `> Z R${formatReflectValue(refl?.[2], true)}`, rightText: `T${formatFloat1(trans?.[2])}%` },
    ];
    return { kind: "list", pageId, selectItem: 0, rows, scrollable: false };
  }

  if (pageId === FIRMWARE_PAGE.REFLECT) {
    const rgb = refl && xyzToDisplayRgb(refl);
    const rows: FirmwareListRow[] = [
      { text: aboveRef ? "- Reflect >100%" : "- Reflect" },
      { text: "> RGB", rightText: rgb ? `${rgb.clipped ? "*" : ""}${rgb.r},${rgb.g},${rgb.b}` : "—" },
      { text: "> HEX", rightText: rgb?.hex ?? "—" },
      { text: `> X ${formatReflectValue(refl?.[0], false)}`, rightText: `Y ${formatReflectValue(refl?.[1], false)}` },
      { text: `> Z ${formatReflectValue(refl?.[2], false)}` },
    ];
    return { kind: "list", pageId, selectItem: 0, rows, scrollable: false };
  }

  if (pageId === FIRMWARE_PAGE.TRANSMIT) {
    const rgb = trans && xyzToDisplayRgb(trans);
    const sum = trans ? trans[0] + trans[1] + trans[2] : 0;
    const cieX = trans && sum > 0 ? (trans[0] / sum).toFixed(4) : "N/A";
    const cieY = trans && sum > 0 ? (trans[1] / sum).toFixed(4) : "N/A";
    const rows: FirmwareListRow[] = [
      { text: "- Transmitted light" },
      { text: "> RGB", rightText: rgb ? `${rgb.clipped ? "*" : ""}${rgb.r},${rgb.g},${rgb.b}` : "—" },
      { text: "> HEX", rightText: rgb?.hex ?? "—" },
      { text: "> x", rightText: cieX },
      { text: "> y", rightText: cieY },
    ];
    return { kind: "list", pageId, selectItem: 0, rows, scrollable: false };
  }

  if (pageId === FIRMWARE_PAGE.TRANS_T) {
    const rows: FirmwareListRow[] = [
      { text: "- Transmittance" },
      { text: "> T X", rightText: `${formatFloat1(trans?.[0])}%` },
      { text: "> T Y", rightText: `${formatFloat1(trans?.[1])}%` },
      { text: "> T Z", rightText: `${formatFloat1(trans?.[2])}%` },
    ];
    return { kind: "list", pageId, selectItem: 0, rows, scrollable: false };
  }

  if (pageId === FIRMWARE_PAGE.TD) {
    const calcTd = (tPct: number | undefined) => {
      if (tPct === undefined) return "—";
      if (!(tPct > 0 && tPct < 100)) return "N/A";
      const val = -thicknessMm / Math.log(tPct / 100);
      return Number.isFinite(val) ? val.toFixed(2) : "N/A";
    };
    const rows: FirmwareListRow[] = [
      { text: "- Material TD" },
      { text: "> TD X", rightText: calcTd(trans?.[0]) },
      { text: "> TD Y", rightText: calcTd(trans?.[1]) },
      { text: "> TD Z", rightText: calcTd(trans?.[2]) },
      { text: "> Meta", rightText: `d=${thicknessMm.toFixed(2)} T=${formatFloat1(trans?.[1])}%` },
    ];
    return { kind: "list", pageId, selectItem: 0, rows, scrollable: false };
  }

  if (pageId === FIRMWARE_PAGE.NEED_CAL) {
    const rows: FirmwareListRow[] = !whiteCal
      ? [
          { text: "- Need Calibration" },
          { text: "- White cal first" },
          { text: "- then black cal" },
          { text: "- OK: White Cal" },
          { text: "- Back: Home" },
        ]
      : !blackCal
        ? [
            { text: "- Need Calibration" },
            { text: "- Black cal needed" },
            { text: "- for reflection" },
            { text: "- OK: Black Cal" },
            { text: "- Back: Home" },
          ]
        : [
            { text: "- Need Calibration" },
            { text: "- Calibration OK" },
            { text: "- Ready" },
            { text: "- OK: Continue" },
            { text: "- Back: Home" },
          ];
    return { kind: "list", pageId, selectItem: 0, rows, scrollable: false };
  }

  if (pageId === FIRMWARE_PAGE.WHITE_CAL) {
    const rows: FirmwareListRow[] = [
      { text: "- White Calibration" },
      { text: whiteCal ? "- Already done" : "- Place white ref" },
      { text: whiteCal ? "- Re-calibrate?" : "- Press OK" },
      { text: "- OK: White Cal" },
      { text: "- Back: Exit" },
    ];
    return { kind: "list", pageId, selectItem: 0, rows, scrollable: false };
  }

  if (pageId === FIRMWARE_PAGE.BLACK_CAL) {
    const rows: FirmwareListRow[] = [
      { text: "- Black Calibration" },
      { text: blackCal ? "- Already done" : "- Place black ref" },
      { text: blackCal ? "- Re-calibrate?" : "- Press OK" },
      { text: "- OK: Black Cal" },
      { text: "- Back: Exit" },
    ];
    return { kind: "list", pageId, selectItem: 0, rows, scrollable: false };
  }

  if (pageId === FIRMWARE_PAGE.TRANS_CAL) {
    const rows: FirmwareListRow[] = [
      { text: "- Trans Calibration" },
      { text: "- Remove sample" },
      { text: "- Leave path empty" },
      { text: "- OK: Save baseline" },
      { text: "- Back: Cancel" },
    ];
    return { kind: "list", pageId, selectItem: 0, rows, scrollable: false };
  }

  // 0x01: Main Menu (default firmware home page)
  const reflStatus = reflectCal ? "Ready" : "NeedCal";
  const autoStatus = reflectCal && !transCal ? "NeedTCal" : reflStatus;
  const transStatus = transCal ? `d=${thicknessMm.toFixed(2)}` : "NeedCal";
  const rows: FirmwareListRow[] = [
    { text: "> Auto", rightText: autoStatus },
    { text: "> Reflect", rightText: reflStatus },
    { text: "> Transmit", rightText: transStatus },
    { text: "> Manual" },
    { text: "> White Cal", rightText: whiteCal ? "DONE" : "Empty" },
    { text: "> Black Cal", rightText: blackCal ? "DONE" : "Empty" },
    { text: "> Trans Cal", rightText: transCal ? "DONE" : "Empty" },
  ];
  return {
    kind: "list",
    pageId: FIRMWARE_PAGE.MAIN,
    selectItem: Math.min(rawSel, rows.length - 1),
    rows,
    scrollable: true,
  };
}

export function getFirmwareOledSignature(page: FirmwareRenderedPage): string {
  if (page.kind === "manual" && page.manual) {
    const m = page.manual;
    return `manual|${m.selected}|${m.l1On ? 1 : 0}|${m.l2On ? 1 : 0}|${m.x}|${m.y}|${m.z}|${m.lux}`;
  }
  if (page.kind === "message") {
    return `msg|${(page.messageLines ?? []).join("\\n")}`;
  }
  return `list|${page.pageId}|${page.selectItem}|${page.scrollable ? 1 : 0}|${(page.rows ?? [])
    .map((r) => `${r.text}:${r.rightText ?? ""}:${r.checkbox ? (r.checkbox.checked ? "1" : "0") : ""}`)
    .join(";")}`;
}
