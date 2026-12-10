import { render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  colorcheckerListReferences,
  colorcheckerPrepareSource,
  extractColors,
  extractGradientCardStageA,
  previewAutoWb,
  rotateExtractorImage,
} from "../api/extractor";
import { uploadImagePreview } from "../api/system";
import { ColorcheckerConfirmDialogInner } from "../components/ColorcheckerConfirmDialog";
import { I18nProvider } from "../i18n/context";
import { tRuntime } from "../i18n/runtime";
import { useExtractorStore } from "../stores/extractorStore";
import { DEFAULT_SETTINGS, useSettingsStore } from "../stores/settingsStore";
import { useSingleStageStore } from "../stores/singleStageStore";
import {
  CARD_IMAGE_JPEG_QUALITY,
  CARD_IMAGE_MAX_EDGE,
  buildNormalizedJpegFilename,
  computeCardImageTargetSize,
  isPassthroughCardImage,
  normalizeCardImageFile,
} from "../utils/cardImageNormalize";
import { resolveSourceFile } from "../utils/sourceFileOrigins";

vi.mock("../api/extractor", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/extractor")>();
  return {
    ...actual,
    colorcheckerListReferences: vi.fn(),
    colorcheckerPrepareSource: vi.fn(),
    colorcheckerRelease: vi.fn(() => Promise.resolve()),
    colorcheckerTouch: vi.fn(() => Promise.resolve()),
    extractColors: vi.fn(),
    extractGradientCardStageA: vi.fn(),
    previewAutoWb: vi.fn(),
    rotateExtractorImage: vi.fn(),
  };
});

vi.mock("../api/system", () => ({
  uploadImagePreview: vi.fn(),
}));

const PLURAL_PRONOUN_PATTERN = /我们|\bwe\b|\bour\b|\bours\b|\bus\b/i;

function make413Error(code = "source_image_too_large"): Error {
  return Object.assign(new Error("Request failed with status code 413"), {
    isAxiosError: true,
    response: {
      status: 413,
      data: {
        detail: {
          error: code,
          code,
          message:
            "The image dimensions are too large to process safely. Reduce the image resolution and upload it again.",
        },
      },
    },
  });
}

function setupMockCanvasAndBitmap(params: {
  width: number;
  height: number;
  blobResult?: Blob | null;
}) {
  const close = vi.fn();
  const bitmap = {
    width: params.width,
    height: params.height,
    close,
  } as unknown as ImageBitmap;

  const createImageBitmapMock = vi.fn().mockResolvedValue(bitmap);
  vi.stubGlobal("createImageBitmap", createImageBitmapMock);

  const fillRect = vi.fn();
  const drawImage = vi.fn();
  const ctx = {
    imageSmoothingEnabled: false,
    imageSmoothingQuality: "low",
    fillStyle: "",
    fillRect,
    drawImage,
  } as unknown as CanvasRenderingContext2D;

  const getContext = vi.fn(() => ctx);
  const toBlob = vi.fn(
    (
      callback: (blob: Blob | null) => void,
      _type?: string,
      _quality?: number,
    ) => {
      callback(
        params.blobResult === undefined
          ? new Blob(["resized-jpeg"], { type: "image/jpeg" })
          : params.blobResult,
      );
    },
  );

  const originalCreateElement = document.createElement.bind(document);
  const canvasEl = {
    width: 0,
    height: 0,
    getContext,
    toBlob,
  } as unknown as HTMLCanvasElement;

  const createElementSpy = vi
    .spyOn(document, "createElement")
    .mockImplementation((tagName: string, options?: ElementCreationOptions) => {
      if (tagName.toLowerCase() === "canvas") {
        return canvasEl;
      }
      return originalCreateElement(tagName, options);
    });

  return {
    bitmap,
    close,
    createImageBitmapMock,
    ctx,
    getContext,
    toBlob,
    fillRect,
    drawImage,
    canvasEl,
    createElementSpy,
  };
}

