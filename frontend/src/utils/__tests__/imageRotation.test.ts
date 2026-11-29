import { describe, expect, it, vi } from "vitest";
import {
  drawRotatedImageToCanvas,
  rotateImageFile,
  resolveRotatedImageSize,
  restoreSvgImageRotation,
} from "../imageRotation";

describe("image rotation helpers", () => {
  it("swaps exported canvas dimensions for 90 and 270 degree rotations", () => {
    expect(resolveRotatedImageSize(120, 80, 90)).toEqual({ width: 80, height: 120 });
    expect(resolveRotatedImageSize(120, 80, 180)).toEqual({ width: 120, height: 80 });
    expect(resolveRotatedImageSize(120, 80, 270)).toEqual({ width: 80, height: 120 });
  });

  it("draws 90 degree rotation around the top-right output corner", () => {
    const context = {
      translate: vi.fn(),
      rotate: vi.fn(),
      drawImage: vi.fn(),
    } as unknown as CanvasRenderingContext2D;
    const image = {} as CanvasImageSource;

    drawRotatedImageToCanvas(context, image, 120, 80, 90);

    expect(context.translate).toHaveBeenCalledWith(80, 0);
    expect(context.rotate).toHaveBeenCalledWith(Math.PI / 2);
    expect(context.drawImage).toHaveBeenCalledWith(image, 0, 0, 120, 80);
  });

  it("draws 180 and 270 degree rotations with expected transforms", () => {
    const image = {} as CanvasImageSource;
    const context180 = {
      translate: vi.fn(),
      rotate: vi.fn(),
      drawImage: vi.fn(),
    } as unknown as CanvasRenderingContext2D;
    const context270 = {
      translate: vi.fn(),
      rotate: vi.fn(),
      drawImage: vi.fn(),
    } as unknown as CanvasRenderingContext2D;

    drawRotatedImageToCanvas(context180, image, 120, 80, 180);
    drawRotatedImageToCanvas(context270, image, 120, 80, 270);

    expect(context180.translate).toHaveBeenCalledWith(120, 80);
    expect(context180.rotate).toHaveBeenCalledWith(Math.PI);
    expect(context270.translate).toHaveBeenCalledWith(0, 120);
    expect(context270.rotate).toHaveBeenCalledWith((3 * Math.PI) / 2);
  });

  it("keeps SVG inputs as SVG files after rotation", async () => {
    const source = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 80"><rect width="120" height="80" /></svg>`;
    const file = new File([source], "vector.svg", { type: "image/svg+xml" });

    const rotated = await rotateImageFile(file, "blob:unused-for-svg", 90);
    const rotatedText = await rotated.text();

    expect(rotated.name).toBe("vector_rotated_90.svg");
    expect(rotated.type).toBe("image/svg+xml");
    expect(rotatedText).toContain('viewBox="0 0 80 120"');
    expect(rotatedText).toContain('matrix(0 1 -1 0 80 0)');
    expect(rotatedText).toContain('width="80" height="120"');
    expect(rotatedText).toContain("<rect");
    expect(rotatedText.match(/viewBox=/g)).toHaveLength(2);
    expect(rotatedText.match(/preserveAspectRatio=/g)).toHaveLength(1);
    expect(rotatedText).not.toContain("data:image/svg+xml");
  });

  it("uses SVG width and height when viewBox is absent", async () => {
    const source = `<svg xmlns="http://www.w3.org/2000/svg" width="120" height="80"><rect width="120" height="80" /></svg>`;
    const file = new File([source], "no-viewbox.svg", { type: "image/svg+xml" });

    const rotated = await rotateImageFile(file, "blob:unused-for-svg", 90);
    const rotatedText = await rotated.text();

    expect(rotatedText).toContain('viewBox="0 0 80 120"');
    expect(rotatedText).toContain('viewBox="0 0 120 80"');
  });

  it.each([90, 180, 270] as const)("keeps non-centered viewport clipping inside the rotated %i degree viewport", async (angle) => {
    const file = new File(['<svg xmlns="http://www.w3.org/2000/svg" width="192" height="128" viewBox="-8 -4 48 16" preserveAspectRatio="xMinYMax slice"><path d="M0 0H20V12Z"/></svg>'], "slice.svg", { type: "image/svg+xml" });
    const result = new DOMParser().parseFromString(await (await rotateImageFile(file, "", angle)).text(), "image/svg+xml");
    expect(result.documentElement.getAttribute("viewBox")).toBe(angle === 180 ? "0 0 192 128" : "0 0 128 192");
    const inner = result.querySelector("g > svg")!;
    expect(inner.getAttribute("width")).toBe("192");
    expect(inner.getAttribute("height")).toBe("128");
    expect(inner.getAttribute("preserveAspectRatio")).toBe("xMinYMax slice");
  });

  it("restores a saved rotation across equivalent XML serializer formats", async () => {
    const source = new File(['<svg xmlns="http://www.w3.org/2000/svg" width="120" height="80"><path d="M0 0H20V20Z" fill="red"/></svg>'], "original.svg", { type: "image/svg+xml" });
    const rotated = await rotateImageFile(source, "", 90);
    const serialized = (await rotated.text()).replace('d="M0 0H20V20Z" fill="red"/>', 'fill="red" d="M0 0H20V20Z"></path>');
    expect(serialized).not.toBe(await rotated.text());
    const restored = new File([serialized], rotated.name, { type: rotated.type });
    await restoreSvgImageRotation(restored, source, 90);
    expect(await rotateImageFile(restored, "", 270)).toBe(source);
  });

  it("keeps supporting unnamespaced SVG uploads", async () => {
    const source = new File(['<svg width="120" height="80"><path d="M0 0H120V80Z"/></svg>'], "plain.svg", { type: "image/svg+xml" });
    const rotated = await rotateImageFile(source, "", 90);
    const output = new DOMParser().parseFromString(await rotated.text(), "image/svg+xml");
    expect(output.querySelector("path")?.namespaceURI).toBe("http://www.w3.org/2000/svg");
    expect(output.documentElement.getAttribute("viewBox")).toBe("0 0 80 120");
  });

  it("converts absolute SVG lengths to pixels only when no viewBox supplies the viewport", async () => {
    const source = new File(['<svg xmlns="http://www.w3.org/2000/svg" width="2in" height="72pt"><path d="M0 0H192V96Z"/></svg>'], "units.svg", { type: "image/svg+xml" });
    const output = new DOMParser().parseFromString(await (await rotateImageFile(source, "", 90)).text(), "image/svg+xml").documentElement;
    expect(output.getAttribute("viewBox")).toBe("0 0 96 192");
    expect(output.getAttribute("width")).toBe("96");
    expect(output.getAttribute("height")).toBe("192");
  });

  it.each([
    [90, "matrix(0 1 -1 0 3840 0)", "3840", "2142"],
    [180, "matrix(-1 0 0 -1 2142 3840)", "2142", "3840"],
    [270, "matrix(0 -1 1 0 0 2142)", "3840", "2142"],
  ] as const)("preserves pixel dimensions and uses an exact %i degree matrix", async (angle, matrix, width, height) => {
    const file = new File(['<svg xmlns="http://www.w3.org/2000/svg" width="2142" height="3840" viewBox="0 0 1600 2868"><path d="M0 0H1600V2868Z"/></svg>'], "art.svg", { type: "image/svg+xml" });
    const output = new DOMParser().parseFromString(await (await rotateImageFile(file, "", angle)).text(), "image/svg+xml").documentElement;
    expect(output.getAttribute("width")).toBe(width);
    expect(output.getAttribute("height")).toBe(height);
    expect(output.firstElementChild?.getAttribute("transform")).toBe(matrix);
  });

  it("composes turns from the immutable source and restores its original bytes and identity at zero", async () => {
    const source = '\uFEFF<?xml version="1.0"?>\n<!-- untouched -->\n<svg xmlns="http://www.w3.org/2000/svg" width="120" height="80" viewBox="-10 20 120 80"><metadata>description</metadata><path fill-rule="evenodd" d="M0 0H30V30H0Z M10 10V20H20V10Z"/></svg>';
    const file = new File([source], "source.svg", { type: "image/svg+xml" });
    let result = file;
    for (let turn = 1; turn <= 4; turn += 1) {
      result = await rotateImageFile(result, "", 90);
      if (turn < 4) {
        const doc = new DOMParser().parseFromString(await result.text(), "image/svg+xml");
        expect(doc.querySelectorAll("svg")).toHaveLength(2);
        expect(doc.querySelectorAll("path")).toHaveLength(1);
        expect(result.name).toBe(`source_rotated_${turn * 90}.svg`);
      }
    }
    expect(result).toBe(file);
    expect(new Uint8Array(await result.arrayBuffer())).toEqual(new Uint8Array(await file.arrayBuffer()));
  });

  it("cancels opposite rotations without interpreting external nested SVGs as our source model", async () => {
    const source = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 80 120"><g transform="matrix(0 1 -1 0 80 0)"><svg width="120" height="80" viewBox="0 0 120 80"><path d="M0 0H20V20Z"/></svg></g></svg>';
    const file = new File([source], "external.svg", { type: "image/svg+xml" });
    const left = await rotateImageFile(file, "", 270);
    expect(new DOMParser().parseFromString(await left.text(), "image/svg+xml").querySelectorAll("svg")).toHaveLength(3);
    expect(await rotateImageFile(left, "", 90)).toBe(file);
  });

  it("uses the logical viewport when pixel dimensions are absent or invalid", async () => {
    const file = new File(['<svg xmlns="http://www.w3.org/2000/svg" width="100%" height="Infinity" viewBox="-1 -2 1024 512"><rect width="10" height="10"/></svg>'], "viewport.svg", { type: "image/svg+xml" });
    const output = new DOMParser().parseFromString(await (await rotateImageFile(file, "", 90)).text(), "image/svg+xml").documentElement;
    expect(output.getAttribute("width")).toBe("512");
    expect(output.getAttribute("height")).toBe("1024");
    expect(output.querySelector("svg")?.getAttribute("viewBox")).toBe("-1 -2 1024 512");
  });
});
