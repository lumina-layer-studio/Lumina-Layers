import { describe, expect, it, vi } from "vitest";
import {
  drawRotatedImageToCanvas,
  getSvgImageRotation,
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

  it("converts absolute SVG lengths to pixels when viewBox is absent", async () => {
    const source = new File(['<svg xmlns="http://www.w3.org/2000/svg" width="2in" height="72pt"><path d="M0 0H192V96Z"/></svg>'], "units.svg", { type: "image/svg+xml" });
    const output = new DOMParser().parseFromString(await (await rotateImageFile(source, "", 90)).text(), "image/svg+xml").documentElement;
    expect(output.getAttribute("viewBox")).toBe("0 0 96 192");
    expect(output.getAttribute("width")).toBe("96");
    expect(output.getAttribute("height")).toBe("192");
  });

  describe.each(["xMidYMid meet", "none", "xMinYMax slice"])("physical viewport with %s", (aspect) => {
    it.each([90, 180, 270] as const)("preserves the declared viewport and inner mapping at %i degrees", async (angle) => {
      const source = new File([`<svg xmlns="http://www.w3.org/2000/svg" width="20mm" height="10mm" viewBox="0 0 100 100" preserveAspectRatio="${aspect}"><rect width="100" height="100"/></svg>`], "physical.svg", { type: "image/svg+xml" });
      const rotated = await rotateImageFile(source, "", angle);
      const root = new DOMParser().parseFromString(await rotated.text(), "image/svg+xml").documentElement;
      const width = (angle === 180 ? 20 : 10) * 96 / 25.4;
      const height = (angle === 180 ? 10 : 20) * 96 / 25.4;
      expect(Number(root.getAttribute("width"))).toBeCloseTo(width, 12);
      expect(Number(root.getAttribute("height"))).toBeCloseTo(height, 12);
      expect(getSvgImageRotation(rotated)!.width / getSvgImageRotation(rotated)!.height).toBeCloseTo(angle === 180 ? 2 : 0.5, 12);
      const inner = root.querySelector("svg")!;
      expect(Number(inner.getAttribute("width"))).toBeCloseTo(20 * 96 / 25.4, 12);
      expect(Number(inner.getAttribute("height"))).toBeCloseTo(10 * 96 / 25.4, 12);
      expect(inner.getAttribute("viewBox")).toBe("0 0 100 100");
      expect(inner.getAttribute("preserveAspectRatio")).toBe(aspect);
      let fullTurn = rotated;
      for (let remaining = angle; remaining < 360; remaining += 90) fullTurn = await rotateImageFile(fullTurn, "", 90);
      expect(fullTurn).toBe(source);
      expect(new Uint8Array(await fullTurn.arrayBuffer())).toEqual(new Uint8Array(await source.arrayBuffer()));
    });
  });

  it.each([
    ["96", "48", 96, 48], ["96px", "48px", 96, 48],
    ["1in", "0.5in", 96, 48], ["2.54cm", "1.27cm", 96, 48],
    ["25.4mm", "12.7mm", 96, 48], ["72pt", "36pt", 96, 48],
    ["6pc", "3pc", 96, 48], ["101.6q", "50.8q", 96, 48],
    [" 2.0e1MM ", "1cm", 20 * 96 / 25.4, 96 / 2.54],
  ])("resolves absolute viewport %s × %s without substituting viewBox", async (width, height, expectedWidth, expectedHeight) => {
    const source = new File([`<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 100 100"><rect width="100" height="100"/></svg>`], "units.svg", { type: "image/svg+xml" });
    const rotated = getSvgImageRotation(await rotateImageFile(source, "", 90))!;
    expect(rotated.width).toBeCloseTo(expectedHeight, 12);
    expect(rotated.height).toBeCloseTo(expectedWidth, 12);
  });

  it.each([
    ['width="20mm"', 20 * 96 / 25.4, 10 * 96 / 25.4],
    ['width="20mm" height="100%"', 20 * 96 / 25.4, 10 * 96 / 25.4],
    ['width="20mm" height="50%"', 20 * 96 / 25.4, 10 * 96 / 25.4],
    ['height="10mm"', 20 * 96 / 25.4, 10 * 96 / 25.4],
    ['width="100%" height="10mm"', 20 * 96 / 25.4, 10 * 96 / 25.4],
    ['width="auto" height="10mm"', 20 * 96 / 25.4, 10 * 96 / 25.4],
  ])("keeps the absolute side and infers the other from viewBox: %s", async (attrs, width, height) => {
    const source = new File([`<svg xmlns="http://www.w3.org/2000/svg" ${attrs} viewBox="0 0 100 50"><rect width="100" height="50"/></svg>`], "partial.svg", { type: "image/svg+xml" });
    const size = getSvgImageRotation(await rotateImageFile(source, "", 90))!;
    expect(size.width).toBeCloseTo(height, 12);
    expect(size.height).toBeCloseTo(width, 12);
  });

  it.each([
    ['width="20mm"', 150, 20 * 96 / 25.4],
    ['height="10mm"', 10 * 96 / 25.4, 300],
  ])("uses the standalone image default for an unspecified side without viewBox: %s", async (attrs, width, height) => {
    const source = new File([`<svg xmlns="http://www.w3.org/2000/svg" ${attrs}><rect width="20" height="10"/></svg>`], "partial.svg", { type: "image/svg+xml" });
    const size = getSvgImageRotation(await rotateImageFile(source, "", 90))!;
    expect(size.width).toBeCloseTo(width, 12);
    expect(size.height).toBeCloseTo(height, 12);
  });

  it("rejects a non-finite inferred viewport instead of serializing an invalid rotation", async () => {
    const source = new File(['<svg xmlns="http://www.w3.org/2000/svg" width="1e308" viewBox="0 0 1 1e308"><rect width="1" height="1"/></svg>'], "overflow.svg", { type: "image/svg+xml" });
    await expect(rotateImageFile(source, "", 90)).rejects.toThrow(/viewport/i);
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

  it("rotates >8 KiB multi-thousand-path SVGs via zero-DOM slicing and falls back cleanly on nested SVGs", async () => {
    const body = Array.from(
      { length: 400 },
      (_, idx) => `<path d="M${idx} 0h10v10h-10z" fill="#123456"/>`,
    ).join("");
    const largeSource = `\uFEFF<?xml version="1.0" encoding="UTF-8"?>\n<!-- header comment -->\n<svg xmlns="http://www.w3.org/2000/svg" data-note="a > b" width="600" height="400" viewBox="0 0 600 400">${body}</svg>\n`;
    expect(largeSource.length).toBeGreaterThan(16_000);
    const largeFile = new File([largeSource], "large.svg", { type: "image/svg+xml" });

    const rotated = await rotateImageFile(largeFile, "", 90);
    const rotatedText = await rotated.text();
    const doc = new DOMParser().parseFromString(rotatedText, "image/svg+xml");
    expect(doc.querySelector("parsererror")).toBeNull();
    expect(doc.documentElement.getAttribute("width")).toBe("400");
    expect(doc.documentElement.getAttribute("height")).toBe("600");
    expect(doc.querySelectorAll("path")).toHaveLength(400);
    expect(doc.querySelector("g > svg")?.getAttribute("data-note")).toBe("a > b");

    const restored = new File([rotatedText], rotated.name, { type: rotated.type });
    await restoreSvgImageRotation(restored, largeFile, 90);
    expect(await rotateImageFile(restored, "", 270)).toBe(largeFile);

    const nestedLarge = `<svg xmlns="http://www.w3.org/2000/svg" width="600" height="400"><svg width="10" height="10"><rect width="10" height="10"/></svg>${body}</svg>`;
    const nestedRotated = await rotateImageFile(
      new File([nestedLarge], "nested.svg", { type: "image/svg+xml" }),
      "",
      180,
    );
    const nestedDoc = new DOMParser().parseFromString(await nestedRotated.text(), "image/svg+xml");
    expect(nestedDoc.querySelector("parsererror")).toBeNull();
    expect(nestedDoc.querySelectorAll("svg")).toHaveLength(3);
  });
});
