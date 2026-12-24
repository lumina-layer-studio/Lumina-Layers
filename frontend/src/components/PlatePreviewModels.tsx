import { PLATE_PREVIEW_TOKENS } from "../theme/uiTokens";
import {
  memo,
  Suspense,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useThree, type ThreeEvent } from "@react-three/fiber";
import { useGLTF } from "@react-three/drei";
import * as THREE from "three";
import { useStore } from "zustand";
import type { FridgeMagnetItem } from "../api/types";
import {
  computeObjectPreviewSignature,
  computePlateObjectWorldPose,
  usePlatePreviewStore,
  type PlateObjectPreviewEntry,
} from "../plate/platePreview";
import type { ObjectDocument, PlatePlan } from "../plate/types";
import { getProjectWorkspace } from "../plate/workspace";
import { useConverterStore } from "../stores/converter";
import { extendOutlineThroughBacking } from "../stores/converter/sources";
import { computeScaleFactor } from "../utils/scaleUtils";
import { createPreviewSpace } from "../utils/previewSpace";
import { resolveLargeFormatTotalHeightMm } from "../utils/largeFormatTileLayout";
import { computeBedPreviewCameraPose } from "./bedPlatformGeometry";
import InteractiveModelViewer, {
  resolvePreviewColorLayerHeightMm,
} from "./InteractiveModelViewer";
import SceneErrorBoundary from "./SceneErrorBoundary";
import KeychainRing3D from "./KeychainRing3D";
import FridgeMagnet3D from "./FridgeMagnet3D";
import LargeFormatTileOverlay3D from "./LargeFormatTileOverlay3D";
import { computePuzzleOverlayPlacement } from "./puzzleOverlay3DUtils";
import type { PreviewSpaceBounds } from "../utils/previewSpace";

const MAX_BACKING_MASK_DIM = 512;
const EMPTY_STRING_RECORD: Record<string, string> = Object.freeze({});
const EMPTY_NUMBER_RECORD: Record<string, number> = Object.freeze({});
const EMPTY_MAGNETS: FridgeMagnetItem[] = [];
const NOOP_SELECT_MAGNET = () => {};
const NOOP_UPDATE_MAGNET = () => {};

interface LoadedSlabTextures {
  colorTexture: THREE.Texture;
  backingTexture: THREE.CanvasTexture | null;
}

function buildWhiteSilhouetteTexture(image: HTMLImageElement): THREE.CanvasTexture | null {
  const srcW = image.naturalWidth || image.width;
  const srcH = image.naturalHeight || image.height;
  if (srcW <= 0 || srcH <= 0) return null;
  const scale = Math.min(1, MAX_BACKING_MASK_DIM / Math.max(srcW, srcH));
  const w = Math.max(1, Math.round(srcW * scale));
  const h = Math.max(1, Math.round(srcH * scale));
  const canvas = document.createElement("canvas");
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;
  ctx.clearRect(0, 0, w, h);
  ctx.drawImage(image, 0, 0, w, h);
  ctx.globalCompositeOperation = "source-in";
  ctx.fillStyle = PLATE_PREVIEW_TOKENS.mask;
  ctx.fillRect(0, 0, w, h);
  ctx.globalCompositeOperation = "source-over";
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.generateMipmaps = false;
  texture.minFilter = THREE.LinearFilter;
  texture.magFilter = THREE.LinearFilter;
  texture.needsUpdate = true;
  return texture;
}

function useSlabTextures(sourceUrl: string | null): LoadedSlabTextures | null {
  const invalidate = useThree((state) => state.invalidate);
  const [loaded, setLoaded] = useState<{
    url: string;
    textures: LoadedSlabTextures;
  } | null>(null);

  useEffect(() => {
    if (!sourceUrl) {
      setLoaded(null);
      return;
    }
    let active = true;
    let owned: LoadedSlabTextures | null = null;
    const img = new Image();
    img.crossOrigin = "anonymous";
    const handleLoad = () => {
      if (!active) return;
      const colorTexture = new THREE.Texture(img);
      colorTexture.colorSpace = THREE.SRGBColorSpace;
      colorTexture.generateMipmaps = false;
      colorTexture.minFilter = THREE.LinearFilter;
      colorTexture.magFilter = THREE.LinearFilter;
      colorTexture.needsUpdate = true;
      const backingTexture = buildWhiteSilhouetteTexture(img);
      owned = { colorTexture, backingTexture };
      setLoaded({ url: sourceUrl, textures: owned });
      invalidate();
    };
    const handleError = () => {
      if (active) {
        setLoaded(null);
      }
    };
    img.addEventListener("load", handleLoad, { once: true });
    img.addEventListener("error", handleError, { once: true });
    img.src = sourceUrl;

    return () => {
      active = false;
      img.removeEventListener("load", handleLoad);
      img.removeEventListener("error", handleError);
      owned?.colorTexture.dispose();
      owned?.backingTexture?.dispose();
    };
  }, [sourceUrl, invalidate]);

  return loaded?.url === sourceUrl ? loaded.textures : null;
}

