import * as THREE from "three";
import { BED_OUTER_RADIUS_MM } from "./bedPlatformTexture";

const MIN_VISIBLE_BED_THICKNESS_MM = 3.2;
const FALLBACK_BED_THICKNESS_MM = 2.6;

export const BED_SURFACE_MATERIAL_INDEX = 0;
export const BED_BODY_MATERIAL_INDEX = 1;

/** Keep the printed artwork on upward-facing flat faces only. */
function groupBedFacesByMaterial(geometry: THREE.BufferGeometry): void {
  const position = geometry.getAttribute("position");
  const index = geometry.getIndex();
  const count = index?.count ?? position.count;
  const surfaceIndices: number[] = [];
  const bodyIndices: number[] = [];
  const a = new THREE.Vector3();
  const b = new THREE.Vector3();
  const c = new THREE.Vector3();
  const normal = new THREE.Vector3();

  for (let offset = 0; offset < count; offset += 3) {
    const ia = index ? index.getX(offset) : offset;
    const ib = index ? index.getX(offset + 1) : offset + 1;
    const ic = index ? index.getX(offset + 2) : offset + 2;
    a.fromBufferAttribute(position, ia);
    b.fromBufferAttribute(position, ib).sub(a);
    c.fromBufferAttribute(position, ic).sub(a);
    normal.crossVectors(b, c).normalize();
    const target = normal.z > 0.999 ? surfaceIndices : bodyIndices;
    target.push(ia, ib, ic);
  }

  // Batch each material into one draw call, including unordered native STL faces.
  geometry.setIndex(surfaceIndices.concat(bodyIndices));
  geometry.clearGroups();
  if (surfaceIndices.length > 0) {
    geometry.addGroup(0, surfaceIndices.length, BED_SURFACE_MATERIAL_INDEX);
  }
  if (bodyIndices.length > 0) {
    geometry.addGroup(surfaceIndices.length, bodyIndices.length, BED_BODY_MATERIAL_INDEX);
  }
}

export interface BedSilkscreenSheenUniforms {
  uLogoBounds: { value: THREE.Vector4 };
  uBedInnerColor: { value: THREE.Color };
  uSheenProgress: { value: number };
  uSheenStrength: { value: number };
}

/**
 * Attach a restrained ink-only silkscreen satin sheen pass to the build plate surface.
 * Only silkscreen ink inside uLogoBounds catches the slow diagonal light sweep; empty plate stays untouched.
 */
export function attachBedSilkscreenSheen(
  material: THREE.MeshStandardMaterial,
): BedSilkscreenSheenUniforms {
  const existing = material.userData.silkscreenSheen as
    | BedSilkscreenSheenUniforms
    | undefined;
  if (existing) return existing;

  const uniforms: BedSilkscreenSheenUniforms = {
    uLogoBounds: { value: new THREE.Vector4(0.32, 0.44, 0.68, 0.56) },
    uBedInnerColor: { value: new THREE.Color("#d4d8de") },
    uSheenProgress: { value: -1 },
    uSheenStrength: { value: 0 },
  };
  material.userData.silkscreenSheen = uniforms;
  material.customProgramCacheKey = () => "lumina-bed-silkscreen-sheen-v2";
  material.onBeforeCompile = (shader) => {
    shader.uniforms.uLogoBounds = uniforms.uLogoBounds;
    shader.uniforms.uBedInnerColor = uniforms.uBedInnerColor;
    shader.uniforms.uSheenProgress = uniforms.uSheenProgress;
    shader.uniforms.uSheenStrength = uniforms.uSheenStrength;
    shader.fragmentShader = shader.fragmentShader
      .replace(
        "#include <common>",
        `#include <common>
uniform vec4 uLogoBounds;
uniform vec3 uBedInnerColor;
uniform float uSheenProgress;
uniform float uSheenStrength;`,
      )
      .replace(
        "#include <map_fragment>",
        `#include <map_fragment>
#ifdef USE_MAP
if (uSheenProgress >= 0.0 && uSheenStrength > 0.0 &&
    vMapUv.x >= uLogoBounds.x && vMapUv.x <= uLogoBounds.z &&
    vMapUv.y >= uLogoBounds.y && vMapUv.y <= uLogoBounds.w) {
  vec2 logoUv = (vMapUv - uLogoBounds.xy) / max(uLogoBounds.zw - uLogoBounds.xy, vec2(0.0001));
  // Restrict sheen strictly to the chromatic L mark silhouette (never lighting grid lines in the upper-right cutout).
  float lEnvelope = (logoUv.x <= 0.46 || logoUv.y <= 0.30) ? 1.0 : 0.0;
  float sampleChroma = max(sampledDiffuseColor.r, max(sampledDiffuseColor.g, sampledDiffuseColor.b))
    - min(sampledDiffuseColor.r, min(sampledDiffuseColor.g, sampledDiffuseColor.b));
  float bedChroma = max(uBedInnerColor.r, max(uBedInnerColor.g, uBedInnerColor.b))
    - min(uBedInnerColor.r, min(uBedInnerColor.g, uBedInnerColor.b));
  float chromaDelta = max(0.0, sampleChroma - bedChroma);
  float inkMask = lEnvelope * smoothstep(0.025, 0.09, chromaDelta);
  float diag = logoUv.x * 0.72 + (1.0 - logoUv.y) * 0.28;
  float sweepCenter = mix(-0.32, 1.32, uSheenProgress);
  float band = exp(-pow((diag - sweepCenter) / 0.19, 2.0));
  float edgeEnvelope = sin(clamp(uSheenProgress, 0.0, 1.0) * 3.14159265);
  float sheenLift = band * edgeEnvelope * inkMask * uSheenStrength;
  diffuseColor.rgb = mix(diffuseColor.rgb, vec3(1.0), sheenLift);
}
#endif`,
      );
  };
  return uniforms;
}

