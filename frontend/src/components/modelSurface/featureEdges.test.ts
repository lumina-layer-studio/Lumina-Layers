import * as THREE from "three";
import { describe, expect, it, vi } from "vitest";
import {
  DEFAULT_FEATURE_EDGE_THRESHOLD_DEG,
  HIGH_POLY_FEATURE_EDGE_THRESHOLD_DEG,
  HIGH_POLY_TRIANGLE_THRESHOLD,
  MAX_FEATURE_EDGE_TRIANGLES,
  countGeometryTriangles,
  createModelFeatureEdgesGeometry,
  createObjectFeatureEdgesGroup,
  disposeFeatureEdgesGroup,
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

  it("uses the OBJ total for the edge limit and disposes only the generated geometry", () => {
    const root = new THREE.Group();
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(), new THREE.MeshBasicMaterial());
    root.add(mesh);
    const material = new THREE.LineBasicMaterial();
    const disposeMaterial = vi.spyOn(material, "dispose");
    expect(createObjectFeatureEdgesGroup(root, material, MAX_FEATURE_EDGE_TRIANGLES + 1)).toBeNull();

    const group = createObjectFeatureEdgesGroup(root, material, countGeometryTriangles(mesh.geometry));
    const edges = group!.children[0] as THREE.LineSegments;
    expect(edges.material).toBe(material);
    const disposeEdges = vi.spyOn(edges.geometry, "dispose");
    disposeFeatureEdgesGroup(group);
    expect(disposeEdges).toHaveBeenCalledTimes(1);
    expect(disposeMaterial).not.toHaveBeenCalled();
    mesh.geometry.dispose();
    mesh.material.dispose();
    material.dispose();
  });

  it("raises crease threshold for high-poly meshes and skips extreme triangle counts", () => {
    expect(resolveFeatureEdgeThresholdDeg(5_000)).toBe(DEFAULT_FEATURE_EDGE_THRESHOLD_DEG);
    expect(resolveFeatureEdgeThresholdDeg(HIGH_POLY_TRIANGLE_THRESHOLD + 1)).toBe(
      HIGH_POLY_FEATURE_EDGE_THRESHOLD_DEG,
    );
    expect(resolveFeatureEdgeThresholdDeg(MAX_FEATURE_EDGE_TRIANGLES + 1)).toBeNull();
    expect(resolveFeatureEdgeThresholdDeg(0)).toBeNull();
  });

  it("skips the 22.5° seams between cylinder segments at the default threshold", () => {
    expect(DEFAULT_FEATURE_EDGE_THRESHOLD_DEG).toBe(27);
    const cylinder = new THREE.CylinderGeometry(8, 8, 12, 16);
    const cylinderEdges = createModelFeatureEdgesGeometry(cylinder);
    expect(cylinderEdges).not.toBeNull();
    const cylinderEdgeCount = cylinderEdges!.getAttribute("position").count;
    const denseCylinderEdges = createModelFeatureEdgesGeometry(cylinder, 22);
    expect(denseCylinderEdges).not.toBeNull();
    expect(cylinderEdgeCount).toBe(2 * 16 * 2);
    expect(denseCylinderEdges!.getAttribute("position").count).toBe(3 * 16 * 2);
    cylinderEdges!.dispose();
    denseCylinderEdges!.dispose();
    cylinder.dispose();
  });
});
