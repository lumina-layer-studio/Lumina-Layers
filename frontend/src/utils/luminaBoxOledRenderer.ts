import type { FirmwareRenderedPage } from "./luminaBoxOledNavigation";

/** Exact 8x HiDPI coordinate scale of the physical Lumina Box 128x64 SSD1306 OLED. */
const OLED_LOGICAL_WIDTH = 128;
const OLED_LOGICAL_HEIGHT = 64;
const OLED_SCALE = 8;
export const OLED_CANVAS_WIDTH = OLED_LOGICAL_WIDTH * OLED_SCALE; // 1024
export const OLED_CANVAS_HEIGHT = OLED_LOGICAL_HEIGHT * OLED_SCALE; // 512

// Exact monochrome SSD1306 phosphor palette matching drawBoxFrame() in luminaBoxPanel.ts.
const OLED_BG = "#071116";
const OLED_FG = "#dcf6f4";

// Exact WouoUI_conf.h / WouoUI_page.h logical constants (128x64 space).
const LIST_FONT_H = 8;
const LIST_TEXT_U_S = 3;
const LIST_TEXT_D_S = 2;
const LIST_LINE_H = LIST_FONT_H + LIST_TEXT_U_S + LIST_TEXT_D_S; // 13
const LIST_TEXT_L_S = 3;
const LIST_BAR_W = 3;
const LIST_TEXT_R_S = 3 + LIST_BAR_W; // 6
const LIST_IND_BOX_R = 2;
const CHECK_BOX_F_W = LIST_FONT_H; // 8
const CHECK_BOX_F_H = LIST_FONT_H; // 8
const CHECK_BOX_R = 2;
const CHECK_BOX_D_S = 1;
const CHECK_BOX_D_W = CHECK_BOX_F_W - 2 * (CHECK_BOX_D_S + 1); // 4
const CHECK_BOX_D_H = CHECK_BOX_F_H - 2 * (CHECK_BOX_D_S + 1); // 4
const CHECK_BOX_D_R = 1;
const MSG_WIN_W = 100;
const MSG_WIN_R = 2;
const MSG_WIN_FONT_MARGIN = 4;

function drawRoundedRect(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  r: number,
) {
  const radius = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + radius, y);
  ctx.lineTo(x + w - radius, y);
  ctx.quadraticCurveTo(x + w, y, x + w, y + radius);
  ctx.lineTo(x + w, y + h - radius);
  ctx.quadraticCurveTo(x + w, y + h, x + w - radius, y + h);
  ctx.lineTo(x + radius, y + h);
  ctx.quadraticCurveTo(x, y + h, x, y + h - radius);
  ctx.lineTo(x, y + radius);
  ctx.quadraticCurveTo(x, y, x + radius, y);
  ctx.closePath();
}

const OLED_MONO_FONT = '600 58px "JetBrains Mono", "Cascadia Mono", Consolas, ui-monospace, monospace';

function measureLogicalWidth(ctx: CanvasRenderingContext2D, text: string): number {
  const measured = ctx.measureText(text)?.width ?? 0;
  if (measured > 0) return measured / OLED_SCALE;
  return text.length * 5.6;
}

