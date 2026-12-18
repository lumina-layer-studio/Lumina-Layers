import * as THREE from "three";
import { describe, expect, it } from "vitest";
import {
  DEFAULT_FEATURE_EDGE_THRESHOLD_DEG,
  HIGH_POLY_FEATURE_EDGE_THRESHOLD_DEG,
  HIGH_POLY_TRIANGLE_THRESHOLD,
  MAX_FEATURE_EDGE_TRIANGLES,
  countGeometryTriangles,
  createModelFeatureEdgesGeometry,
  resolveFeatureEdgeThresholdDeg,
} from "./featureEdges";

describe("featureEdges", () => {
  it("extracts crisp crease edges for a box without internal face diagonals", () => {
    const box = new THREE.BoxGeometry(20, 10, 4);
    expect(countGeometryTriangles(box)).toBe(12);

    const edges = createModelFeatureEdgesGeometry(box);
    expect(edges).not.toBeNull();
    // A box has 12 outer edges = 24 line vertices (no diagonal wireframe clutter).
    expect(edges!.getAttribute("position").count).toBe(24);

    edges!.dispose();
    box.dispose();
  });

  it("raises crease threshold for high-poly meshes and skips extreme triangle counts", () => {
    expect(resolveFeatureEdgeThresholdDeg(5_000)).toBe(DEFAULT_FEATURE_EDGE_THRESHOLD_DEG);
    expect(resolveFeatureEdgeThresholdDeg(HIGH_POLY_TRIANGLE_THRESHOLD + 1)).toBe(
      HIGH_POLY_FEATURE_EDGE_THRESHOLD_DEG,
    );
    expect(resolveFeatureEdgeThresholdDeg(MAX_FEATURE_EDGE_TRIANGLES + 1)).toBeNull();
    expect(resolveFeatureEdgeThresholdDeg(0)).toBeNull();
  });
});