describe("cardImageNormalize", () => {
  const originalCreateImageBitmap = globalThis.createImageBitmap;
  const originalImage = globalThis.Image;

  beforeEach(() => {
    vi.clearAllMocks();
    vi.stubGlobal(
      "URL",
      Object.assign(globalThis.URL ?? {}, {
        createObjectURL: vi.fn(() => "blob:normalized-preview"),
        revokeObjectURL: vi.fn(),
      }),
    );
  });

  afterEach(() => {
    vi.restoreAllMocks();
    if (originalCreateImageBitmap === undefined) {
      delete (globalThis as Record<string, unknown>).createImageBitmap;
    } else {
      vi.stubGlobal("createImageBitmap", originalCreateImageBitmap);
    }
    vi.stubGlobal("Image", originalImage);
  });

  it("computes proportional target dimensions only above edge or pixel limits", () => {
    expect(computeCardImageTargetSize(4000, 3000)).toBeNull();
    expect(computeCardImageTargetSize(4096, 4096)).toBeNull();
    expect(computeCardImageTargetSize(16320, 12240)).toEqual({
      width: 4096,
      height: 3072,
    });
    expect(computeCardImageTargetSize(12240, 16320)).toEqual({
      width: 3072,
      height: 4096,
    });
    expect(computeCardImageTargetSize(5000, 4500)).toEqual({
      width: 4096,
      height: 3686,
    });
  });

  it("builds normalized JPEG filenames while preserving the original stem", () => {
    expect(buildNormalizedJpegFilename("IMG_20261210.PNG")).toBe("IMG_20261210.jpg");
    expect(buildNormalizedJpegFilename("card.photo.webp")).toBe("card.photo.jpg");
    expect(buildNormalizedJpegFilename("noext")).toBe("noext.jpg");
  });

  it("passes through normal-resolution images with zero re-encoding", async () => {
    const file = new File(["small-png"], "normal_card.png", { type: "image/png" });
    const env = setupMockCanvasAndBitmap({ width: 4000, height: 3000 });

    const result = await normalizeCardImageFile(file);

    expect(result).toBe(file);
    expect(env.createImageBitmapMock).toHaveBeenCalledWith(file, {
      imageOrientation: "from-image",
    });
    expect(env.close).toHaveBeenCalledTimes(1);
    expect(env.toBlob).not.toHaveBeenCalled();
  });

  it.each([
    ["photo.dng", "image/x-adobe-dng"],
    ["photo.CR2", "application/octet-stream"],
    ["photo.nef", "application/octet-stream"],
    ["photo.arw", "application/octet-stream"],
    ["photo.HEIC", "image/heic"],
    ["photo.heif", "image/heif"],
    ["photo.tiff", "image/tiff"],
    ["vector.svg", "image/svg+xml"],
  ])(
    "passes through non-browser-decodable format %s without decoding",
    async (filename, type) => {
      const file = new File(["raw-bytes"], filename, { type });
      const env = setupMockCanvasAndBitmap({ width: 16320, height: 12240 });

      expect(isPassthroughCardImage(file)).toBe(true);
      const result = await normalizeCardImageFile(file);

      expect(result).toBe(file);
      expect(env.createImageBitmapMock).not.toHaveBeenCalled();
      expect(env.toBlob).not.toHaveBeenCalled();
    },
  );

  it("proportionally scales oversized 200MP photos to 4096px sRGB JPEG at 0.95 quality", async () => {
    const file = new File(["200mp-bytes"], "S24_200MP_Card.PNG", {
      type: "image/png",
      lastModified: 1700000000000,
    });
    const env = setupMockCanvasAndBitmap({ width: 16320, height: 12240 });

    const result = await normalizeCardImageFile(file);

    expect(result).not.toBe(file);
    expect(result.name).toBe("S24_200MP_Card.jpg");
    expect(result.type).toBe("image/jpeg");
    expect(result.lastModified).toBe(1700000000000);
    expect(env.createImageBitmapMock).toHaveBeenCalledWith(file, {
      imageOrientation: "from-image",
    });
    expect(env.getContext).toHaveBeenCalledWith("2d", { colorSpace: "srgb" });
    expect(env.drawImage).toHaveBeenCalledWith(
      env.bitmap,
      0,
      0,
      CARD_IMAGE_MAX_EDGE,
      3072,
    );
    expect(env.toBlob).toHaveBeenCalledWith(
      expect.any(Function),
      "image/jpeg",
      CARD_IMAGE_JPEG_QUALITY,
    );
    expect(env.close).toHaveBeenCalledTimes(1);
    expect(resolveSourceFile(result)).toBe(file);
  });

  it("falls back to 1-arg createImageBitmap when options dict throws TypeError", async () => {
    const file = new File(["48mp-bytes"], "phone_48mp.jpg", { type: "image/jpeg" });
    const env = setupMockCanvasAndBitmap({ width: 8064, height: 6048 });
    env.createImageBitmapMock
      .mockRejectedValueOnce(new TypeError("Unsupported options"))
      .mockResolvedValueOnce(env.bitmap);

    const result = await normalizeCardImageFile(file);

    expect(result.name).toBe("phone_48mp.jpg");
    expect(env.createImageBitmapMock).toHaveBeenNthCalledWith(1, file, {
      imageOrientation: "from-image",
    });
    expect(env.createImageBitmapMock).toHaveBeenNthCalledWith(2, file);
    expect(env.drawImage).toHaveBeenCalledWith(env.bitmap, 0, 0, 4096, 3072);
  });

  it("silently falls back to the original file when browser decode fails (OOM)", async () => {
    const file = new File(["oom-bytes"], "huge_photo.jpg", { type: "image/jpeg" });
    const env = setupMockCanvasAndBitmap({ width: 16320, height: 12240 });
    env.createImageBitmapMock.mockRejectedValueOnce(new Error("Out of memory"));

    const result = await normalizeCardImageFile(file);

    expect(result).toBe(file);
    expect(env.toBlob).not.toHaveBeenCalled();
  });

  it("silently falls back to the original file when canvas.toBlob returns null", async () => {
    const file = new File(["oom-blob"], "huge_photo.jpg", { type: "image/jpeg" });
    setupMockCanvasAndBitmap({
      width: 16320,
      height: 12240,
      blobResult: null,
    });

    const result = await normalizeCardImageFile(file);

    expect(result).toBe(file);
  });

  it("normalizes oversized images at selection time in extractorStore and singleStageStore", async () => {
    const oversizedLut = new File(["lut-200mp"], "lut_200mp.png", { type: "image/png" });
    const oversizedWhite = new File(["white-200mp"], "white_200mp.png", {
      type: "image/png",
    });
    const oversizedBlack = new File(["black-200mp"], "black_200mp.png", {
      type: "image/png",
    });
    setupMockCanvasAndBitmap({ width: 16320, height: 12240 });

    class MockImage {
      onload: (() => void) | null = null;
      naturalWidth = 4096;
      naturalHeight = 3072;
      set src(_value: string) {
        this.onload?.();
      }
    }
    vi.stubGlobal("Image", MockImage);

    useExtractorStore.setState({ isLoading: false, colorchecker_enabled: false });
    await useExtractorStore.getState().setImageFile(oversizedLut);

    const extState = useExtractorStore.getState();
    expect(extState.imageFile).not.toBe(oversizedLut);
    expect(extState.imageFile?.name).toBe("lut_200mp.jpg");
    expect(extState.imageNaturalWidth).toBe(4096);
    expect(extState.imageNaturalHeight).toBe(3072);

    useSingleStageStore.setState({ isExtracting: false, colorchecker_enabled: false });
    await useSingleStageStore.getState().setWhiteImageFile(oversizedWhite);
    await useSingleStageStore.getState().setBlackImageFile(oversizedBlack);

    const ssState = useSingleStageStore.getState();
    expect(ssState.whiteImageFile?.name).toBe("white_200mp.jpg");
    expect(ssState.blackImageFile?.name).toBe("black_200mp.jpg");
  });
});