function useWorkingImageObjectUrl(assetId: string, enabled: boolean): string | null {
  const workspace = getProjectWorkspace();
  const [url, setUrl] = useState<string | null>(null);

  useEffect(() => {
    if (!enabled) {
      setUrl(null);
      return;
    }
    let file: File | null = null;
    try {
      file = workspace.assets.get(assetId);
    } catch {
      file = null;
    }
    if (!file) {
      setUrl(null);
      return;
    }
    const objectUrl = URL.createObjectURL(file);
    setUrl(objectUrl);
    return () => {
      URL.revokeObjectURL(objectUrl);
    };
  }, [assetId, enabled, workspace.assets]);

  return url;
}

function PlateFootprintFrame({
  widthMm,
  heightMm,
  color,
  opacity,
}: {
  widthMm: number;
  heightMm: number;
  color: string;
  opacity: number;
}) {
  const frameGeometry = useMemo(() => {
    const hw = Math.max(0.5, widthMm) / 2 + 0.6;
    const hh = Math.max(0.5, heightMm) / 2 + 0.6;
    const pts = [
      new THREE.Vector3(-hw, -hh, 0.05),
      new THREE.Vector3(hw, -hh, 0.05),
      new THREE.Vector3(hw, hh, 0.05),
      new THREE.Vector3(-hw, hh, 0.05),
      new THREE.Vector3(-hw, -hh, 0.05),
    ];
    return new THREE.BufferGeometry().setFromPoints(pts);
  }, [widthMm, heightMm]);

  useEffect(() => {
    return () => {
      frameGeometry.dispose();
    };
  }, [frameGeometry]);

  return (
    <lineLoop geometry={frameGeometry}>
      <lineBasicMaterial color={color} transparent opacity={opacity} />
    </lineLoop>
  );
}

interface PlateObjectSlab3DProps {
  object: ObjectDocument;
  entry: PlateObjectPreviewEntry | undefined;
  spacerThick: number;
  colorLayerHeightMm: number;
  structureMode: string;
  enableCoating: boolean;
  coatingHeightMm: number;
}

/**
 * Lightweight alpha-cutout 3D slab shown before first preview or while an object's
 * real segmented/vector GLB is building in the background.
 */
function PlateObjectSlab3D({
  object,
  entry,
  spacerThick,
  colorLayerHeightMm,
  structureMode,
  enableCoating,
  coatingHeightMm,
}: PlateObjectSlab3DProps) {
  const matchedUrl = entry?.previewImageUrl ?? entry?.previewBaseImageUrl ?? null;
  const fallbackUrl = useWorkingImageObjectUrl(object.workingImage.assetId, !matchedUrl);
  const textureUrl = matchedUrl ?? fallbackUrl;
  const textures = useSlabTextures(textureUrl);

  const widthMm = Math.max(0.5, object.transform.widthMm);
  const heightMm = Math.max(0.5, object.transform.heightMm);
  const safeSpacer = Math.max(0.2, Number.isFinite(spacerThick) ? spacerThick : 1.2);
  const safeColorH = Math.max(0.08, Number.isFinite(colorLayerHeightMm) ? colorLayerHeightMm : 0.4);
  const isDoubleSided = structureMode === "Double-sided";
  const topColorZ = safeSpacer + safeColorH;
  const coatingTopZ = topColorZ + Math.max(0.04, coatingHeightMm);
  const isPreviewed = Boolean(matchedUrl);
  const isPreviewing = entry?.status === "previewing" || entry?.glbStatus === "building";
  const isError = entry?.status === "error";

  const backingSteps = useMemo(
    () => [0.03, safeSpacer * 0.35, safeSpacer * 0.7, safeSpacer],
    [safeSpacer],
  );

  return (
    <group name={`plate-slab-${object.id}`}>
      {textures ? (
        <>
          {textures.backingTexture &&
            backingSteps.map((z, idx) => (
              <mesh key={`backing-${idx}`} position={[0, 0, z]}>
                <planeGeometry args={[widthMm, heightMm]} />
                <meshLambertMaterial
                  map={textures.backingTexture}
                  alphaTest={0.08}
                  side={THREE.DoubleSide}
                  color={isPreviewed ? PLATE_PREVIEW_TOKENS.slabReady : PLATE_PREVIEW_TOKENS.slabPending}
                />
              </mesh>
            ))}
          <mesh position={[0, 0, topColorZ]}>
            <planeGeometry args={[widthMm, heightMm]} />
            <meshBasicMaterial
              map={textures.colorTexture}
              alphaTest={0.08}
              toneMapped={false}
              side={THREE.DoubleSide}
              transparent={!isPreviewed || isPreviewing}
              opacity={isPreviewing ? 0.76 : isPreviewed ? 1.0 : 0.78}
            />
          </mesh>
          {isDoubleSided && (
            <mesh position={[0, 0, 0.01]}>
              <planeGeometry args={[widthMm, heightMm]} />
              <meshBasicMaterial
                map={textures.colorTexture}
                alphaTest={0.08}
                toneMapped={false}
                side={THREE.DoubleSide}
                transparent={!isPreviewed || isPreviewing}
                opacity={isPreviewing ? 0.76 : isPreviewed ? 1.0 : 0.78}
              />
            </mesh>
          )}
          {enableCoating && textures.backingTexture && (
            <mesh position={[0, 0, coatingTopZ]}>
              <planeGeometry args={[widthMm, heightMm]} />
              <meshPhysicalMaterial
                alphaMap={textures.backingTexture}
                alphaTest={0.08}
                transparent
                opacity={0.18}
                roughness={0.08}
                metalness={0.0}
                clearcoat={1.0}
                color={PLATE_PREVIEW_TOKENS.coat}
                depthWrite={false}
              />
            </mesh>
          )}
        </>
      ) : (
        <mesh position={[0, 0, safeSpacer / 2]}>
          <boxGeometry args={[widthMm, heightMm, safeSpacer]} />
          <meshLambertMaterial color={isError ? PLATE_PREVIEW_TOKENS.placeholderError : PLATE_PREVIEW_TOKENS.placeholder} transparent opacity={0.7} />
        </mesh>
      )}
    </group>
  );
}