/** Draw a WouoUI ListPage at exact 8x HiDPI scale (1024x512). */
function paintListPage(ctx: CanvasRenderingContext2D, page: FirmwareRenderedPage) {
  const S = OLED_SCALE;
  const rows = page.rows ?? [];
  const selectItem = Math.max(0, Math.min(rows.length - 1, page.selectItem));
  const visibleRows = page.scrollable ? Math.floor(OLED_LOGICAL_HEIGHT / LIST_LINE_H) : Math.max(1, rows.length);
  const indicatorY = selectItem < visibleRows
    ? selectItem * LIST_LINE_H
    : OLED_LOGICAL_HEIGHT - LIST_LINE_H;
  const offsetY = indicatorY - selectItem * LIST_LINE_H;

  ctx.font = OLED_MONO_FONT;
  ctx.textBaseline = "middle";

  for (let i = 0; i < rows.length; i += 1) {
    const rowY = offsetY + i * LIST_LINE_H;
    if (rowY + LIST_LINE_H <= 0 || rowY >= OLED_LOGICAL_HEIGHT) continue;

    const row = rows[i];
    const isSelected = i === selectItem;
    const textCenterY = (rowY + LIST_TEXT_U_S + LIST_FONT_H / 2) * S;

    // Right-hand value or radio checkbox (always drawn in OLED_FG on OLED_BG)
    let rightReserved = LIST_TEXT_R_S;
    if (row.checkbox) {
      const bx = OLED_LOGICAL_WIDTH - LIST_TEXT_R_S - CHECK_BOX_F_W;
      const by = rowY + LIST_TEXT_U_S;
      drawRoundedRect(ctx, bx * S, by * S, CHECK_BOX_F_W * S, CHECK_BOX_F_H * S, CHECK_BOX_R * S);
      ctx.strokeStyle = OLED_FG;
      ctx.lineWidth = 1 * S;
      ctx.stroke();
      if (row.checkbox.checked) {
        const dx = bx + CHECK_BOX_D_S + 1;
        const dy = by + CHECK_BOX_D_S + 1;
        drawRoundedRect(ctx, dx * S, dy * S, CHECK_BOX_D_W * S, CHECK_BOX_D_H * S, CHECK_BOX_D_R * S);
        ctx.fillStyle = OLED_FG;
        ctx.fill();
      }
      rightReserved = LIST_TEXT_R_S + CHECK_BOX_F_W + 2;
    } else if (row.rightText) {
      const valW = measureLogicalWidth(ctx, row.rightText);
      ctx.textAlign = "right";
      ctx.fillStyle = OLED_FG;
      ctx.fillText(row.rightText, (OLED_LOGICAL_WIDTH - LIST_TEXT_R_S) * S, textCenterY);
      rightReserved = LIST_TEXT_R_S + valW + 3;
    }

    const maxLabelLogicalW = Math.max(20, OLED_LOGICAL_WIDTH - rightReserved - LIST_TEXT_L_S * 2);
    const labelLogicalW = Math.min(measureLogicalWidth(ctx, row.text), maxLabelLogicalW);

    if (isSelected) {
      // Exact WouoUI inverted selection pill (PenColor 2 XOR) wrapping the left option label
      const indW = LIST_TEXT_L_S * 2 + labelLogicalW;
      drawRoundedRect(ctx, 0, rowY * S, indW * S, LIST_LINE_H * S, LIST_IND_BOX_R * S);
      ctx.fillStyle = OLED_FG;
      ctx.fill();
      ctx.fillStyle = OLED_BG;
    } else {
      ctx.fillStyle = OLED_FG;
    }

    ctx.textAlign = "left";
    ctx.fillText(row.text, LIST_TEXT_L_S * S, textCenterY, maxLabelLogicalW * S);
  }

  // Exact WouoUI_ListPageScrollBarCtrl on right edge (scrollable pages only)
  if (page.scrollable && rows.length > 1) {
    const barLeft = (OLED_LOGICAL_WIDTH - LIST_BAR_W) * S;
    const barW = LIST_BAR_W * S;
    const centerX = (OLED_LOGICAL_WIDTH - Math.floor(LIST_BAR_W / 2) - 1) * S;
    const thumbH = (Math.floor((selectItem * OLED_LOGICAL_HEIGHT) / (rows.length - 1)) + 1) * S;

    ctx.fillStyle = OLED_FG;
    // Top cap (y = 0)
    ctx.fillRect(barLeft, 0, barW, 1 * S);
    // Bottom cap (y = 63)
    ctx.fillRect(barLeft, (OLED_LOGICAL_HEIGHT - 1) * S, barW, 1 * S);
    // Vertical rail (1 logical px wide)
    ctx.fillRect(centerX, 0, 1 * S, OLED_CANVAS_HEIGHT);
    // Progress thumb from top to current item
    ctx.fillRect(barLeft, 0, barW, Math.min(OLED_CANVAS_HEIGHT, thumbH));
  }
}