/** The underside and rim have no artwork, even when viewed from below. */
export function createBedPlatformMesh(geometry: THREE.BufferGeometry) {
  const surface = new THREE.MeshStandardMaterial({
    roughness: 0.68,
    metalness: 0.12,
    side: THREE.FrontSide,
  });
  attachBedSilkscreenSheen(surface);
  const body = new THREE.MeshStandardMaterial({
    roughness: 0.68,
    metalness: 0.12,
    side: THREE.DoubleSide,
  });
  return new THREE.Mesh(geometry, [surface, body]);
}

export interface BedPreviewCameraPose {
  position: readonly [number, number, number];
  target: readonly [number, number, number];
  fitDistance: number;
}

interface NativeBedGeometryLoader {
  load: (
    url: string,
    onLoad: (geometry: THREE.BufferGeometry) => void,
    onProgress?: (event: ProgressEvent<EventTarget>) => void,
    onError?: (error: unknown) => void,
  ) => void;
  parse: (bytes: ArrayBuffer) => THREE.BufferGeometry;
}

interface LoadNativeBedGeometrySourceOptions {
  desktopModelReader?: (
    deviceProfileId: string,
  ) => Promise<ArrayBuffer | Uint8Array | null>;
  deviceProfileId: string;
  loader: NativeBedGeometryLoader;
  modelUrl: string;
}

function copyToArrayBuffer(bytes: ArrayBuffer | Uint8Array): ArrayBuffer {
  if (bytes instanceof ArrayBuffer) return bytes;
  const copy = new Uint8Array(bytes.byteLength);
  copy.set(bytes);
  return copy.buffer;
}

/** Load STL geometry through the guarded desktop bridge or the browser URL. */
export async function loadNativeBedGeometrySource({
  desktopModelReader,
  deviceProfileId,
  loader,
  modelUrl,
}: LoadNativeBedGeometrySourceOptions): Promise<THREE.BufferGeometry | null> {
  if (desktopModelReader) {
    const bytes = await desktopModelReader(deviceProfileId);
    return bytes ? loader.parse(copyToArrayBuffer(bytes)) : null;
  }
  return new Promise((resolve, reject) => {
    loader.load(modelUrl, resolve, undefined, reject);
  });
}

/** Frame an empty plate from a restrained oblique angle that reveals its rim. */
export function computeBedPreviewCameraPose(
  widthMm: number,
  heightMm: number,
  fovDeg: number,
): BedPreviewCameraPose {
  const radius = (Math.hypot(widthMm, heightMm) / 2) * 1.04;
  const halfFovRadians = (fovDeg * Math.PI) / 360;
  const fitDistance = (radius / Math.sin(halfFovRadians)) * 1.2;
  return {
    position: [0, -fitDistance * 0.42, fitDistance * 0.91],
    target: [0, 0, 0],
    fitDistance,
  };
}

/** Create an irregular plate outline with a rear locator tab. */
function createIrregularBedShape(
  widthMm: number,
  heightMm: number,
  radius: number = BED_OUTER_RADIUS_MM,
): THREE.Shape {
  const halfWidth = widthMm / 2;
  const halfHeight = heightMm / 2;
  const cornerRadius = Math.min(radius, halfWidth, halfHeight);
  const halfTabWidth = Math.min(28, widthMm * 0.14);
  const tabDepth = Math.min(11, heightMm * 0.06);

  const shape = new THREE.Shape();
  shape.moveTo(-halfWidth + cornerRadius, -halfHeight);
  shape.lineTo(halfWidth - cornerRadius, -halfHeight);
  shape.quadraticCurveTo(
    halfWidth,
    -halfHeight,
    halfWidth,
    -halfHeight + cornerRadius,
  );
  shape.lineTo(halfWidth, halfHeight - cornerRadius);
  shape.quadraticCurveTo(
    halfWidth,
    halfHeight,
    halfWidth - cornerRadius,
    halfHeight,
  );
  shape.lineTo(halfTabWidth, halfHeight);
  shape.lineTo(halfTabWidth, halfHeight + tabDepth - 2);
  shape.quadraticCurveTo(
    halfTabWidth,
    halfHeight + tabDepth,
    halfTabWidth - 2,
    halfHeight + tabDepth,
  );
  shape.lineTo(-halfTabWidth + 2, halfHeight + tabDepth);
  shape.quadraticCurveTo(
    -halfTabWidth,
    halfHeight + tabDepth,
    -halfTabWidth,
    halfHeight + tabDepth - 2,
  );
  shape.lineTo(-halfTabWidth, halfHeight);
  shape.lineTo(-halfWidth + cornerRadius, halfHeight);
  shape.quadraticCurveTo(
    -halfWidth,
    halfHeight,
    -halfWidth,
    halfHeight - cornerRadius,
  );
  shape.lineTo(-halfWidth, -halfHeight + cornerRadius);
  shape.quadraticCurveTo(
    -halfWidth,
    -halfHeight,
    -halfWidth + cornerRadius,
    -halfHeight,
  );

  return shape;
}