interface PlateObject3DItemProps {
  object: ObjectDocument;
  plate: PlatePlan;
  entry: PlateObjectPreviewEntry | undefined;
  isSelected: boolean;
  previewActive: boolean;
  plateCoatingEnabled: boolean;
  plateCoatingHeightMm: number;
  failedGlbUrls: ReadonlySet<string>;
  isSpacePanActive: boolean;
  onSelectObject: (objectId: string) => void;
  onGlbError: (url: string) => void;
  onActiveCanvasBoundsChange?: (sourceUrl: string, bounds: PreviewSpaceBounds | null) => void;
}

/**
 * Isolated, memoized 3D representation of ONE placed object on the virtual build plate.
 *
 * Key architecture invariant:
 * - Every placed object mounts its OWN persistent `<InteractiveModelViewer>` as soon as its
 *   `glbUrl` is ready — NEVER conditional on `isSelected`!
 * - Switching active selection flips `isSelected` without unmounting, disposing, or rebuilding
 *   any object's GLB or `OutlineFrame3D`, making object switching instant (~1ms) and eliminating
 *   repeated mount/unmount/dispose warnings.
 * - Each object renders its own outline, cloisonne, coating, keychain loop, and fridge magnets
 *   from its own isolated `localModelBounds` and cached/document parameters.
 */