/** Draw manual_page_show() from wououi_component.cpp lines 134-159 at exact 8x HiDPI scale. */
function paintManualPage(ctx: CanvasRenderingContext2D, manual: NonNullable<FirmwareRenderedPage["manual"]>) {
  const S = OLED_SCALE;
  ctx.font = OLED_MONO_FONT;
  ctx.textBaseline = "middle";
  ctx.textAlign = "left";

  // Header: "Manual" at (3, 2) + horizontal line at y = 11
  ctx.fillStyle = OLED_FG;
  ctx.fillText("Manual", 3 * S, (2 + LIST_FONT_H / 2) * S);
  ctx.fillRect(0, 11 * S, OLED_CANVAS_WIDTH, 1 * S);

  // L1 & L2 buttons: manual_draw_button(3, "L1 ON/OFF", sel==0) & (68, "L2 ON/OFF", sel==1)
  const buttons = [
    { x: 3, text: `L1 ${manual.l1On ? "ON" : "OFF"}`, selected: manual.selected === 0 },
    { x: 68, text: `L2 ${manual.l2On ? "ON" : "OFF"}`, selected: manual.selected === 1 },
  ];
  for (const btn of buttons) {
    drawRoundedRect(ctx, btn.x * S, 13 * S, 54 * S, 13 * S, 2 * S);
    if (btn.selected) {
      ctx.fillStyle = OLED_FG;
      ctx.fill();
      ctx.fillStyle = OLED_BG;
    } else {
      ctx.strokeStyle = OLED_FG;
      ctx.lineWidth = 1 * S;
      ctx.stroke();
      ctx.fillStyle = OLED_FG;
    }
    ctx.fillText(btn.text, (btn.x + 5) * S, (16 + LIST_FONT_H / 2) * S, 44 * S);
  }

  // Exact live telemetry coordinates from wououi_component.cpp lines 150-158
  ctx.fillStyle = OLED_FG;
  const row1Y = (31 + LIST_FONT_H / 2) * S;
  const row2Y = (42 + LIST_FONT_H / 2) * S;
  const footY = (54 + LIST_FONT_H / 2) * S;

  ctx.fillText("X", 3 * S, row1Y);
  ctx.fillText(manual.x, 13 * S, row1Y, 50 * S);
  ctx.fillText("Y", 66 * S, row1Y);
  ctx.fillText(manual.y, 76 * S, row1Y, 50 * S);

  ctx.fillText("Z", 3 * S, row2Y);
  ctx.fillText(manual.z, 13 * S, row2Y, 50 * S);
  ctx.fillText("L", 66 * S, row2Y);
  ctx.fillText(manual.lux, 76 * S, row2Y, 50 * S);

  ctx.fillText("OK:Switch Back:Exit", 3 * S, footY, 122 * S);
}

/** Draw WouoUI MsgWin popup (page 0x0d00) at exact 8x HiDPI scale. */
function paintMessagePage(ctx: CanvasRenderingContext2D, lines: string[]) {
  const S = OLED_SCALE;
  const lineH = LIST_FONT_H + 2;
  const boxH = Math.min(52, Math.max(24, lines.length * lineH + MSG_WIN_FONT_MARGIN * 2 + 4));
  const boxX = (OLED_LOGICAL_WIDTH - MSG_WIN_W) / 2;
  const boxY = (OLED_LOGICAL_HEIGHT - boxH) / 2;

  // Dim backdrop matching WouoUI_BuffAllBlur
  ctx.fillStyle = OLED_BG;
  ctx.fillRect(0, 0, OLED_CANVAS_WIDTH, OLED_CANVAS_HEIGHT);

  drawRoundedRect(ctx, boxX * S, boxY * S, MSG_WIN_W * S, boxH * S, MSG_WIN_R * S);
  ctx.fillStyle = OLED_BG;
  ctx.fill();
  ctx.strokeStyle = OLED_FG;
  ctx.lineWidth = 1.25 * S;
  ctx.stroke();

  ctx.font = OLED_MONO_FONT;
  ctx.fillStyle = OLED_FG;
  ctx.textBaseline = "middle";
  ctx.textAlign = "left";
  const textStartY = boxY + MSG_WIN_FONT_MARGIN + LIST_FONT_H / 2 + 1;
  lines.forEach((line, idx) => {
    ctx.fillText(
      line,
      (boxX + MSG_WIN_FONT_MARGIN) * S,
      (textStartY + idx * lineH) * S,
      (MSG_WIN_W - MSG_WIN_FONT_MARGIN * 2) * S,
    );
  });
}

/** Paint the 1:1 original Lumina Box WouoUI firmware OLED screen at crisp 8x HiDPI (1024x512). */
export function renderSimulatedOled(
  canvas: HTMLCanvasElement,
  page: FirmwareRenderedPage,
): void {
  if (canvas.width !== OLED_CANVAS_WIDTH) canvas.width = OLED_CANVAS_WIDTH;
  if (canvas.height !== OLED_CANVAS_HEIGHT) canvas.height = OLED_CANVAS_HEIGHT;

  const ctx = canvas.getContext("2d");
  if (!ctx) return;

  // Pure SSD1306 dark obsidian canvas
  ctx.fillStyle = OLED_BG;
  ctx.fillRect(0, 0, OLED_CANVAS_WIDTH, OLED_CANVAS_HEIGHT);

  if (page.kind === "manual" && page.manual) {
    paintManualPage(ctx, page.manual);
  } else if (page.kind === "message") {
    paintMessagePage(ctx, page.messageLines ?? ["LuminaBox"]);
  } else {
    paintListPage(ctx, page);
  }

}
