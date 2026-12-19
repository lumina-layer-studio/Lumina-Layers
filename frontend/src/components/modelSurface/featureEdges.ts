import * as THREE from "three";

export const DEFAULT_FEATURE_EDGE_THRESHOLD_DEG = 22;
export const HIGH_POLY_TRIANGLE_THRESHOLD = 120_000;
export const HIGH_POLY_FEATURE_EDGE_THRESHOLD_DEG = 32;
export const MAX_FEATURE_EDGE_TRIANGLES = 350_000;

export function countGeometryTriangles(geometry: THREE.BufferGeometry): number {
  const index = geometry.getIndex();
  if (index) {
    return Math.floor(index.count / 3);
  }
  const position = geometry.getAttribute("position");
  return position ? Math.floor(position.count / 3) : 0;
}

export function countObjectTriangles(root: THREE.Object3D): number {
  let totalTriangles = 0;
  root.traverse((child) => {
    if (child instanceof THREE.Mesh && child.geometry instanceof THREE.BufferGeometry) {
      totalTriangles += countGeometryTriangles(child.geometry);
    }
  });
  return totalTriangles;
}

export function resolveFeatureEdgeThresholdDeg(
  triangleCount: number,
  requestedThresholdDeg = DEFAULT_FEATURE_EDGE_THRESHOLD_DEG,
): number | null {
  if (!Number.isFinite(triangleCount) || triangleCount <= 0) {
    return null;
  }
  if (triangleCount > MAX_FEATURE_EDGE_TRIANGLES) {
    return null;
  }
  if (triangleCount > HIGH_POLY_TRIANGLE_THRESHOLD) {
    return Math.max(requestedThresholdDeg, HIGH_POLY_FEATURE_EDGE_THRESHOLD_DEG);
  }
  return requestedThresholdDeg;
}

/**
 * Build adaptive CAD-style crease/feature edges for a triangle mesh geometry.
 * High-poly meshes automatically raise the crease threshold or skip extraction
 * to keep viewport interaction smooth and free of dense wireframe clutter.
 */
export function createModelFeatureEdgesGeometry(
  geometry: THREE.BufferGeometry,
  requestedThresholdDeg = DEFAULT_FEATURE_EDGE_THRESHOLD_DEG,
): THREE.EdgesGeometry | null {
  const triangleCount = countGeometryTriangles(geometry);
  const thresholdDeg = resolveFeatureEdgeThresholdDeg(triangleCount, requestedThresholdDeg);
  if (thresholdDeg === null) {
    return null;
  }
  const edges = new THREE.EdgesGeometry(geometry, thresholdDeg);
  const position = edges.getAttribute("position");
  if (!position || position.count === 0) {
    edges.dispose();
    return null;
  }
  return edges;
}

/**
 * Build a Group of non-raycastable LineSegments for every mesh inside a loaded
 * OBJ Object3D hierarchy.
 */
export function createObjectFeatureEdgesGroup(
  root: THREE.Object3D,
  material: THREE.LineBasicMaterial,
  requestedThresholdDeg = DEFAULT_FEATURE_EDGE_THRESHOLD_DEG,
): THREE.Group | null {
  root.updateMatrixWorld(true);
  const inverseRootMatrix = new THREE.Matrix4().copy(root.matrixWorld).invert();
  let totalTriangles = 0;
  root.traverse((child) => {
    if (child instanceof THREE.Mesh && child.geometry instanceof THREE.BufferGeometry) {
      totalTriangles += countGeometryTriangles(child.geometry);
    }
  });
  const effectiveThreshold = resolveFeatureEdgeThresholdDeg(
    totalTriangles,
    requestedThresholdDeg,
  );
  if (effectiveThreshold === null) {
    return null;
  }

  const group = new THREE.Group();
  group.name = "model-surface-feature-edges-group";
  root.traverse((child) => {
    if (!(child instanceof THREE.Mesh) || !(child.geometry instanceof THREE.BufferGeometry)) {
      return;
    }
    const edgesGeometry = createModelFeatureEdgesGeometry(child.geometry, effectiveThreshold);
    if (!edgesGeometry) {
      return;
    }
    const lineSegments = new THREE.LineSegments(edgesGeometry, material);
    lineSegments.name = "model-surface-feature-edges";
    lineSegments.raycast = () => undefined;
    lineSegments.renderOrder = 2;
    const relativeMatrix = new THREE.Matrix4().multiplyMatrices(
      inverseRootMatrix,
      child.matrixWorld,
    );
    lineSegments.applyMatrix4(relativeMatrix);
    group.add(lineSegments);
  });

  if (group.children.length === 0) {
    return null;
  }
  return group;
}

export function disposeFeatureEdgesGroup(group: THREE.Group | null): void {
  if (!group) {
    return;
  }
  group.traverse((child) => {
    if (child instanceof THREE.LineSegments) {
      child.geometry.dispose();
    }
  });
}