const PlateObject3DItem = memo(function PlateObject3DItem({
  object,
  plate,
  entry,
  isSelected,
  previewActive,
  plateCoatingEnabled,
  plateCoatingHeightMm,
  failedGlbUrls,
  isSpacePanActive,
  onSelectObject,
  onGlbError,
  onActiveCanvasBoundsChange,
}: PlateObject3DItemProps) {
  const [hovered, setHovered] = useState(false);
  const localModelBounds: PreviewSpaceBounds | null = null;
  const [localCanvasBoundsState, setLocalCanvasBoundsState] = useState<{
    url: string;
    bounds: PreviewSpaceBounds;
  } | null>(null);
  const isSelectedRef = useRef(isSelected);
  isSelectedRef.current = isSelected;

  // Only subscribe to live converterStore mutations for the active selected object;
  // peer objects stay strictly driven by their cached entry + ObjectDocument so selecting
  // another object never triggers re-renders or prop churn on sibling GLBs.
  const livePreviewGlbUrl = useConverterStore((s) => (isSelected ? s.previewGlbUrl : null));
  const liveColorRemapMap = useConverterStore((s) => (isSelected ? s.colorRemapMap : EMPTY_STRING_RECORD));
  const liveColorHeightMap = useConverterStore((s) => (isSelected ? s.color_height_map : EMPTY_NUMBER_RECORD));
  const liveSpacerThick = useConverterStore((s) => (isSelected ? s.spacer_thick : 1.2));
  const liveEnableRelief = useConverterStore((s) => (isSelected ? s.enable_relief : false));
  const liveAutoHeightMode = useConverterStore((s) => (isSelected ? s.autoHeightMode : "darker-higher"));
  const liveHeightmapThumbnailUrl = useConverterStore((s) => (isSelected ? s.heightmapThumbnailUrl : null));
  const liveHeightmapUploadSessionId = useConverterStore((s) => (isSelected ? s.heightmapUploadSessionId : null));
  const liveHeightmapMaxHeight = useConverterStore((s) => (isSelected ? s.heightmap_max_height : 3.0));
  const liveSessionId = useConverterStore((s) => (isSelected ? s.sessionId : null));
  const liveImagePreviewUrl = useConverterStore((s) => (isSelected ? s.imagePreviewUrl : null));
  const livePreviewBaseImageUrl = useConverterStore((s) => (isSelected ? s.previewBaseImageUrl : null));
  const liveStructureMode = useConverterStore((s) => (isSelected ? s.structure_mode : "Double-sided"));
  const liveEnableOutline = useConverterStore((s) => (isSelected ? s.enable_outline : false));
  const liveOutlineThroughBacking = useConverterStore((s) => isSelected && extendOutlineThroughBacking(s));
  const liveOutlineWidth = useConverterStore((s) => (isSelected ? s.outline_width : 2.0));
  const liveEnableInnerOutline = useConverterStore((s) => isSelected && s.enable_inner_outline);
  const liveInnerOutlineWidth = useConverterStore((s) => isSelected ? s.inner_outline_width : 2.0);
  const liveEnableCloisonne = useConverterStore((s) => (isSelected ? s.enable_cloisonne : false));
  const liveWireWidthMm = useConverterStore((s) => (isSelected ? s.wire_width_mm : 0.4));
  const liveWireHeightMm = useConverterStore((s) => (isSelected ? s.wire_height_mm : 0.1));
  const liveColorLayers = useConverterStore((s) => (isSelected ? s.color_layers : null));
  const liveLayerHeightMm = useConverterStore((s) => (isSelected ? s.layer_height_mm : null));
  const liveMaterialLayerCount = useConverterStore((s) => (isSelected ? s.materialLayerCount : 5));
  const liveMaterialLayerHeightMm = useConverterStore((s) => (isSelected ? s.materialLayerHeightMm : 0.08));
  const liveSourceVersion = useConverterStore((s) => (isSelected ? s.source_version : "material"));
  const livePuzzleEnabled = useConverterStore((s) => (isSelected ? s.puzzleEnabled : false));
  const livePuzzleOverlayUrl = useConverterStore((s) => (isSelected ? s.puzzleOverlayUrl : null));
  const liveEnableFridgeMagnet = useConverterStore((s) => (isSelected ? s.enable_fridge_magnet : false));
  const liveFridgeMagnets = useConverterStore((s) => (isSelected ? s.fridge_magnets : EMPTY_MAGNETS));
  const liveSelectedFridgeMagnetId = useConverterStore((s) => (isSelected ? s.selectedFridgeMagnetId : null));
  const selectFridgeMagnet = useConverterStore((s) => s.selectFridgeMagnet);
  const updateFridgeMagnetCenter = useConverterStore((s) => s.updateFridgeMagnetCenter);
  const liveAddLoop = useConverterStore((s) => (isSelected ? s.add_loop : false));
  const liveLoopWidth = useConverterStore((s) => (isSelected ? s.loop_width : 4));
  const liveLoopLength = useConverterStore((s) => (isSelected ? s.loop_length : 8));
  const liveLoopHole = useConverterStore((s) => (isSelected ? s.loop_hole : 2.5));
  const liveLoopAngle = useConverterStore((s) => (isSelected ? s.loop_angle : 0));
  const liveLoopOffsetX = useConverterStore((s) => (isSelected ? s.loop_offset_x : 0));
  const liveLoopOffsetY = useConverterStore((s) => (isSelected ? s.loop_offset_y : 0));
  const livePreviewWidth = useConverterStore((s) => (isSelected ? s.preview_width_mm : null));
  const livePreviewHeight = useConverterStore((s) => (isSelected ? s.preview_height_mm : null));
  const livePreviewPixelWidth = useConverterStore((s) => (isSelected ? s.previewPixelWidth : null));
  const livePreviewPixelHeight = useConverterStore((s) => (isSelected ? s.previewPixelHeight : null));
  const liveLargeFormatEnabled = useConverterStore((s) => (isSelected ? s.largeFormatEnabled : false));
  const liveLargeFormatTileOverlayVisible = useConverterStore((s) =>
    isSelected ? s.largeFormatTileOverlayVisible : false,
  );
  const liveTileWidthMm = useConverterStore((s) => (isSelected ? s.tileWidthMm : 200));
  const liveTileHeightMm = useConverterStore((s) => (isSelected ? s.tileHeightMm : 200));

  const pose = computePlateObjectWorldPose(object.transform, plate);
  const expectedSignature = useMemo(
    () => computeObjectPreviewSignature(object, plate),
    [object, plate],
  );
  const isStale = Boolean(entry && entry.signature !== expectedSignature);

  // CRITICAL: Keep the same GLB URL across isSelected transitions so InteractiveModelViewer
  // stays mounted (0 unmount, 0 dispose, 0 OutlineFrame3D rebuild when switching objects!).
  const effectiveGlbUrl =
    isSelected && livePreviewGlbUrl
      ? livePreviewGlbUrl
      : entry?.previewGlbUrl ?? null;

  const canMountFullGlb = Boolean(
    previewActive && effectiveGlbUrl && !failedGlbUrls.has(effectiveGlbUrl),
  );

  // Resolve per-object visual parameters (live for selected; cached entry + ObjectDocument for peers)
  const docGeom = object.converterSettings?.geometry;
  const docFeatures = object.converterSettings?.features;
  const plateGeom = plate.converterSettings?.geometry;

  const spacerThick = isSelected
    ? liveSpacerThick
    : entry?.spacerThick ?? plateGeom?.spacer_thick ?? 1.2;
  const structureMode = isSelected
    ? liveStructureMode
    : entry?.structureMode ?? plateGeom?.structure_mode ?? "Double-sided";
  const colorLayerHeightMm = isSelected
    ? resolvePreviewColorLayerHeightMm(
        liveSourceVersion === "material"
          ? liveMaterialLayerCount * (liveMaterialLayerHeightMm || 0.08)
          : typeof liveColorLayers === "number" && typeof liveLayerHeightMm === "number"
            ? liveColorLayers * liveLayerHeightMm
            : undefined,
      )
    : entry?.colorLayerHeightMm ?? 0.4;
  const printingLayerHeightMm = isSelected
    ? liveSourceVersion === "material"
      ? liveMaterialLayerHeightMm || 0.08
      : liveLayerHeightMm ?? 0.08
    : entry?.layerHeightMm ?? 0.08;

  const enableOuterOutline = isSelected
    ? liveEnableOutline
    : entry?.enableOutline ?? object.outline.enabled;
  const enableInnerOutline = isSelected
    ? liveEnableInnerOutline
    : entry?.enableInnerOutline ?? object.outline.innerEnabled ?? enableOuterOutline;
  const outlineWidth = enableOuterOutline
    ? (isSelected ? liveOutlineWidth : entry?.outlineWidth ?? object.outline.widthMm) : 0;
  const innerOutlineWidth = enableInnerOutline
    ? (isSelected ? liveInnerOutlineWidth : entry?.innerOutlineWidth ?? object.outline.innerWidthMm ?? object.outline.widthMm) : 0;
  const enableOutline = outlineWidth > 0 || innerOutlineWidth > 0;
  const enableRelief = isSelected
    ? liveEnableRelief
    : entry?.enableRelief ?? Boolean(docFeatures?.relief?.enable_relief);
  const enableCloisonne = isSelected
    ? liveEnableCloisonne
    : entry?.enableCloisonne ?? Boolean(docFeatures?.cloisonne?.enable_cloisonne);
  const wireWidthMm = isSelected
    ? liveWireWidthMm
    : entry?.wireWidthMm ?? docFeatures?.cloisonne?.wire_width_mm ?? 0.4;
  const wireHeightMm = isSelected
    ? liveWireHeightMm
    : entry?.wireHeightMm ?? docFeatures?.cloisonne?.wire_height_mm ?? 0.1;
  const rawColorRemapMap = isSelected
    ? liveColorRemapMap
    : entry?.colorRemapMap ?? EMPTY_STRING_RECORD;
  const colorRemapMap =
    Object.keys(rawColorRemapMap).length === 0 ? EMPTY_STRING_RECORD : rawColorRemapMap;
  const rawColorHeightMap = isSelected
    ? liveColorHeightMap
    : entry?.colorHeightMap ?? EMPTY_NUMBER_RECORD;
  const colorHeightMap =
    Object.keys(rawColorHeightMap).length === 0 ? EMPTY_NUMBER_RECORD : rawColorHeightMap;

  // Per-object keychain loop & fridge magnet params
  const addLoop = isSelected
    ? liveAddLoop
    : entry?.addLoop ?? Boolean(docGeom?.add_loop);
  const loopWidth = isSelected
    ? liveLoopWidth
    : entry?.loopWidth ?? docGeom?.loop_width ?? 4;
  const loopLength = isSelected
    ? liveLoopLength
    : entry?.loopLength ?? docGeom?.loop_length ?? 8;
  const loopHole = isSelected
    ? liveLoopHole
    : entry?.loopHole ?? docGeom?.loop_hole ?? 2.5;
  const loopAngle = isSelected
    ? liveLoopAngle
    : entry?.loopAngle ?? docGeom?.loop_angle ?? 0;
  const loopOffsetX = isSelected
    ? liveLoopOffsetX
    : entry?.loopOffsetX ?? docGeom?.loop_offset_x ?? 0;
  const loopOffsetY = isSelected
    ? liveLoopOffsetY
    : entry?.loopOffsetY ?? docGeom?.loop_offset_y ?? 0;

  const enableFridgeMagnet = isSelected
    ? liveEnableFridgeMagnet
    : entry?.enableFridgeMagnet ?? Boolean(docFeatures?.fridge_magnet?.enable_fridge_magnet);
  const fridgeMagnets = isSelected
    ? liveFridgeMagnets
    : entry?.fridgeMagnets ?? docFeatures?.fridge_magnet?.fridge_magnets ?? EMPTY_MAGNETS;

  const previewWidthMm = isSelected
    ? livePreviewWidth ?? entry?.previewWidthMm ?? object.transform.widthMm
    : entry?.previewWidthMm ?? object.transform.widthMm;
  const previewHeightMm = isSelected
    ? livePreviewHeight ?? entry?.previewHeightMm ?? object.transform.heightMm
    : entry?.previewHeightMm ?? object.transform.heightMm;
  const previewPixelWidth = isSelected
    ? livePreviewPixelWidth ?? entry?.previewPixelWidth ?? null
    : entry?.previewPixelWidth ?? null;
  const previewPixelHeight = isSelected
    ? livePreviewPixelHeight ?? entry?.previewPixelHeight ?? null
    : entry?.previewPixelHeight ?? null;

  const { scaleX, scaleY } = useMemo(
    () =>
      computeScaleFactor(
        object.transform.widthMm,
        object.transform.heightMm,
        previewWidthMm,
        previewHeightMm,
      ),
    [object.transform.widthMm, object.transform.heightMm, previewWidthMm, previewHeightMm],
  );

  const rasterCellSize =
    previewWidthMm && previewPixelWidth && previewPixelWidth > 0
      ? previewWidthMm / previewPixelWidth
      : undefined;

  const previewSpace = useMemo(
    () =>
      localModelBounds ? createPreviewSpace(localModelBounds, scaleX, scaleY) : null,
    [localModelBounds, scaleX, scaleY],
  );

  const handleCanvasBounds = useCallback(
    (sourceUrl: string, bounds: PreviewSpaceBounds | null) => {
      setLocalCanvasBoundsState((curr) => {
        if (bounds) return { url: sourceUrl, bounds };
        return curr?.url === sourceUrl ? null : curr;
      });
      if (isSelectedRef.current) {
        onActiveCanvasBoundsChange?.(sourceUrl, bounds);
      }
    },
    [onActiveCanvasBoundsChange],
  );

  useEffect(() => {
    if (!isSelected || !effectiveGlbUrl) return;
    if (localCanvasBoundsState?.url === effectiveGlbUrl) {
      onActiveCanvasBoundsChange?.(effectiveGlbUrl, localCanvasBoundsState.bounds);
    }
  }, [isSelected, effectiveGlbUrl, localCanvasBoundsState, onActiveCanvasBoundsChange]);

  const handleGlbBoundaryError = useCallback(() => {
    if (effectiveGlbUrl) {
      onGlbError(effectiveGlbUrl);
    }
  }, [effectiveGlbUrl, onGlbError]);

  const handleClick = useCallback(
    (event: ThreeEvent<MouseEvent>) => {
      event.stopPropagation();
      if (!isSelected) {
        onSelectObject(object.id);
      }
    },
    [isSelected, object.id, onSelectObject],
  );

  const handlePointerOver = useCallback((event: ThreeEvent<PointerEvent>) => {
    event.stopPropagation();
    setHovered(true);
  }, []);

  const handlePointerOut = useCallback(() => {
    setHovered(false);
  }, []);

  const activeCanvasBounds =
    effectiveGlbUrl && localCanvasBoundsState?.url === effectiveGlbUrl
      ? localCanvasBoundsState.bounds
      : null;

  const heightmapReliefUrl =
    isSelected &&
    liveEnableRelief &&
    liveAutoHeightMode === "use-heightmap" &&
    Boolean(liveSessionId) &&
    liveHeightmapUploadSessionId === liveSessionId
      ? liveHeightmapThumbnailUrl
      : null;
  const heightmapArtworkUrl = isSelected
    ? livePreviewBaseImageUrl ?? liveImagePreviewUrl
    : null;

  const largeFormatPlacement = useMemo(() => {
    if (
      !isSelected ||
      !liveLargeFormatEnabled ||
      !liveLargeFormatTileOverlayVisible ||
      !previewSpace
    ) {
      return null;
    }
    let displayCanvasBounds: PreviewSpaceBounds | null = null;
    if (activeCanvasBounds) {
      const min = previewSpace.toDisplayPoint({
        x: activeCanvasBounds.minX,
        y: activeCanvasBounds.minY,
      });
      const max = previewSpace.toDisplayPoint({
        x: activeCanvasBounds.maxX,
        y: activeCanvasBounds.maxY,
      });
      displayCanvasBounds = {
        minX: Math.min(min.x, max.x),
        maxX: Math.max(min.x, max.x),
        minY: Math.min(min.y, max.y),
        maxY: Math.max(min.y, max.y),
        maxZ: activeCanvasBounds.maxZ,
      };
    }
    const placement = computePuzzleOverlayPlacement(
      previewSpace.displayBounds,
      spacerThick,
      enableRelief,
      colorHeightMap,
      enableOutline,
      enableCloisonne,
      wireHeightMm,
      displayCanvasBounds,
    );
    if (!placement) return null;
    return {
      bounds: {
        minX: placement.centerX - placement.width / 2,
        maxX: placement.centerX + placement.width / 2,
        minY: placement.centerY - placement.height / 2,
        maxY: placement.centerY + placement.height / 2,
      },
      z: placement.z,
    };
  }, [
    activeCanvasBounds,
    colorHeightMap,
    enableCloisonne,
    enableOutline,
    enableRelief,
    isSelected,
    liveLargeFormatEnabled,
    liveLargeFormatTileOverlayVisible,
    previewSpace,
    spacerThick,
    wireHeightMm,
  ]);

  const isError = entry?.status === "error";
  const isPreviewing = entry?.status === "previewing" || entry?.glbStatus === "building";
  const isPreviewed = Boolean(entry?.previewImageUrl || effectiveGlbUrl);
  const showFrame = isSelected || hovered || isError || isPreviewing || !isPreviewed || isStale;
  const frameColor = isError
    ? PLATE_PREVIEW_TOKENS.frameActive
    : isSelected
      ? PLATE_PREVIEW_TOKENS.frameActive
      : hovered || isPreviewing
        ? PLATE_PREVIEW_TOKENS.frameHover
        : PLATE_PREVIEW_TOKENS.frameIdle;

  const slabFallback = (
    <PlateObjectSlab3D
      object={object}
      entry={entry}
      spacerThick={spacerThick}
      colorLayerHeightMm={colorLayerHeightMm}
      structureMode={structureMode}
      enableCoating={plateCoatingEnabled}
      coatingHeightMm={plateCoatingHeightMm}
    />
  );

  // Fallback bounds from ObjectTransform so even while GLB builds, KeychainRing3D /
  // FridgeMagnet3D can still render cleanly at the object's footprint!
  const effectiveOverlayBounds: PreviewSpaceBounds = useMemo(() => {
    if (previewSpace?.displayBounds) {
      return previewSpace.displayBounds;
    }
    const hw = Math.max(0.5, object.transform.widthMm) / 2;
    const hh = Math.max(0.5, object.transform.heightMm) / 2;
    return {
      minX: -hw,
      maxX: hw,
      minY: -hh,
      maxY: hh,
      maxZ: spacerThick + colorLayerHeightMm,
    };
  }, [
    colorLayerHeightMm,
    object.transform.heightMm,
    object.transform.widthMm,
    previewSpace,
    spacerThick,
  ]);

  const hitboxZ = Math.max(0.2, spacerThick + colorLayerHeightMm + 0.05);

  return (
    <group
      name={`plate-object-${object.id}`}
      position={pose.position}
      rotation={[0, 0, pose.rotationZ]}
    >
      {/* 2-triangle invisible picking proxy — keeps R3F pointer raycasting O(1)
          instead of scanning millions of GLB triangles on the main thread! */}
      <mesh
        name={`plate-hitbox-${object.id}`}
        position={[0, 0, hitboxZ]}
        onClick={handleClick}
        onPointerOver={handlePointerOver}
        onPointerOut={handlePointerOut}
      >
        <planeGeometry args={[Math.max(1, object.transform.widthMm), Math.max(1, object.transform.heightMm)]} />
        <meshBasicMaterial
          transparent
          opacity={0}
          depthWrite={false}
          colorWrite={false}
          side={THREE.DoubleSide}
        />
      </mesh>

      {canMountFullGlb && effectiveGlbUrl ? (
        <SceneErrorBoundary
          key={effectiveGlbUrl}
          onError={handleGlbBoundaryError}
          fallback={slabFallback}
        >
          <Suspense fallback={slabFallback}>
            <InteractiveModelViewer
              url={effectiveGlbUrl}
              sourceRole="quick-preview"
              colorRemapMap={colorRemapMap}
              colorHeightMap={colorHeightMap}
              baseHeight={spacerThick}
              enableRelief={enableRelief}
              scaleX={scaleX}
              scaleY={scaleY}
              spacerThick={spacerThick}
              structureMode={structureMode}
              enableOutline={enableOutline}
              outlineWidth={outlineWidth}
              innerOutlineWidth={innerOutlineWidth}
              outlineThroughBacking={isSelected ? liveOutlineThroughBacking : entry?.outlineThroughBacking === true}
              enableCloisonne={enableCloisonne}
              wireWidthMm={wireWidthMm}
              wireHeightMm={wireHeightMm}
              enableFridgeMagnet={enableFridgeMagnet}
              rasterCellSize={rasterCellSize}
              puzzleOverlayEnabled={isSelected && livePuzzleEnabled && Boolean(livePuzzleOverlayUrl)}
              puzzleOverlayUrl={isSelected ? livePuzzleOverlayUrl : null}
              colorLayerHeightMm={colorLayerHeightMm}
              onPreviewCanvasBoundsChange={handleCanvasBounds}
              heightmapReliefUrl={heightmapReliefUrl}
              heightmapArtworkUrl={heightmapArtworkUrl}
              heightmapReliefMaxHeightMm={liveHeightmapMaxHeight}
              enableCoating={plateCoatingEnabled}
              coatingHeightMm={plateCoatingHeightMm}
              printingLayerHeightMm={printingLayerHeightMm}
            />
          </Suspense>
        </SceneErrorBoundary>
      ) : (
        slabFallback
      )}

      {/* Selection / hover / status footprint outline on the virtual build plate */}
      {showFrame && (
        <PlateFootprintFrame
          widthMm={object.transform.widthMm}
          heightMm={object.transform.heightMm}
          color={frameColor}
          opacity={isSelected || isError ? 0.92 : 0.62}
        />
      )}

      {/* Real 3D keychain loop for selected object on the plate */}
      {isSelected && addLoop && (
        <KeychainRing3D
          enabled={addLoop}
          width={loopWidth}
          length={loopLength}
          hole={loopHole}
          angle={loopAngle}
          offsetX={loopOffsetX}
          offsetY={loopOffsetY}
          anchor={null}
          cameraPanModifierActive={isSpacePanActive}
        />
      )}

      {/* Large-format tile overlay for active object */}
      {isSelected && effectiveGlbUrl && largeFormatPlacement && (
        <LargeFormatTileOverlay3D
          bounds={largeFormatPlacement.bounds}
          z={largeFormatPlacement.z}
          totalWidthMm={object.transform.widthMm}
          totalHeightMm={resolveLargeFormatTotalHeightMm(
            object.transform.widthMm,
            object.transform.heightMm,
            previewPixelWidth,
            previewPixelHeight,
          )}
          tileWidthMm={liveTileWidthMm}
          tileHeightMm={liveTileHeightMm}
        />
      )}

      {/* Real 3D fridge magnet cavities for selected object on the plate */}
      {isSelected && enableFridgeMagnet && fridgeMagnets.length > 0 && (
        <FridgeMagnet3D
          enabled={enableFridgeMagnet}
          magnets={fridgeMagnets}
          selectedMagnetId={isSelected ? liveSelectedFridgeMagnetId : null}
          modelBounds={effectiveOverlayBounds}
          onSelectMagnet={isSelected ? selectFridgeMagnet : NOOP_SELECT_MAGNET}
          onUpdateMagnetCenter={isSelected ? updateFridgeMagnetCenter : NOOP_UPDATE_MAGNET}
          cameraPanModifierActive={isSpacePanActive}
        />
      )}
    </group>
  );
});

