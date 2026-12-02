import { useEffect, useLayoutEffect, useRef, useState } from "react";
import * as THREE from "three";
import { attachReliefWallShader, type ReliefWallAtlas } from "./reliefWallMaterial";
import {
  buildHeightmapSurfaceGeometry,
  mapHeightmapGrayscaleToHeights,
  sampleArtworkCells,
} from "./creativePreview3DUtils";

const MAX_HEIGHTMAP_GRID_EDGE = 160;
const MIN_RELIEF_SURFACE_HEIGHT_MM = 0.08;
const ARTWORK_ALPHA_TEST = 0.04;

interface HeightmapBounds {
  minX: number;
  maxX: number;
  minY: number;
  maxY: number;
}

interface HeightmapSurfaceResources {
  mesh: THREE.Mesh<THREE.BufferGeometry, THREE.MeshStandardMaterial[]>;
  artworkTexture: THREE.Texture;
  sampleLevels: Uint16Array;
}

export interface HeightmapReliefSurface3DProps {
  enabled: boolean;
  heightmapUrl: string | null;
  artworkUrl: string | null;
  modelBounds: HeightmapBounds | null;
  spacerThickMm: number;
  maximumHeightMm: number;
  wallAtlas?: ReliefWallAtlas | null;
  onReadyChange?: (ready: boolean) => void;
}

function disposeSurfaceResources(resources: HeightmapSurfaceResources | null): void {
  if (!resources) return;
  resources.mesh.geometry.dispose();
  for (const material of resources.mesh.material) material.dispose();
  resources.artworkTexture.dispose();
}

function textureImageSize(image: CanvasImageSource): { width: number; height: number } | null {
  const candidate = image as { width?: number; height?: number };
  const width = Number(candidate.width);
  const height = Number(candidate.height);
  if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) {
    return null;
  }
  return { width: Math.round(width), height: Math.round(height) };
}

function readLightweightGrayscale(image: CanvasImageSource): {
  grayscale: Uint8Array;
  width: number;
  height: number;
} | null {
  const sourceSize = textureImageSize(image);
  if (!sourceSize) return null;
  const scale = Math.min(1, MAX_HEIGHTMAP_GRID_EDGE / Math.max(sourceSize.width, sourceSize.height));
  const width = Math.max(1, Math.round(sourceSize.width * scale));
  const height = Math.max(1, Math.round(sourceSize.height * scale));
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const context = canvas.getContext("2d", { willReadFrequently: true });
  if (!context) return null;
  try {
    context.imageSmoothingEnabled = false;
    context.drawImage(image, 0, 0, width, height);
    const rgba = context.getImageData(0, 0, width, height).data;
    const grayscale = new Uint8Array(width * height);
    for (let index = 0; index < grayscale.length; index += 1) {
      grayscale[index] = rgba[index * 4] ?? 0;
    }
    return { grayscale, width, height };
  } catch {
    return null;
  }
}

function buildSurfaceResources({
  heightmapTexture,
  artworkTexture,
  modelBounds,
}: {
  heightmapTexture: THREE.Texture;
  artworkTexture: THREE.Texture;
  modelBounds: HeightmapBounds;
}): HeightmapSurfaceResources | null {
  const image = heightmapTexture.image as CanvasImageSource | undefined;
  const artworkImage = artworkTexture.image as CanvasImageSource | undefined;
  if (!image || !artworkImage) return null;
  const samples = readLightweightGrayscale(image);
  if (!samples) return null;
  const artworkCells = sampleArtworkCells(
    artworkImage,
    samples.width,
    samples.height,
    Math.ceil(ARTWORK_ALPHA_TEST * 255),
  );
  if (!artworkCells) return null;

  const modelWidth = modelBounds.maxX - modelBounds.minX;
  const modelHeight = modelBounds.maxY - modelBounds.minY;
  if (!Number.isFinite(modelWidth) || !Number.isFinite(modelHeight) || modelWidth <= 0 || modelHeight <= 0) {
    return null;
  }

  // A zero skirt and levels 1..256 preserve the step topology even when
  // a drag momentarily makes every occupied cell the same physical height.
  const heights = Float32Array.from(samples.grayscale, (gray) => gray + 1);
  const geometry = buildHeightmapSurfaceGeometry({
    modelWidth,
    modelHeight,
    sampleWidth: samples.width,
    sampleHeight: samples.height,
    heights,
    skirtBaseHeightMm: 0,
    solidCellMask: artworkCells.solidMask,
    solidCellColorsSrgb: artworkCells.colorsSrgb,
  });

  artworkTexture.colorSpace = THREE.SRGBColorSpace;
  artworkTexture.generateMipmaps = false;
  artworkTexture.minFilter = THREE.LinearFilter;
  artworkTexture.magFilter = THREE.LinearFilter;
  artworkTexture.wrapS = THREE.ClampToEdgeWrapping;
  artworkTexture.wrapT = THREE.ClampToEdgeWrapping;
  artworkTexture.needsUpdate = true;
  const materialOptions: THREE.MeshStandardMaterialParameters = {
    map: artworkTexture,
    side: THREE.DoubleSide,
    roughness: 0.72,
    metalness: 0,
    toneMapped: true,
    polygonOffset: true,
    polygonOffsetFactor: -1,
    polygonOffsetUnits: -1,
  };
  const surfaceMaterial = new THREE.MeshStandardMaterial({
    ...materialOptions,
    alphaTest: ARTWORK_ALPHA_TEST,
  });
  const wallMaterial = new THREE.MeshStandardMaterial({
    ...materialOptions,
    map: null,
    alphaTest: 0,
    transparent: false,
    vertexColors: true,
  });
  const mesh = new THREE.Mesh(geometry, [surfaceMaterial, wallMaterial]);
  mesh.name = "heightmap_relief_surface";
  mesh.position.set(
    (modelBounds.minX + modelBounds.maxX) / 2,
    (modelBounds.minY + modelBounds.maxY) / 2,
    0,
  );
  mesh.renderOrder = 40;
  const positions = geometry.getAttribute("position");
  const sampleLevels = Uint16Array.from({ length: positions.count }, (_, i) => positions.getZ(i));
  return { mesh, artworkTexture, sampleLevels };
}

