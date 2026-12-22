# lumina-kernels

[**Lumina-Layers (Lumina Studio)**](https://github.com/lumina-layer-studio/Lumina-Layers)
uses this AGPL-3.0-only extension for layered surfaces and exhaustive material search.
Build with a C++20 compiler and `python -m pip install ./native/lumina-kernels` from the repository root.

Inputs are C-contiguous CPU NumPy arrays. Keep them unchanged until the call returns.
The kernels release the GIL and leave parallel scheduling to the caller.

- `merge_boolean_rectangles(mask)` covers a boolean plane in row-major greedy order.
- `mesh_components(mask, origins, height, normalize)` takes a six-connected boolean Z/Y/X
  component and int64 XYZ origins. It returns float32 vertices, uint32 triangles, half-open
  vertex/face ranges, per-template counts (exposed faces, patches, subdivided contacts)
  and exact doubled coordinates needing a float32 collision audit.
- `search_exact(targets, candidates, counts, reachable, minimum, maximum)` accepts
  float64 Lab rows, int16 layer counts and a boolean fixed-maximum mask. It returns
  stable catalog indices, cumulative ΔE00 and the independent fixed-maximum baseline.