export interface PlatePreviewModelsProps {
  objects: readonly ObjectDocument[];
  plate: PlatePlan;
  selectedObjectId: string | null;
  previewActive: boolean;
  onPreviewCanvasBoundsChange?: (sourceUrl: string, bounds: PreviewSpaceBounds | null) => void;
  onReadyChange?: (ready: boolean) => void;
  isSpacePanActive: boolean;
}

/**
 * True multi-object 3D build-plate preview renderer for StudioWorkspacePage.
 * Places every `placement === "plate"` object at its exact 2D layout `(xMm, yMm, rotationDeg)`
 * on `BedPlatform`, keeps every object's real 3D GLB + outline + keychain loop + magnets
 * persistently mounted & cached across selection switches, and isolates errors per object.
 */
export default memo(function PlatePreviewModels({
  objects,
  plate,
  selectedObjectId,
  previewActive,
  onPreviewCanvasBoundsChange,
  onReadyChange,
  isSpacePanActive,
}: PlatePreviewModelsProps) {
  const workspace = getProjectWorkspace();
  const camera = useThree((state) => state.camera);
  const controls = useThree((state) => state.controls);
  const invalidate = useThree((state) => state.invalidate);
  const busy = useStore(workspace.ui, (s) => s.busy);

  const previewEntries = usePlatePreviewStore((s) => s.entries);
  const liveIsLoading = useConverterStore((s) => s.isLoading);
  const liveEnableCoating = useConverterStore((s) => s.enable_coating);
  const liveCoatingHeightMm = useConverterStore((s) => s.coating_height_mm);
  const [failedGlbUrls, setFailedGlbUrls] = useState<ReadonlySet<string>>(() => new Set());
  const hasFramedPlateRef = useRef<string | null>(null);

  // Frame camera to the full build plate once when entering multi-object plate mode
  // or when the bed dimensions change; never fight user orbit/zoom or object switching.
  useEffect(() => {
    if (!previewActive || objects.length === 0) return;
    const plateKey = `${plate.widthMm}x${plate.heightMm}`;
    if (hasFramedPlateRef.current === plateKey) return;
    hasFramedPlateRef.current = plateKey;

    const perspCam = camera as THREE.PerspectiveCamera;
    const pose = computeBedPreviewCameraPose(plate.widthMm, plate.heightMm, perspCam.fov);
    camera.position.set(...pose.position);
    camera.lookAt(...pose.target);
    camera.updateProjectionMatrix();

    if (controls) {
      const oc = controls as unknown as {
        target: THREE.Vector3;
        maxDistance: number;
        minDistance: number;
        update: () => void;
      };
      oc.target.set(...pose.target);
      oc.maxDistance = Math.max(2000, pose.fitDistance * 5);
      oc.minDistance = Math.min(10, pose.fitDistance * 0.08);
      oc.update();
    }
    invalidate();
  }, [previewActive, objects.length, plate.widthMm, plate.heightMm, camera, controls, invalidate]);

  useEffect(() => {
    onReadyChange?.(true);
    return () => onReadyChange?.(false);
  }, [onReadyChange]);

  useEffect(() => {
    if (previewActive) {
      invalidate();
    }
  }, [previewActive, objects, previewEntries, selectedObjectId, invalidate]);

  const handleSelectObject = useCallback(
    (objectId: string) => {
      if (busy || liveIsLoading || objectId === selectedObjectId) return;
      void workspace.activate(objectId);
    },
    [busy, liveIsLoading, selectedObjectId, workspace],
  );

  const handleGlbError = useCallback((url: string) => {
    useGLTF.clear(url);
    setFailedGlbUrls((prev) => {
      if (prev.has(url)) return prev;
      const next = new Set(prev);
      next.add(url);
      return next;
    });
  }, []);

  const plateCoatingEnabled = Boolean(
    liveEnableCoating || plate.converterSettings?.coating?.enable_coating,
  );
  const plateCoatingHeightMm =
    liveCoatingHeightMm ?? plate.converterSettings?.coating?.coating_height_mm ?? 0.08;

  return (
    <group name="plate-preview-models">
      {objects.map((object) => (
        <PlateObject3DItem
          key={object.id}
          object={object}
          plate={plate}
          entry={previewEntries[object.id]}
          isSelected={object.id === selectedObjectId}
          previewActive={previewActive}
          plateCoatingEnabled={plateCoatingEnabled}
          plateCoatingHeightMm={plateCoatingHeightMm}
          failedGlbUrls={failedGlbUrls}
          isSpacePanActive={isSpacePanActive}
          onSelectObject={handleSelectObject}
          onGlbError={handleGlbError}
          onActiveCanvasBoundsChange={onPreviewCanvasBoundsChange}
        />
      ))}
    </group>
  );
});
