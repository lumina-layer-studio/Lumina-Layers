import { Matrix3, Vector2 } from "three";
import { afterEach, describe, expect, it, vi } from "vitest";
import { renderRasterPng } from "../imageRotation";

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

// jsdom has no rasterizer. Project each source pixel center through the
// Canvas calls and use its row-major index as its color.
function rasterFixture() {
  vi.stubGlobal("Image", class {
    naturalWidth = 6;
    naturalHeight = 5;
    onload?: () => void;
    set src(_value: string) { this.onload?.(); }
  });
  const matrix = new Matrix3();
  const pixels = new Uint8Array(6);
  const context = {
    fillRect: vi.fn(),
    translate: (x: number, y: number) => matrix.multiply(new Matrix3().makeTranslation(x, y)),
    rotate: (angle: number) => matrix.multiply(new Matrix3().makeRotation(angle)),
    drawImage: vi.fn(() => {
      for (let i = 0; i < 30; i++) {
        const point = new Vector2(i % 6 + 0.5, Math.floor(i / 6) + 0.5).applyMatrix3(matrix).floor();
        if (point.x >= 0 && point.x < 3 && point.y >= 0 && point.y < 2) {
          pixels[point.y * 3 + point.x] = i;
        }
      }
    }),
  };
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation((() => context) as unknown as HTMLCanvasElement["getContext"]);
  const encode = vi.spyOn(HTMLCanvasElement.prototype, "toBlob").mockImplementation(function (
    this: HTMLCanvasElement, callback, type,
  ) {
    expect([this.width, this.height, type]).toEqual([3, 2, "image/png"]);
    callback(new Blob([pixels], { type }));
  });
  return { context, encode };
}

describe("rotated raster crops", () => {
  const crop = { x: 1, y: 2, width: 3, height: 2 };
  it.each([
    [0, [13, 14, 15, 19, 20, 21]],
    [90, [20, 14, 8, 21, 15, 9]],
    [180, [16, 15, 14, 10, 9, 8]],
    [270, [9, 15, 21, 8, 14, 20]],
  ] as const)("clips a 6×5 image after a %i° turn in one draw", async (angle, expected) => {
    const { context, encode } = rasterFixture();
    const png = await renderRasterPng("blob:photo", angle, crop);
    expect([...new Uint8Array(await png.arrayBuffer())]).toEqual(expected);
    expect(context.drawImage).toHaveBeenCalledOnce();
    expect(encode).toHaveBeenCalledOnce();
  });

  it("keeps the default transparent canvas and exports PNG without an opaque fill", async () => {
    const { context } = rasterFixture();
    const png = await renderRasterPng("blob:transparent", 90, crop);
    expect(HTMLCanvasElement.prototype.getContext).toHaveBeenCalledWith("2d");
    expect(context.fillRect).not.toHaveBeenCalled();
    expect(png.type).toBe("image/png");
  });

  it("rejects empty PNG output so the server can retry", async () => {
    const { encode } = rasterFixture();
    encode.mockImplementationOnce(callback => callback(new Blob()));
    await expect(renderRasterPng("blob:photo", 0, crop)).rejects.toThrow();
  });
});