function centerGeometryAndMapTopUv(
  geometry: THREE.BufferGeometry,
  printableWidthMm: number,
  printableHeightMm: number,
): THREE.BufferGeometry {
  geometry.computeBoundingBox();
  let bounds = geometry.boundingBox;
  if (!bounds) return geometry;

  const size = new THREE.Vector3();
  bounds.getSize(size);
  if (size.x <= 0 || size.y <= 0) return geometry;

  const resolvePrintableCenter = (
    minimum: number,
    maximum: number,
    printableSize: number,
  ): number => {
    const halfSize = printableSize / 2;
    const tolerance = Math.max(0.5, printableSize * 0.01);
    const contains = (start: number, end: number) =>
      minimum <= start + tolerance && maximum >= end - tolerance;
    const containsCenteredArea = contains(-halfSize, halfSize);
    const containsPositiveArea = contains(0, printableSize);
    if (containsCenteredArea !== containsPositiveArea) {
      return containsCenteredArea ? 0 : halfSize;
    }
    return (minimum + maximum) / 2;
  };
  const printableCenterX = resolvePrintableCenter(
    bounds.min.x,
    bounds.max.x,
    printableWidthMm,
  );
  const printableCenterY = resolvePrintableCenter(
    bounds.min.y,
    bounds.max.y,
    printableHeightMm,
  );
  geometry.translate(
    -printableCenterX,
    -printableCenterY,
    -bounds.max.z,
  );
  geometry.computeBoundingBox();
  bounds = geometry.boundingBox;
  if (!bounds) return geometry;

  const position = geometry.getAttribute("position");
  const uv = new Float32Array(position.count * 2);
  const width = Math.max(Number.EPSILON, printableWidthMm);
  const height = Math.max(Number.EPSILON, printableHeightMm);
  for (let index = 0; index < position.count; index += 1) {
    uv[index * 2] = position.getX(index) / width + 0.5;
    uv[index * 2 + 1] = position.getY(index) / height + 0.5;
  }
  geometry.setAttribute("uv", new THREE.BufferAttribute(uv, 2));
  geometry.computeVertexNormals();
  groupBedFacesByMaterial(geometry);
  return geometry;
}

/** Prepare a native slicer STL for Lumina's centered, top-facing scene. */
export function prepareNativeBedGeometry(
  source: THREE.BufferGeometry,
  printableWidthMm: number,
  printableHeightMm: number,
): THREE.BufferGeometry {
  const geometry = source.clone();
  geometry.computeBoundingBox();
  const initialBounds = geometry.boundingBox;
  if (!initialBounds) return geometry;

  const initialSize = new THREE.Vector3();
  initialBounds.getSize(initialSize);
  if (initialSize.x < initialSize.y && initialSize.x < initialSize.z) {
    geometry.rotateY(Math.PI / 2);
  } else if (initialSize.y < initialSize.x && initialSize.y < initialSize.z) {
    geometry.rotateX(Math.PI / 2);
  }

  geometry.computeBoundingBox();
  const orientedBounds = geometry.boundingBox;
  if (!orientedBounds) return geometry;
  const orientedSize = new THREE.Vector3();
  orientedBounds.getSize(orientedSize);
  if (
    orientedSize.z > Number.EPSILON &&
    orientedSize.z < MIN_VISIBLE_BED_THICKNESS_MM
  ) {
    geometry.scale(1, 1, MIN_VISIBLE_BED_THICKNESS_MM / orientedSize.z);
  }

  return centerGeometryAndMapTopUv(
    geometry,
    printableWidthMm,
    printableHeightMm,
  );
}

/** Create a dimensional irregular fallback when a registry STL is unavailable. */
export function createFallbackBedGeometry(
  widthMm: number,
  heightMm: number,
): THREE.BufferGeometry {
  const body = createIrregularBedShape(widthMm, heightMm);
  const geometry = new THREE.ExtrudeGeometry(body, {
    depth: FALLBACK_BED_THICKNESS_MM,
    bevelEnabled: true,
    bevelSegments: 2,
    bevelSize: 0.55,
    bevelThickness: 0.35,
    curveSegments: 16,
    steps: 1,
  });
  return centerGeometryAndMapTopUv(geometry, widthMm, heightMm);
}