const GRAYSCALE_LEVELS = Uint8Array.from({ length: 256 }, (_, i) => i);

/** Render a bounded, downsampled heightmap surface over the lightweight GLB. */
export default function HeightmapReliefSurface3D({
  enabled,
  heightmapUrl,
  artworkUrl,
  modelBounds,
  spacerThickMm,
  maximumHeightMm,
  wallAtlas,
  onReadyChange,
}: HeightmapReliefSurface3DProps) {
  const [resources, setResources] = useState<HeightmapSurfaceResources | null>(null);
  const resourcesRef = useRef<HeightmapSurfaceResources | null>(null);

  useEffect(() => {
    disposeSurfaceResources(resourcesRef.current);
    resourcesRef.current = null;
    setResources(null);
    if (!enabled || !heightmapUrl || !artworkUrl || !modelBounds) return;

    let active = true;
    let failed = false;
    let heightmapTexture: THREE.Texture | null = null;
    let artworkTexture: THREE.Texture | null = null;
    const disposePending = () => {
      heightmapTexture?.dispose();
      artworkTexture?.dispose();
      heightmapTexture = null;
      artworkTexture = null;
    };
    const maybeCommit = () => {
      if (failed || !heightmapTexture || !artworkTexture) return;
      const next = buildSurfaceResources({
        heightmapTexture,
        artworkTexture,
        modelBounds,
      });
      heightmapTexture.dispose();
      heightmapTexture = null;
      if (!active || !next) {
        artworkTexture.dispose();
        artworkTexture = null;
        return;
      }
      resourcesRef.current = next;
      artworkTexture = null;
      setResources(next);
    };
    const fail = () => {
      failed = true;
      disposePending();
      if (active) setResources(null);
    };

    const loader = new THREE.TextureLoader();
    loader.load(
      heightmapUrl,
      (texture) => {
        if (!active || failed) {
          texture.dispose();
          return;
        }
        heightmapTexture = texture;
        maybeCommit();
      },
      undefined,
      fail,
    );
    loader.load(
      artworkUrl,
      (texture) => {
        if (!active || failed) {
          texture.dispose();
          return;
        }
        artworkTexture = texture;
        maybeCommit();
      },
      undefined,
      fail,
    );

    return () => {
      active = false;
      disposePending();
      if (resourcesRef.current) {
        disposeSurfaceResources(resourcesRef.current);
        resourcesRef.current = null;
      }
    };
  }, [artworkUrl, enabled, heightmapUrl, modelBounds]);

  useLayoutEffect(() => {
    if (!resources) return;
    const { mesh, sampleLevels } = resources;
    const heights = mapHeightmapGrayscaleToHeights(GRAYSCALE_LEVELS, MIN_RELIEF_SURFACE_HEIGHT_MM, maximumHeightMm);
    const positions = mesh.geometry.getAttribute("position");
    const tops = mesh.geometry.getAttribute("reliefTopZ");
    for (let start = 0; start < positions.count; start += 4) {
      const top = heights[sampleLevels[start] - 1];
      for (let i = start; i < start + 4; i++) {
        positions.setZ(i, sampleLevels[i] ? heights[sampleLevels[i] - 1] : 0);
        tops.setX(i, top);
      }
    }
    positions.needsUpdate = true;
    tops.needsUpdate = true;
    mesh.geometry.computeBoundingBox();
    mesh.geometry.computeBoundingSphere();
  }, [resources, maximumHeightMm]);
  useLayoutEffect(() => {
    if (resources) resources.mesh.position.z = Math.max(0, spacerThickMm);
  }, [resources, spacerThickMm]);
  useLayoutEffect(() => {
    if (resources && wallAtlas) return attachReliefWallShader(resources.mesh.material[1], wallAtlas);
  }, [resources, wallAtlas]);
  useLayoutEffect(() => {
    if (!resources) return;
    onReadyChange?.(true);
    return () => onReadyChange?.(false);
  }, [resources, onReadyChange]);

  return resources ? <primitive object={resources.mesh} /> : null;
}
