# Exhaustive cache and MITM numerical baselines

These NPZ files were produced by unmodified commit `be7544e33` with the
synthetic `SMALL_PALETTE` / `MEDIUM_PALETTE` in `test_material_cache_unit.py`.
They contain no user files or metadata. They freeze the previous result, so
changing the implementation cannot silently change the test oracle.

- `legacy-M-N-grid.npz`: bucketed build, first M materials, N layers, 0.08 mm,
  white substrate, specified grid. All seven output arrays including uniform
  recipes are retained, in original order and dtype.
- `mitm-cutoff.npz`: 129 targets from `default_rng(85).integers(0, 256,
  (129, 3), dtype=uint8)`, SMALL_PALETTE, six layers, 0.08 mm, white substrate.
  Includes targets, matched RGB, recipes and CIE76 delta. Cutoffs 0 and 0.5
  cover strict enumeration and the saturated-top branch.

The regression tests compare every element and dtype, and force smaller
execution blocks. The separate memory tests reject oversized enumeration
before any affine table is built and check actual broadcast allocations.