describe("413 oversized image error messages (zh / en)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useSettingsStore.setState({ ...DEFAULT_SETTINGS, language: "zh" });
  });

  it.each(["zh", "en"] as const)(
    "displays clear 413 guidance without plural pronouns across extractor, gradient card, and ColorChecker (%s)",
    async (language) => {
      useSettingsStore.setState({ ...DEFAULT_SETTINGS, language });
      const expectedMessage = tRuntime("api_error_source_image_too_large");
      expect(expectedMessage).not.toMatch(PLURAL_PRONOUN_PATTERN);

      const file = new File(["img"], "huge.jpg", { type: "image/jpeg" });

      // 1. LUT extractor extract/rotate/auto-wb
      useExtractorStore.setState({
        imageFile: file,
        corner_points: [
          [0, 0],
          [100, 0],
          [100, 100],
          [0, 100],
        ],
        isLoading: false,
        error: null,
      });
      vi.mocked(extractColors).mockRejectedValueOnce(make413Error());
      await useExtractorStore.getState().submitExtract();
      expect(useExtractorStore.getState().error).toBe(expectedMessage);

      vi.mocked(rotateExtractorImage).mockRejectedValueOnce(make413Error());
      await useExtractorStore.getState().rotateImage();
      expect(useExtractorStore.getState().error).toBe(expectedMessage);

      vi.mocked(previewAutoWb).mockRejectedValueOnce(make413Error());
      await useExtractorStore.getState().setAutoWb(true);
      expect(useExtractorStore.getState().error).toBe(expectedMessage);

      // 2. Gradient card extract & rotate
      useSingleStageStore.setState({
        datasetFile: new File(["zip"], "kit.zip", { type: "application/zip" }),
        whiteImageFile: file,
        blackImageFile: file,
        whiteCornerPoints: [
          [0, 0],
          [100, 0],
          [100, 100],
          [0, 100],
        ],
        blackCornerPoints: [
          [0, 0],
          [100, 0],
          [100, 100],
          [0, 100],
        ],
        extractError: null,
        isExtracting: false,
      });
      vi.mocked(extractGradientCardStageA).mockRejectedValueOnce(make413Error());
      await useSingleStageStore.getState().submitExtract();
      expect(useSingleStageStore.getState().extractError).toBe(expectedMessage);

      vi.mocked(rotateExtractorImage).mockRejectedValueOnce(make413Error());
      await useSingleStageStore.getState().rotateWhiteImage("cw");
      expect(useSingleStageStore.getState().extractError).toBe(expectedMessage);

      // 4. Backend /system/image-preview (uploadImagePreview) 413 in both stores
      const rawFile = new File(["raw"], "huge.dng", { type: "image/x-adobe-dng" });
      vi.mocked(uploadImagePreview).mockRejectedValueOnce(make413Error());
      useExtractorStore.setState({
        imageFile: null,
        imagePreviewUrl: null,
        colorchecker_enabled: false,
        isLoading: false,
        error: null,
      });
      await useExtractorStore.getState().setImageFile(rawFile);
      await vi.waitFor(() => {
        expect(useExtractorStore.getState().error).toBe(expectedMessage);
      });

      const heicFile = new File(["heic"], "huge.heic", { type: "image/heic" });
      vi.mocked(uploadImagePreview).mockRejectedValueOnce(make413Error());
      await useSingleStageStore.getState().setWhiteImageFile(heicFile);
      expect(useSingleStageStore.getState().extractError).toBe(expectedMessage);

      const dngFile = new File(["dng"], "huge.dng", { type: "image/x-adobe-dng" });
      vi.mocked(uploadImagePreview).mockRejectedValueOnce(make413Error());
      await useSingleStageStore.getState().setBlackImageFile(dngFile);
      expect(useSingleStageStore.getState().extractError).toBe(expectedMessage);

      // 3. ColorChecker source prepare
      vi.mocked(colorcheckerListReferences).mockResolvedValueOnce({
        defaultReferenceId: "dafan",
        references: [],
      });
      vi.mocked(colorcheckerPrepareSource).mockRejectedValueOnce(make413Error());
      const { unmount } = render(
        <I18nProvider>
          <ColorcheckerConfirmDialogInner
            phase="calibrating"
            imageFile={file}
            originalPreviewUrl={null}
            calibratedPreviewUrl={null}
            receiveCalibrated={vi.fn()}
            confirmCalibrated={vi.fn()}
            rejectCalibrated={vi.fn()}
            closeDialog={vi.fn()}
          />
        </I18nProvider>,
      );
      expect(await screen.findByText(expectedMessage)).toBeInTheDocument();
      unmount();
    },
  );
});
