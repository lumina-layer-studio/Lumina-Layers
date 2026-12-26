"""Shared physical material-pool selection core.

The pool size ``k`` is independent from the printed layer count. Adapters own
recipe semantics. The built-in planar adapter evaluates real Beer--Lambert
parameters rather than preview RGB values.
"""
from __future__ import annotations
from collections.abc import Callable, Sequence
from copy import copy
from dataclasses import dataclass
from itertools import combinations
from math import comb
from numbers import Integral
from typing import Any, Literal, Protocol
import json, re, time
from pathlib import Path
import numpy as np
from core.colorchecker.color_metrics import delta_e_2000, lab_to_linear_srgb, linear_srgb_to_lab
from core.material_color_solver import DEFAULT_LAYER_COUNT, DEFAULT_LAYER_HEIGHT_MM, MAX_LAYER_COUNT, MIN_LAYER_COUNT, MaterialParams, beer_lambert_layer, linear_to_srgb_uint8, rgb_to_lab
from core.single_stage.material_files import _resolve_picker_material_type

MAX_POOL_SIZE, MAX_SLOTS, MAX_OPTIONS = 10_000, 64, 10
TARGET_COLOR_LIMIT, EXHAUSTIVE_COMBINATIONS = 64, 5_000
DistanceFn = Callable[[np.ndarray, np.ndarray], np.ndarray]
ColorPins = np.ndarray | Sequence[tuple[float, float, float]]

class PoolValidationError(ValueError):
    """Rejected request with a stable machine-readable reason."""
    def __init__(self, code: str, message: str, **details: object) -> None:
        super().__init__(message)
        self.code, self.details = code, details

@dataclass(frozen=True)
class MaterialPhysical: family: str; material_type: str; compatibility_group: str; nozzle_range_c: tuple[float, float] | None = None; bed_range_c: tuple[float, float] | None = None

@dataclass(frozen=True)
class MaterialRecord: id: str; params: MaterialParams; brand: str = ""; color_group: str = ""; physical: MaterialPhysical = MaterialPhysical("unknown", "unknown", "unknown"); series: str = ""; hue_bucket: str = ""

@dataclass(frozen=True)
class PoolRequest:
    k: int; locked: tuple[str, ...] = (); excluded: tuple[str, ...] = (); brands: frozenset[str] = frozenset(); series: frozenset[str] = frozenset()
    families: frozenset[str] = frozenset(); color_groups: frozenset[str] = frozenset(); hue_buckets: frozenset[str] = frozenset()
    owned: tuple[str, ...] = (); owned_only: bool = False; must_include: tuple[str, ...] = (); allow_mixed_families: bool = False

@dataclass(frozen=True)
class TargetEvidence:
    lab: np.ndarray; weight: np.ndarray; regions: tuple[str, ...] = (); source_count: int = 0
    def __post_init__(self) -> None:
        lab, weight = np.asarray(self.lab, float), np.asarray(self.weight, float)
        if lab.ndim != 2 or lab.shape[1] != 3 or not len(lab): raise ValueError("TargetEvidence.lab must have shape (N, 3)")
        if weight.shape != (len(lab),) or not np.isfinite(lab).all() or not np.isfinite(weight).all(): raise ValueError("TargetEvidence.weight must contain one finite value per sample")
        if np.any(weight < 0) or not np.any(weight > 0): raise ValueError("TargetEvidence.weight must be nonnegative with positive mass")
        object.__setattr__(self, "lab", lab); object.__setattr__(self, "weight", weight / weight.sum())
        if not self.regions: object.__setattr__(self, "regions", tuple("all" for _ in lab))
        if len(self.regions) != len(lab): raise ValueError("TargetEvidence.regions must match lab samples")
        if not self.source_count: object.__setattr__(self, "source_count", len(lab))

@dataclass(frozen=True)
class SearchBudget: candidate_cap: int = 96; beam_width: int = 12; finalist_count: int = 16; max_ms: int = 2500

@dataclass(frozen=True)
class PaletteScore: objective: float; mean_de00: float; p95_de00: float; coverage_lt3: float; coverage_lt5: float; region_mean_de00: dict[str, float]

@dataclass(frozen=True)
class MaterialImpact: material_id: str; mean_de00_increase: float | None; worst_region: str | None; representative_samples: tuple[tuple[tuple[int, int, int], float], ...]

@dataclass(frozen=True)
class MissingSpoolRecommendation:
    """A concrete purchase candidate scored against the current inventory."""
    added_materials: tuple[str, ...]; mean_delta_e00_drop: float; p95_delta_e00_drop: float; resulting_mean_delta_e00: float; resulting_p95_delta_e00: float

@dataclass(frozen=True)
class MissingSpoolPlan: baseline_materials: tuple[str, ...]; baseline: TargetMetrics; recommendations: tuple[MissingSpoolRecommendation, ...]

class PoolModeAdapter(Protocol):
    name: str
    def prepare(self, materials: Sequence[MaterialRecord], target: TargetEvidence, budget: SearchBudget) -> object: ...
    def score(self, prepared: object, material_ids: tuple[str, ...]) -> PaletteScore: ...
    def lower_bound(self, prepared: object, partial_ids: tuple[str, ...], remaining_ids: Sequence[str], slots_left: int) -> float: ...
    def finalize(self, prepared: object, material_ids: tuple[str, ...]) -> object: ...


_MATERIAL_FAMILY_PATTERNS = (
    ("PETG", re.compile(r"(?<![A-Z0-9])PETG(?:HF|CF|GF|PRO|LITE|MATTE|\+|(?![A-Z0-9]))")),
    ("PCTG", re.compile(r"(?<![A-Z0-9])PCTG(?![A-Z0-9])")),
    ("ABS", re.compile(r"(?<![A-Z0-9])ABS(?:GF|CF|\+|(?![A-Z0-9]))")),
    ("ASA", re.compile(r"(?<![A-Z0-9])ASA(?:CF|GF|(?![A-Z0-9]))")),
    ("TPU", re.compile(r"(?<![A-Z0-9])TPU(?:[0-9]{2}A|HF|(?![A-Z0-9]))")),
    ("PC", re.compile(r"(?<![A-Z0-9])PC(?![A-Z0-9])")),
    ("PA", re.compile(r"(?<![A-Z0-9])PA(?:6|12|HT|CF|GF|(?![A-Z0-9]))")),
    ("PET", re.compile(r"(?<![A-Z0-9])PET(?![A-Z0-9])")),
    ("PLA", re.compile(r"(?<![A-Z0-9])PLA(?:HF|CF|GF|PRO|LITE|MATTE|SILK|BASIC|\+|(?![A-Z0-9]))")),
)


def _infer_material_family(archive: dict[str, Any], material_name: str, path: Path) -> str:
    """Resolve a polymer family from metadata, then material and directory names."""
    kind, source = _resolve_picker_material_type(
        archive, material_name=material_name, relative_directory_name=path.as_posix(),
    )
    explicit = kind if source == "archive" else str(archive.get("family") or "").strip().upper()
    text = explicit or kind or f"{material_name} {path.as_posix()}".upper()
    return next((token for token, pattern in _MATERIAL_FAMILY_PATTERNS if pattern.search(text)), explicit or "PLA")


def _hue_labels(E: np.ndarray) -> tuple[str, ...]:
    _, a, b = linear_srgb_to_lab(E)
    if np.hypot(a, b) <= 12:
        return "neutral", "grayscale", "warm", "cool"
    hue = np.degrees(np.arctan2(b, a)) % 360
    sector = np.searchsorted((45, 75, 115, 175, 235, 295, 330), hue, side="right")
    name = ("red", "orange", "yellow", "green", "cyan", "blue", "purple", "red")[sector]
    return name, "cool" if 115 < hue < 330 else "warm"


def load_measured_material_library(root: str | Path) -> tuple[MaterialRecord, ...]:
    """Load every valid measured ``stage_A_parameters.json`` below *root*.

    The loader deliberately accepts only profiles with finite three-channel
    ``E``, ``k`` and white/black substrate values.  It keeps the on-disk
    relative directory as the stable id and reads optional brand/family
    metadata from the adjacent ``material.json`` archive.
    """
    root_path = Path(root)
    records: list[MaterialRecord] = []
    used: set[str] = set()
    for params_path in sorted(root_path.rglob("stage_A_parameters.json")):
        try:
            payload = json.loads(params_path.read_text(encoding="utf-8"))
            channels = payload.get("parameters", {}).get("channels", [])
            if not channels: continue
            channel = channels[0]
            E, K = np.asarray(channel.get("E"), dtype=float), np.asarray(channel.get("k"), dtype=float)
            substrates = payload.get("fitted_substrates", {})
            white = np.asarray((substrates.get("white") or {}).get("C0"), dtype=float)
            black = np.asarray((substrates.get("black") or {}).get("C0"), dtype=float)
            if any(v.shape != (3,) for v in (E, K, white, black)) or not all(np.isfinite(v).all() for v in (E, K, white, black)) or np.any(K <= 0):
                continue
            archive_path = params_path.with_name("material.json")
            archive = json.loads(archive_path.read_text(encoding="utf-8")) if archive_path.exists() else {}
            rel = params_path.parent.relative_to(root_path).as_posix()
            ident = rel or params_path.parent.name
            if ident in used: ident = f"{ident}::{params_path.parent.name}"
            used.add(ident)
            brand = str(archive.get("brand") or params_path.parent.parent.name)
            material_name = str(archive.get("material_name") or channel.get("color_name") or params_path.parent.name)
            family = _infer_material_family(archive, material_name, Path(rel))
            params = MaterialParams(material_name, ident, E, K, white, linear_to_srgb_uint8(np.clip(E, 0.0, 1.0)), family)
            records.append(MaterialRecord(ident, params, brand=brand, color_group=material_name, physical=MaterialPhysical(family, family, family), series=str(archive.get("series") or ""), hue_bucket=_hue_labels(E)[0]))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue
    return tuple(records)

# Legacy reporting contract.
@dataclass(frozen=True)
class TargetMetrics: mean_delta_e00: float; p95_delta_e00: float; coverage_lt3: float; coverage_lt5: float
@dataclass(frozen=True)
class BaselineComparison: mean_delta_e00_reduction: float; p95_delta_e00_reduction: float; coverage_lt3_gain: float; coverage_lt5_gain: float
@dataclass(frozen=True)
class TargetSwatch: rgb: tuple[int, int, int]; pixel_share: float; delta_e00_increase: float | None
@dataclass(frozen=True)
class SpoolContribution: material: str; mean_delta_e00_increase: float | None; largest_loss_group: str | None; representative_colors: tuple[TargetSwatch, ...]
@dataclass(frozen=True)
class ScoredPalette: materials: tuple[str, ...]; metrics: TargetMetrics
@dataclass(frozen=True)
class Baseline(ScoredPalette): source: Literal["pool_order", "requested"]; includes_locked_materials: bool
@dataclass(frozen=True)
class Recommendation(ScoredPalette): contributions: tuple[SpoolContribution, ...]; vs_baseline: BaselineComparison
@dataclass(frozen=True)
class PoolSelection:
    search_method: str; total_combinations: int; evaluated_combinations: int; source_color_count: int; target_color_count: int; baseline: Baseline; recommendations: tuple[Recommendation, ...]; evaluated_candidates: int = 0; budget_hit: bool = False
    plans: tuple[object, ...] = ()
    mode: str = "planar_multicolor"

@dataclass(frozen=True)
class _Targets: lab: np.ndarray; rgb: np.ndarray; weights: np.ndarray; source_color_count: int; regions: tuple[str, ...]


def _metrics(errors: np.ndarray, weights: np.ndarray) -> TargetMetrics:
    order = np.argsort(errors, kind="stable")
    cumulative = np.cumsum(weights[order])
    p95 = errors[order[np.searchsorted(cumulative, .95 * cumulative[-1])]]
    return TargetMetrics(float(weights @ errors), float(p95), float(weights[errors < 3].sum()), float(weights[errors < 5].sum()))


def _weighted_median_cut(lab: np.ndarray, weights: np.ndarray, limit: int) -> tuple[np.ndarray, np.ndarray]:
    """Keep all mass while reducing a colour cloud to perceptual representatives."""
    boxes: list[tuple[np.ndarray, np.ndarray]] = [(np.arange(len(lab)), weights)]
    while len(boxes) < limit:
        eligible = [i for i, (rows, _) in enumerate(boxes) if len(rows) > 1]
        if not eligible:
            break
        def spread(i: int) -> float:
            rows, mass = boxes[i]
            variance = np.average(np.square(lab[rows] - np.average(lab[rows], axis=0, weights=mass)), axis=0, weights=mass)
            return float(variance.max() * mass.sum())
        index = max(eligible, key=spread)
        rows, mass = boxes.pop(index)
        center = np.average(lab[rows], axis=0, weights=mass)
        axis = int(np.argmax(np.average(np.square(lab[rows] - center), axis=0, weights=mass)))
        order = rows[np.argsort(lab[rows, axis], kind="stable")]
        ordered_mass = weights[order]
        cut = max(1, min(len(order) - 1, int(np.searchsorted(np.cumsum(ordered_mass), ordered_mass.sum() / 2.0)) + 1))
        boxes.extend(((order[:cut], weights[order[:cut]]), (order[cut:], weights[order[cut:]])))
    centers = np.stack([np.average(lab[rows], axis=0, weights=mass) for rows, mass in boxes])
    mass = np.array([float(mass.sum()) for _, mass in boxes], dtype=float)
    return centers, mass


def _color_rows(values: np.ndarray, color_space: str) -> np.ndarray:
    if not np.issubdtype(values.dtype, np.number) or not np.isfinite(values).all():
        raise ValueError("target colors must be finite numbers")
    if color_space == "rgb":
        if values.min() < 0 or values.max() > 255 or (values != np.rint(values)).any():
            raise ValueError("target RGB values must be integers in [0, 255]")
        return values.astype(np.uint8)
    if color_space != "lab":
        raise ValueError("color_space must be rgb or lab")
    if ((values < (0, -128, -128)) | (values > (100, 127, 127))).any():
        raise ValueError("target Lab values require L in [0, 100] and a/b in [-128, 127]")
    return values.astype(float)


def _region_colors(rows: np.ndarray, weights: np.ndarray, color_space: str, pinned: bool) -> tuple[np.ndarray, np.ndarray]:
    if not pinned:
        if color_space == "rgb":
            codes = np.ravel_multi_index(rows.T, (256, 256, 256))
            unique, inverse = np.unique(codes, return_inverse=True)
            rows = np.column_stack(np.unravel_index(unique, (256, 256, 256))).astype(np.uint8)
        else:
            rows, inverse = np.unique(rows, axis=0, return_inverse=True)
        weights = np.bincount(inverse.ravel(), weights=weights)
    lab = rgb_to_lab(rows) if color_space == "rgb" else rows
    if pinned:
        return lab, weights
    if len(lab) > TARGET_COLOR_LIMIT:
        # Median-cut preserves dominant mass. Add explicit luminance and chroma
        # anchors before reducing so thin highlights and rare saturated pixels survive.
        base_lab, base_mass = _weighted_median_cut(lab, weights, max(48, TARGET_COLOR_LIMIT - 16))
        normalized = weights / weights.sum()
        lum_order = np.argsort(lab[:, 0], kind="stable")
        lum_cum = np.cumsum(normalized[lum_order])
        luminance = [int(lum_order[min(len(lab) - 1, int(np.searchsorted(lum_cum, q)))]) for q in (.01, .25, .5, .75, .99)]
        chroma = np.linalg.norm(lab[:, 1:], axis=1)
        rare_score = chroma * np.power(normalized / normalized.max(), 0.20) * np.where(normalized >= 2e-4, 1.0, 0.25)
        rare: list[int] = [int(np.argmax(rare_score))]
        for _ in range(7):
            d_min = np.min(np.linalg.norm(lab[:, None, :] - lab[rare][None, :, :], axis=2), axis=1)
            pick = int(np.argmax(rare_score * np.minimum(d_min / 25.0, 1.0)))
            if pick in rare:
                break
            rare.append(pick)
        keep = np.unique(np.r_[luminance, rare])
        anchors = lab[keep]
        anchor_mass = np.maximum(weights[keep], weights.sum() * 1e-4)
        lab = np.vstack((base_lab, anchors))
        weights = np.r_[base_mass, anchor_mass]
        if len(lab) > TARGET_COLOR_LIMIT:
            lab, weights = _weighted_median_cut(lab, weights, TARGET_COLOR_LIMIT)
    return lab, weights


def _quantize(target: np.ndarray, color_space: str, pixel_weights: np.ndarray | None,
              regions: Sequence[str] | None = None, color_pins: ColorPins | None = None,
              pin_weight: float = 0.15) -> _Targets:
    values = np.asarray(target)
    if values.ndim not in (2, 3) or values.shape[-1] != 3 or not values.size:
        raise ValueError("target must contain RGB or Lab triplets shaped (N, 3) or (H, W, 3)")
    rows = _color_rows(values.reshape(-1, 3), color_space)
    n = len(rows)
    weights = np.ones(n) if pixel_weights is None else np.asarray(pixel_weights, float).ravel()
    if len(weights) != n or not np.isfinite(weights).all() or np.any(weights < 0) or not np.any(weights > 0):
        raise ValueError("pixel_weights must be nonnegative with positive total weight")
    labels = np.asarray(regions) if regions is not None else None
    if labels is not None and (labels.shape != (n,) or not np.isin(labels, ("all", "sidewall", "top", "pin")).all()):
        raise ValueError("regions must give all, sidewall, top or pin for each target row")
    # Quantize independently so identical colors on different surfaces keep their physics and mass.
    colors, masses, tags = [], [], []
    for region in (("all",) if labels is None else dict.fromkeys(regions)):
        mask = weights > 0
        if labels is not None:
            mask &= labels == region
        if not mask.any():
            continue
        lab, mass = _region_colors(rows[mask], weights[mask], color_space, region == "pin")
        colors.append(lab)
        masses.append(mass * (weights[mask].sum() / mass.sum()))
        tags.extend([region] * len(lab))
    mass = np.concatenate(masses)
    mass /= mass.sum()
    if color_pins is not None and len(color_pins):
        pins = np.asarray(color_pins)
        if pins.ndim != 2 or pins.shape[1] != 3 or not 0 < pin_weight < 1:
            raise ValueError("color_pins must have shape (N, 3) and 0 < pin_weight < 1")
        pins = _color_rows(pins, color_space)
        colors.append(rgb_to_lab(pins) if color_space == "rgb" else pins)
        mass = np.r_[mass * (1 - pin_weight), np.full(len(pins), pin_weight / len(pins))]
        tags.extend(["pin"] * len(pins))
    lab = np.concatenate(colors)
    rgb = linear_to_srgb_uint8(lab_to_linear_srgb(lab))
    if color_space == "rgb" and color_pins is not None and len(color_pins):
        rgb[-len(color_pins):] = color_pins
    return _Targets(lab, rgb, mass, n, tuple(tags))


def _as_record(material: MaterialRecord | MaterialParams) -> MaterialRecord:
    if isinstance(material, MaterialRecord): return material
    family = _infer_material_family({"material_type": material.material_type}, material.name,
                                    Path(material.directory_name)) if material.material_type else "unknown"
    return MaterialRecord(material.directory_name, material, physical=MaterialPhysical(family, family, family))

def validate_pool_request(records: Sequence[MaterialRecord], request: PoolRequest) -> tuple[list[MaterialRecord], str | None]:
    if isinstance(request.k, bool) or not isinstance(request.k, Integral) or not 1 <= request.k <= MAX_SLOTS:
        raise ValueError(f"k must be an integer in [1, {MAX_SLOTS}]")
    if len(records) > MAX_POOL_SIZE: raise ValueError(f"pool exceeds supported size {MAX_POOL_SIZE}")
    by_id = {m.id: m for m in records}
    if len(by_id) != len(records): raise ValueError("material ids must be unique")
    required = tuple(dict.fromkeys((*request.locked, *request.must_include)))
    if not set(required).issubset(by_id): raise ValueError("locked or must_include contains an unknown material id")
    if not set(request.excluded).issubset(by_id): raise ValueError("excluded contains an unknown material id")
    if len(set(request.locked)) != len(request.locked) or len(set(request.excluded)) != len(request.excluded): raise ValueError("locked and excluded material ids must be distinct")
    if len(set(request.must_include)) != len(request.must_include): raise ValueError("must_include material ids must be distinct")
    if len(required) > request.k: raise ValueError("locked material count cannot exceed k")
    overlap = set(required) & set(request.excluded)
    if overlap: raise PoolValidationError("locked_excluded_conflict", f"locked and excluded conflict: {sorted(overlap)}", materials=sorted(overlap))
    eligible = [m for m in records if m.id not in request.excluded]
    if request.owned_only:
        owned = set(request.owned)
        eligible = [m for m in eligible if m.id in owned or m.id in required]
    for field, allowed in (("brand", request.brands), ("series", request.series), ("color_group", request.color_groups)):
        if allowed: eligible = [m for m in eligible if getattr(m, field) in allowed]
    if request.families: eligible = [m for m in eligible if m.physical.family in request.families]
    if request.hue_buckets:
        eligible = [m for m in eligible if m.hue_bucket in request.hue_buckets
                    or not request.hue_buckets.isdisjoint(_hue_labels(m.params.E))]
    missing = set(required) - {m.id for m in eligible}
    if missing: raise PoolValidationError("locked_filtered_out", f"locked material filtered out: {sorted(missing)}", materials=sorted(missing))
    if request.k > len(eligible): raise ValueError(f"k={request.k} exceeds eligible material count {len(eligible)}")
    locked_groups = {m.physical.compatibility_group for m in eligible if m.id in required}
    if request.allow_mixed_families: return eligible, None
    if len(locked_groups) > 1: raise PoolValidationError("incompatible_materials", "locked materials belong to incompatible material groups", groups=sorted(locked_groups))
    if locked_groups:
        group = next(iter(locked_groups))
        eligible = [m for m in eligible if m.physical.compatibility_group == group]
        if request.k > len(eligible): raise ValueError(f"k={request.k} exceeds compatible eligible material count {len(eligible)}")
        return eligible, group
    groups = {m.physical.compatibility_group for m in eligible}
    return eligible, next(iter(groups), None) if len(groups) == 1 else None


def _optical_signatures(materials: Sequence[MaterialRecord], layer_height_mm: float) -> np.ndarray:
    """Six measured optical responses per spool, independent of display gamut."""
    if not materials:
        return np.empty((0, 6, 3))
    layers = np.array([1., 2., 4.])[:, None, None]
    E, K = np.stack([m.params.E for m in materials]), np.stack([m.params.k for m in materials])
    rgb = np.concatenate([beer_lambert_layer(base, E, K, layer_height_mm * layers) for base in (1., 0.)])
    return linear_srgb_to_lab(rgb).transpose(1, 0, 2)


def _signature_distances(left: np.ndarray, right: np.ndarray) -> np.ndarray:
    diff = left[:, None] - right[None, :]
    dist = np.sqrt(np.sum(diff ** 2, axis=(2, 3)) / 6)
    i, j = np.where(dist < 15)
    dist[i, j] = delta_e_2000(left[i], right[j]).mean(axis=1)
    return dist


def _distances(p: dict[str, Any], rows: Sequence[int], cols: Sequence[int], key: str = "sig_dist") -> np.ndarray:
    # Large libraries only need the selected submatrix, never N² pairs.
    if p[key] is not None:
        return p[key][np.ix_(rows, cols)]
    sig = p["sig_lab"]
    dist = _signature_distances(sig[rows], sig[cols])
    if key == "relief_dist":
        bulk = p["bulk_lab"]
        dist = np.minimum(dist, delta_e_2000(bulk[rows, None], bulk[None, cols]))
    return dist


def _duplicate_penalty(indices: Sequence[int], p: dict[str, Any], errors: np.ndarray, p95_de00: float, key: str = "sig_dist") -> float:
    """Penalize optically near-duplicate spools while unserved target clusters remain."""
    if len(indices) < 2:
        return 0.0
    tail_max = float(np.max(errors)) if len(errors) else 0.0
    unserved = min(1.0, max(0.0, (tail_max - 6.0) / 8.0) + max(0.0, (p95_de00 - 4.0) / 6.0))
    if unserved <= 0.0:
        return 0.0
    sub = _distances(p, indices, indices, key)
    np.fill_diagonal(sub, np.inf)
    if key == "relief_dist":
        if p.get("locked_indices"):
            fixed = np.isin(indices, p["locked_indices"])
            sub[fixed[:, None] & fixed] = np.inf
        # Dark neutral washes can differ appreciably in bulk L*. Saturated
        # inks with the same hue can also compete for the same glaze.
        shadows = p["shadows"][list(indices)]
        hue = p["strong_hue"][list(indices)]
        twins = (sub < 5.5) | (shadows[:, None] & shadows) | ((hue @ hue.T > .98) & (sub < 12))
        pairs = np.count_nonzero(np.triu(twins & np.isfinite(sub), 1))
        if pairs:
            return 30.0 * unserved * pairs
    nn = np.min(sub, axis=1)
    near = nn[nn < 10.5]
    if not len(near):
        return 0.0
    pen = float(np.sum(((10.5 - near) / 10.5) ** 2))
    twins = near[near < 4.5]
    if len(twins):
        pen += float(np.sum(1.5 * (4.5 - twins) / 4.5))
    return unserved * 2.2 * pen


def _palette_score(p: dict[str, Any], ids: tuple[str, ...], errors: np.ndarray, extra_obj: float = 0.0, dist_key: str = "sig_dist") -> PaletteScore:
    target: TargetEvidence = p["target"]
    m = _metrics(errors, target.weight)
    regions = {
        r: float(target.weight[np.asarray(target.regions) == r] @ errors[np.asarray(target.regions) == r] / target.weight[np.asarray(target.regions) == r].sum())
        for r in dict.fromkeys(target.regions)
    }
    indices = [p["index"][ident] for ident in ids]
    dup = _duplicate_penalty(indices, p, errors, m.p95_delta_e00, dist_key)
    obj = m.mean_delta_e00 + 0.08 * m.p95_delta_e00 + 0.025 * float(np.max(errors)) + dup + extra_obj
    return PaletteScore(obj, m.mean_delta_e00, m.p95_delta_e00, m.coverage_lt3, m.coverage_lt5, regions)


class PlanarStackAdapter:
    name = "planar_stack"
    def __init__(
        self, layer_count: int = DEFAULT_LAYER_COUNT, layer_height_mm: float = DEFAULT_LAYER_HEIGHT_MM, *,
        coating_material: MaterialRecord | MaterialParams | None = None, coating_thickness_mm: float = 0.08,
        fixed_backing_material: MaterialRecord | MaterialParams | None = None,
        fixed_backing_linear_rgb: tuple[float, float, float] | None = None, distance_fn: DistanceFn | None = None,
    ) -> None:
        if not isinstance(layer_count, Integral) or not MIN_LAYER_COUNT <= layer_count <= MAX_LAYER_COUNT:
            raise ValueError(f"layer_count must be an integer in [{MIN_LAYER_COUNT}, {MAX_LAYER_COUNT}]")
        if not np.isfinite(layer_height_mm) or layer_height_mm <= 0:
            raise ValueError("layer_height_mm must be positive and finite")
        if not np.isfinite(coating_thickness_mm) or coating_thickness_mm <= 0:
            raise ValueError("coating_thickness_mm must be positive and finite")
        if fixed_backing_material is not None and fixed_backing_linear_rgb is not None:
            raise ValueError("provide only one fixed backing")
        self.layer_count, self.layer_height_mm = int(layer_count), float(layer_height_mm)
        self.distance_fn = delta_e_2000 if distance_fn is None else distance_fn
        self.coating = _as_record(coating_material) if coating_material is not None else None
        self.coating_thickness_mm = coating_thickness_mm
        backing = _as_record(fixed_backing_material) if fixed_backing_material is not None else None
        self.backing_id = backing.id if backing else None
        rgb = backing.params.E if backing else fixed_backing_linear_rgb
        self.backing = np.array(rgb, dtype=float) if rgb is not None else None
        if self.backing is not None and (self.backing.shape != (3,) or not np.isfinite(self.backing).all() or np.any(self.backing < 0)):
            raise ValueError("fixed backing must have three finite nonnegative channels")

    def _stack_lab(self, rgb: np.ndarray) -> np.ndarray:
        if self.coating is not None:
            coat = self.coating.params
            rgb = beer_lambert_layer(rgb, coat.E, coat.k, self.coating_thickness_mm)
        return linear_srgb_to_lab(rgb)

    def _distance(self, targets: np.ndarray, predictions: np.ndarray) -> np.ndarray:
        if self.distance_fn is delta_e_2000:
            return delta_e_2000(targets, predictions)
        result = np.asarray(self.distance_fn(targets, predictions), dtype=float)
        if result.shape != np.broadcast_shapes(targets.shape, predictions.shape)[:-1] or not np.isfinite(result).all() or np.any(result < 0):
            raise ValueError("distance_fn must return a finite nonnegative distance per Lab pair")
        return result

    def _beam_cost(self, targets: np.ndarray, predictions: np.ndarray) -> np.ndarray:
        if self.distance_fn is delta_e_2000:
            return np.sum((targets - predictions) ** 2, axis=-1)
        return self._distance(targets, predictions) ** 2

    def prepare(self, materials: Sequence[MaterialRecord], target: TargetEvidence, budget: SearchBudget) -> dict[str, Any]:
        mats = tuple(materials)
        E = np.stack([m.params.E for m in mats]) if mats else np.empty((0, 3))
        k = np.stack([m.params.k for m in mats]) if mats else np.empty((0, 3))
        sig_lab = _optical_signatures(mats, self.layer_height_mm)
        sig_dist = _signature_distances(sig_lab, sig_lab) if len(mats) <= 256 else None
        if len(mats):
            bulk_lab = sig_lab[:, 2, :]
            extreme_idx = np.unique([int(np.argmax(E.mean(axis=1))), int(np.argmin(E.mean(axis=1)))])
            substrates = E[extreme_idx] if self.backing is None else self.backing[None]
            chroma_idx = np.unique([
                int(np.argmax(bulk_lab[:, 1])),
                int(np.argmin(bulk_lab[:, 1])),
                int(np.argmax(bulk_lab[:, 2])),
                int(np.argmin(bulk_lab[:, 2])),
            ])
        else:
            extreme_idx = np.array([], dtype=int)
            substrates = np.empty((0, 3))
            chroma_idx = np.array([], dtype=int)
        outputs: list[np.ndarray] = []
        if len(mats):
            layers = np.arange(1, self.layer_count + 1, dtype=float)[:, None, None]
            same = E[None, :, :] + (substrates[:, None, None, :] - E[None, :, :]) * np.exp(-k[None, None, :, :] * self.layer_height_mm * layers[None, :, :, :])
            outputs.append(same.reshape(-1, 3))
            for anchor in (*extreme_idx, *(i for i in chroma_idx if i not in extreme_idx)):
                anchor_E, anchor_k = E[anchor], k[anchor]
                splits = range(1, self.layer_count) if anchor in extreme_idx else (max(1, self.layer_count // 2),)
                mixed = [
                    E + ((anchor_E + (sub - anchor_E) * np.exp(-anchor_k * self.layer_height_mm * s))[None, :] - E)
                    * np.exp(-k * self.layer_height_mm * (self.layer_count - s))
                    for sub in substrates for s in splits
                ]
                outputs.append(np.concatenate(mixed, axis=0))
            optical = np.concatenate(outputs, axis=0).reshape(-1, len(mats), 3)
            optical_lab = self._stack_lab(optical)
            # Bound temporary CIEDE2000 arrays independently of catalog size.
            batch = max(1, 160_000 // (len(target.lab) * len(optical_lab)))
            per_target = np.empty((len(target.lab), len(mats)))
            for start in range(0, len(mats), batch):
                part = optical_lab[:, start:start + batch]
                errors = self._distance(target.lab[:, None, None, :], part[None])
                per_target[:, start:start + batch] = errors.min(axis=1)
            bank = per_target.min(axis=0)
        else:
            bank, per_target = np.empty(0), np.empty((len(target.lab), 0))
        return {
            "materials": mats, "index": {m.id: i for i, m in enumerate(mats)}, "target": target,
            "budget": budget, "E": E, "k": k, "bank": bank, "per_target": per_target,
            "sig_lab": sig_lab, "sig_dist": sig_dist, "cache": {},
            "beam_width": min(16, max(8, budget.beam_width)),
        }

    def quick_score(self, prepared: object, ids: tuple[str, ...]) -> float:
        p = prepared
        indices = [p["index"][ident] for ident in ids]
        errs = np.min(p["per_target"][:, indices], axis=1)
        w = p["target"].weight
        order = np.argsort(errs, kind="stable")
        cum = np.cumsum(w[order])
        p95 = float(errs[order[np.searchsorted(cum, .95 * cum[-1])]])
        dup = _duplicate_penalty(indices, p, errs, p95, "relief_dist" if "relief_dist" in p else "sig_dist")
        return float(w @ errs) + 0.12 * p95 + 0.04 * float(np.max(errs)) + dup

    def _backing_candidates(self, p: dict[str, Any], ids: tuple[str, ...]) -> tuple[str | None, ...]:
        if self.backing is not None:
            return (self.backing_id,)
        bright = max(ids, key=lambda ident: (float(p["E"][p["index"][ident]].mean()), ident))
        dark = min(ids, key=lambda ident: (float(p["E"][p["index"][ident]].mean()), ident))
        return tuple(dict.fromkeys((bright, dark)))

    def _solve_planar_for_backing(self, p: dict[str, Any], ids: tuple[str, ...], backing_id: str | None, target_lab: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
        indices = np.array([p["index"][ident] for ident in ids], dtype=int)
        E, K = p["E"][indices], p["k"][indices]
        substrate = self.backing if self.backing is not None else p["E"][p["index"][backing_id]]
        if target_lab is None:
            target_lab = p["target"].lab
        beam_width = max(int(p["beam_width"]), min(64, 2 * len(ids)))
        frontier = len(ids) ** (self.layer_count - 1)
        if frontier <= 64:
            beam_width = frontier
        best_lab = np.full((len(target_lab), 1, 3), np.nan)
        best_de = np.full(len(target_lab), np.inf)
        states = np.broadcast_to(substrate, (len(target_lab), 1, 3)).copy()
        rows = np.arange(len(target_lab))
        exp_k = np.exp(-K[None, None, :, :] * self.layer_height_mm)
        for step in range(self.layer_count):
            flat = (E[None, None, :, :] + (states[:, :, None, :] - E[None, None, :, :]) * exp_k).reshape(len(target_lab), -1, 3)
            labs = self._stack_lab(flat)
            # A pool backing can fill the bottom layers with its own E unchanged.
            is_checkpoint = step == self.layer_count - 1 or (self.backing is None and step == 4)
            if is_checkpoint:
                costs = self._distance(target_lab[:, None, :], labs)
                pick = np.argmin(costs, axis=1)
                improved = costs[rows, pick] < best_de
                best_de[improved] = costs[rows, pick][improved]
                best_lab[improved, 0, :] = labs[rows, pick][improved]
            else:
                costs = self._beam_cost(target_lab[:, None, :], labs)
            if flat.shape[1] <= beam_width:
                states = flat
            elif step < self.layer_count - 1:
                keep = np.argpartition(costs, beam_width - 1, axis=1)[:, :beam_width]
                states = flat[rows[:, None], keep]
        return best_lab, best_de

    def _evaluate_planar(self, p: dict[str, Any], ids: tuple[str, ...]) -> tuple[str | None, np.ndarray, np.ndarray, PaletteScore]:
        cache_key = ("planar_eval", ids)
        if cache_key in p["cache"]:
            return p["cache"][cache_key]
        best: tuple[str | None, np.ndarray, np.ndarray, PaletteScore] | None = None
        for backing_id in self._backing_candidates(p, ids):
            labs, errors = self._solve_planar_for_backing(p, ids, backing_id)
            sc = _palette_score(p, ids, errors)
            if best is None or sc.objective < best[3].objective:
                best = (backing_id, labs, errors, sc)
        assert best is not None
        p["cache"][cache_key] = best
        return best

    def _errors(self, p: dict[str, Any], ids: tuple[str, ...]) -> np.ndarray: return self._evaluate_planar(p, ids)[2]
    def _reconstruct_lab(self, p: dict[str, Any], ids: tuple[str, ...]) -> np.ndarray: return self._evaluate_planar(p, ids)[1]
    def reconstruct(self, prepared: object, material_ids: tuple[str, ...]) -> np.ndarray: return self._reconstruct_lab(prepared, tuple(material_ids))[:, 0, :]
    def score(self, prepared: object, material_ids: tuple[str, ...]) -> PaletteScore: return self._evaluate_planar(prepared, tuple(material_ids))[3]
    def lower_bound(self, prepared: object, partial_ids: tuple[str, ...], remaining_ids: Sequence[str], slots_left: int) -> float:
        return min((prepared["bank"][prepared["index"][i]] for i in (*partial_ids, *remaining_ids)), default=100.0)
    def finalize(self, prepared: object, material_ids: tuple[str, ...]) -> object:
        ids = tuple(material_ids)
        return {"adapter": self.name, "materials": ids, "layers": self.layer_count,
                "backing_source": "fixed_external" if self.backing is not None else "pool_spool",
                "backing_material": self._evaluate_planar(prepared, ids)[0]}


class LayerSwapReliefAdapter(PlanarStackAdapter):
    """One opaque plate followed by a shared bottom-to-top relief ramp."""
    name = "layer_swap_relief"

    def __init__(
        self, layer_count: int = DEFAULT_LAYER_COUNT, layer_height_mm: float = DEFAULT_LAYER_HEIGHT_MM, *,
        base_mm: float = 0.64, require_opaque_base: bool = True, opaque_base_threshold: float = 0.02,
        layer_multipliers: Sequence[float] = (0.5, 1.0, 1.5, 2.0, 3.0, 4.0, 5.0),
        distance_fn: DistanceFn | None = None,
    ) -> None:
        super().__init__(layer_count, layer_height_mm, distance_fn=distance_fn)
        if not np.isfinite(base_mm) or base_mm <= 0 or not 0 <= opaque_base_threshold <= 1:
            raise ValueError("base_mm must be positive and finite and opaque_base_threshold in [0, 1]")
        schedule = np.asarray(layer_multipliers, float)
        if schedule.ndim != 1 or not schedule.size or not np.isfinite(schedule).all() or schedule[0] <= 0 or np.any(np.diff(schedule) <= 0):
            raise ValueError("layer_multipliers must be positive, finite, increasing thickness stops")
        self.base_mm, self.require_opaque_base = float(base_mm), require_opaque_base
        self.opaque_base_threshold = opaque_base_threshold
        self.layer_multipliers = tuple(schedule.tolist())

    def _transmittance(self, m: MaterialRecord) -> float:
        return float(np.max(np.exp(-m.params.k * self.base_mm)))

    def _base(self, m: MaterialParams) -> np.ndarray:
        return beer_lambert_layer(m.C0_white, m.E, m.k, self.base_mm)

    def _relief_outputs(self, p: dict[str, Any], order: tuple[str, ...]) -> np.ndarray:
        indices = [p["index"][ident] for ident in order]
        base = self._base(p["materials"][indices[0]].params)
        states = [base[None]]
        for i in indices[1:]:
            states.append(p["E"][i] + (states[-1][-1] - p["E"][i]) * p["stops"][i])
        return np.concatenate(states)

    def _ordered_ids(self, p: dict[str, Any], ids: tuple[str, ...]) -> tuple[str, ...]:
        starts = [s for s in ids if s in p["bases"]]
        if not starts:
            raise PoolValidationError("no_opaque_base", "Selected relief spools cannot form an opaque base")
        target, index = p["target"], p["index"]
        lightness = sorted(ids, key=lambda s: (p["sig_lab"][index[s], 2, 0], s))
        brightness = sorted(ids, key=lambda s: (p["E"][index[s]].mean(), s))
        candidates = []
        beam = []
        for s in starts:
            for order in (lightness, brightness):
                rest = [x for x in order if x != s]
                candidates.extend(((s, *rest), (s, *reversed(rest))))
            base = self._base(p["materials"][index[s]].params)
            errors = self._beam_cost(target.lab, linear_srgb_to_lab(base))
            beam.append(((s,), base, errors))
        # Branch by the next spool, sharing all prior reachable thickness stops.
        width = 12 if len(ids) > 8 else 6
        for _ in range(1, len(ids)):
            branches = []
            for seq, base, errors in beam:
                remaining = [s for s in ids if s not in seq]
                rows = [index[s] for s in remaining]
                E = p["E"][rows, None]
                stops = E + (base - E) * p["stops"][rows]
                costs = self._beam_cost(target.lab[:, None, None], linear_srgb_to_lab(stops))
                best = np.minimum(errors[:, None], costs.min(axis=2))
                for i, value in enumerate(target.weight @ np.sqrt(best)):
                    branches.append((value, (*seq, remaining[i]), stops[i, -1], best[:, i]))
            beam = [entry[1:] for entry in sorted(branches, key=lambda x: x[0])[:width]]
        candidates.extend(seq for seq, _, _ in beam)
        order = min(dict.fromkeys(candidates), key=lambda order: self._order_objective(p, order))
        return self._wash_order(p, order) if len(order) > 1 else order

    def _wash_order(self, p: dict[str, Any], order: tuple[str, ...]) -> tuple[str, ...]:
        """Revisit at most one reset and one glaze without allocating slots."""
        target, index = p["target"], p["index"]
        # Score the wash together with its next glaze. A wash alone often
        # gives no new colour and would be pruned before the useful stop.
        rgb = self._relief_outputs(p, order)
        errors = self._distance(target.lab[:, None], linear_srgb_to_lab(rgb)).min(axis=1)
        best = float(target.weight @ errors)
        result = order
        for dark in (True, False):
            group = [s for s in order if (p["bulk_lab"][index[s], 0] < 50) == dark]
            if not group:
                continue
            reset = min(group, key=lambda s: p["stops"][index[s], -1].max())
            if reset == order[-1]:
                continue
            i = index[reset]
            wash = p["E"][i] + (rgb[-1] - p["E"][i]) * p["stops"][i]
            hues = [s for s in order if s != reset]
            rows = [index[s] for s in hues]
            E = p["E"][rows, None]
            glaze = E + (wash[-1] - E) * p["stops"][rows]
            wash_cost = self._distance(target.lab[:, None], linear_srgb_to_lab(wash)).min(axis=1)
            costs = self._distance(target.lab[:, None, None], linear_srgb_to_lab(glaze)).min(axis=2)
            scores = target.weight @ np.minimum(np.minimum(errors, wash_cost)[:, None], costs)
            j = int(np.argmin(scores))
            if scores[j] + .01 < best:
                result, best = (*order, reset, hues[j]), scores[j]
        return result

    def _order_objective(self, p: dict[str, Any], order: tuple[str, ...]) -> float:
        labs = linear_srgb_to_lab(self._relief_outputs(p, order))
        errors = self._distance(p["target"].lab[:, None, :], labs[None, :, :]).min(axis=1)
        m = _metrics(errors, p["target"].weight)
        return m.mean_delta_e00 + 0.01 * m.p95_delta_e00

    def _evaluate_relief(self, p: dict[str, Any], ids: tuple[str, ...]) -> tuple[tuple[str, ...], np.ndarray, np.ndarray, PaletteScore]:
        cache_key = ("relief_eval", ids)
        if cache_key in p["cache"]:
            return p["cache"][cache_key]
        order = self._ordered_ids(p, ids)
        labs = linear_srgb_to_lab(self._relief_outputs(p, order))
        errors_all = self._distance(p["target"].lab[:, None, :], labs[None, :, :])
        picks = np.argmin(errors_all, axis=1)
        recon = labs[picks][:, None, :]
        errors = errors_all[np.arange(len(p["target"].lab)), picks]
        continuity = 0.0
        sig_lab = p.get("sig_lab")
        if len(order) >= 2 and sig_lab is not None and len(sig_lab):
            ramp_labs = np.stack([sig_lab[p["index"][ident], 2, :] for ident in order])
            steps = delta_e_2000(ramp_labs[:-1], ramp_labs[1:])
            continuity = 0.008 * float(np.max(steps))
        tail_guard = 0.035 * float(np.max(errors))
        guard = self._coverage_guard(p, ids)
        res = (order, recon, errors, _palette_score(p, ids, errors, continuity + tail_guard + guard, dist_key="relief_dist"))
        p["cache"][cache_key] = res
        return res

    @staticmethod
    def _coverage_guard(p: dict[str, Any], ids: tuple[str, ...]) -> float:
        rows = [p["index"][s] for s in ids]
        gap = max(0., p["highlight"] - p["lift"][rows].max())
        return float(.35 * gap + .04 * p["excess"][rows].sum() + .15 * p["highlight_error"][rows].min())

    def quick_score(self, prepared: object, ids: tuple[str, ...]) -> float:
        return super().quick_score(prepared, ids) + self._coverage_guard(prepared, ids)

    def _errors(self, p: dict[str, Any], ids: tuple[str, ...]) -> np.ndarray: return self._evaluate_relief(p, ids)[2]
    def _reconstruct_lab(self, p: dict[str, Any], ids: tuple[str, ...]) -> np.ndarray: return self._evaluate_relief(p, ids)[1]
    def score(self, prepared: object, material_ids: tuple[str, ...]) -> PaletteScore: return self._evaluate_relief(prepared, tuple(material_ids))[3]
    def prepare(self, materials: Sequence[MaterialRecord], target: TargetEvidence, budget: SearchBudget) -> dict[str, Any]:
        bases = {m.id for m in materials if not self.require_opaque_base or self._transmittance(m) <= self.opaque_base_threshold}
        if not bases:
            raise PoolValidationError("no_opaque_base", "No eligible spool meets the relief base transmittance threshold")
        p = super().prepare(materials, target, budget)
        p["bases"] = bases
        p["mode_physics"] = "global_ordered_relief"
        p["stops"] = np.exp(-p["k"][:, None] * self.layer_height_mm * np.asarray(self.layer_multipliers)[:, None])
        bulk = p["bulk_lab"] = linear_srgb_to_lab(p["E"])
        order = np.argsort(target.lab[:, 0])
        high = order[np.searchsorted(target.weight[order].cumsum(), .99)]
        p["highlight"] = target.lab[high, 0]
        p["highlight_error"] = self._distance(target.lab[high], bulk)
        ab = bulk[:, 1:]
        radius = np.linalg.norm(ab, axis=1)
        p["shadows"] = (bulk[:, 0] < 30) & (radius < 6)
        p["strong_hue"] = np.where((radius > 40)[:, None], ab / np.maximum(radius[:, None], 1), 0.)
        # Distance from each ink to the source chroma range. Neutrals
        # can wash any hue, even in a fully saturated illustration.
        ab_gap = np.linalg.norm(ab[:, None] - target.lab[None, :, 1:], axis=2).min(axis=1)
        # Buried inks show through on dark ramps. Fade this penalty out
        # when there is little shadow mass to tint.
        # A custom perceptual metric may intentionally ignore chroma.
        if self.distance_fn is not delta_e_2000:
            radius = np.zeros_like(radius)
        shadow_mass = target.weight[target.lab[:, 0] < 30].sum()
        p["excess"] = np.maximum(0., np.minimum(radius, ab_gap) - 8.) * min(1., shadow_mass / .25)
        # Use bulk L* as the upper anchor, discounting chromatic lifts
        # because a saturated wash also tints the highlights.
        p["lift"] = bulk[:, 0] - .5 * radius
        p["relief_dist"] = None if p["sig_dist"] is None else np.minimum(
            p["sig_dist"], delta_e_2000(bulk[:, None], bulk[None]))
        return p

    def finalize(self, prepared: object, material_ids: tuple[str, ...]) -> object:
        visits = self._evaluate_relief(prepared, tuple(material_ids))[0]
        order = tuple(dict.fromkeys(visits))
        base = prepared["materials"][prepared["index"][order[0]]]
        return {"adapter": self.name, "materials": order, "layers": self.layer_count,
                "ordered_bottom_to_top": order, "wash_order": visits,
                "base_material": base.id, "base_mm": self.base_mm, "opaque_base_transmittance": self._transmittance(base)}


class VolumetricDualWallAdapter(PlanarStackAdapter):
    """Studio 2 radial dual-wall model with ordered ``(outer, inner)`` pairs and uniform core."""
    name = "volumetric_dual_wall"

    def __init__(self, layer_count: int = DEFAULT_LAYER_COUNT, layer_height_mm: float = DEFAULT_LAYER_HEIGHT_MM, *, outer_wall_mm: float = 0.42, inner_wall_mm: float = 0.84, distance_fn: DistanceFn | None = None) -> None:
        super().__init__(layer_count, layer_height_mm, distance_fn=distance_fn)
        if not np.isfinite([outer_wall_mm, inner_wall_mm]).all() or outer_wall_mm <= 0 or inner_wall_mm < 0.42:
            raise ValueError("dual-wall thicknesses must be positive and inner_wall_mm >= 0.42")
        self.outer_wall_mm, self.inner_wall_mm = float(outer_wall_mm), float(inner_wall_mm)

    def _pair_outputs_for_core(self, p: dict[str, Any], ids: tuple[str, ...], core_id: str) -> np.ndarray:
        rows = [p["index"][s] for s in ids]
        E, k = p["E"][rows], p["k"][rows]
        core = p["E"][p["index"][core_id]]
        inner = beer_lambert_layer(core, E, k, self.inner_wall_mm)
        return beer_lambert_layer(inner, E[:, None], k[:, None], self.outer_wall_mm).reshape(-1, 3)

    def _evaluate_dual_wall(self, p: dict[str, Any], ids: tuple[str, ...]) -> tuple[str, np.ndarray, np.ndarray, PaletteScore]:
        cache_key = ("dual_wall_eval", ids)
        if cache_key in p["cache"]:
            return p["cache"][cache_key]
        target = p["target"]
        best: tuple[str, np.ndarray, np.ndarray, PaletteScore] | None = None
        for core_id in self._backing_candidates(p, ids):
            top = p["top"]
            recon = np.empty_like(target.lab)
            errors = np.empty(len(target.lab))
            if not top.all():
                labs = linear_srgb_to_lab(self._pair_outputs_for_core(p, ids, core_id))
                costs = self._distance(target.lab[~top, None], labs)
                recon[~top] = labs[costs.argmin(axis=1)]
                errors[~top] = costs.min(axis=1)
            if top.any():
                labs, errors[top] = self._solve_planar_for_backing(p, ids, core_id, target.lab[top])
                recon[top] = labs[:, 0]
            sc = _palette_score(p, ids, errors)
            if best is None or sc.objective < best[3].objective:
                best = (core_id, recon[:, None], errors, sc)
        assert best is not None
        p["cache"][cache_key] = best
        return best

    def _errors(self, p: dict[str, Any], ids: tuple[str, ...]) -> np.ndarray: return self._evaluate_dual_wall(p, ids)[2]
    def _reconstruct_lab(self, p: dict[str, Any], ids: tuple[str, ...]) -> np.ndarray: return self._evaluate_dual_wall(p, ids)[1]
    def score(self, prepared: object, material_ids: tuple[str, ...]) -> PaletteScore: return self._evaluate_dual_wall(prepared, tuple(material_ids))[3]
    def prepare(self, materials: Sequence[MaterialRecord], target: TargetEvidence, budget: SearchBudget) -> dict[str, Any]:
        p = super().prepare(materials, target, budget)
        p["top"] = np.asarray(target.regions) == "top"
        p["bulk_lab"] = linear_srgb_to_lab(p["E"])
        p["mode_physics"], p["outer_wall_mm"], p["inner_wall_mm"] = "studio2_dual_wall", self.outer_wall_mm, self.inner_wall_mm
        return p

    def finalize(self, prepared: object, material_ids: tuple[str, ...]) -> object:
        ids = tuple(material_ids)
        target = prepared["target"]
        core_id, _, _, score = self._evaluate_dual_wall(prepared, ids)
        top = prepared["top"]
        pins = np.asarray(target.regions) == "pin"
        side = ~top & ~pins
        coverage = 0.0
        outer = inner = None
        if not top.all():
            labs = linear_srgb_to_lab(self._pair_outputs_for_core(prepared, ids, core_id))
            costs = self._distance(target.lab[~top, None], labs)
            pair = int(np.argmin(target.weight[~top] @ costs))
            outer, inner = ids[pair // len(ids)], ids[pair % len(ids)]
            if side.any():
                bulk = prepared["bulk_lab"][[prepared["index"][s] for s in ids]]
                front, back = np.divmod(costs[side[~top]].argmin(axis=1), len(ids))
                porcelain = ((bulk[front, 0] >= 80) & (bulk[front, 0] > bulk[back, 0])
                             & (np.linalg.norm(bulk[back, 1:], axis=1) > 12))
                coverage = float(np.average(porcelain, weights=target.weight[side]))
        return {
            "adapter": self.name, "materials": ids, "outer_wall": outer, "inner_backing_wall": inner,
            "core_material": core_id, "outer_wall_mm": self.outer_wall_mm, "inner_wall_mm": self.inner_wall_mm,
            "porcelain_coverage": coverage, "has_top_region": bool(top.any()),
            **({"pin_mean_de00": score.region_mean_de00["pin"]} if pins.any() else {}),
        }


def adapter_for_mode(
    mode: str, *, layer_count: int = DEFAULT_LAYER_COUNT, layer_height_mm: float = DEFAULT_LAYER_HEIGHT_MM,
    coating_material: MaterialRecord | MaterialParams | None = None, coating_thickness_mm: float = 0.08,
    fixed_backing_material: MaterialRecord | MaterialParams | None = None,
    fixed_backing_linear_rgb: tuple[float, float, float] | None = None, distance_fn: DistanceFn | None = None,
) -> PoolModeAdapter:
    """Construct one of the three public mode adapters."""
    normalized = mode.casefold().replace("-", "_")
    if normalized in {"planar", "planar_multicolor", "planar_stack"}:
        return PlanarStackAdapter(
            layer_count, layer_height_mm, coating_material=coating_material, coating_thickness_mm=coating_thickness_mm,
            fixed_backing_material=fixed_backing_material, fixed_backing_linear_rgb=fixed_backing_linear_rgb,
            distance_fn=distance_fn,
        )
    if coating_material is not None or fixed_backing_material is not None or fixed_backing_linear_rgb is not None:
        raise ValueError("coating and fixed backing require planar mode")
    if normalized in {"layer_swap", "layer_swap_relief"}:
        return LayerSwapReliefAdapter(layer_count, layer_height_mm, distance_fn=distance_fn)
    if normalized in {"volumetric", "volumetric_dual_wall"}:
        return VolumetricDualWallAdapter(layer_count, layer_height_mm, distance_fn=distance_fn)
    raise ValueError(f"unsupported material-pool mode: {mode}")


def _diverse_candidates(materials: Sequence[MaterialRecord], prepared: dict[str, Any], cap: int, locked: tuple[str, ...]) -> tuple[str, ...]:
    cap = min(len(materials), max(64, cap))
    ids = [m.id for m in materials]
    bank = prepared["bank"]
    selected: list[str] = list(locked)
    selected_set = set(selected)

    def _is_exact_twin(idx: int) -> bool:
        if not selected:
            return False
        sel_idx = [prepared["index"][s] for s in selected if s in prepared["index"]]
        return bool(sel_idx and np.min(_distances(prepared, [idx], sel_idx)) < 0.8)

    # Keep the best 2 materials for every target swatch (skipping exact archive twins).
    for row in np.argsort(prepared["per_target"], axis=1)[:, :2].ravel():
        ident = ids[int(row)]
        if ident not in selected_set and not _is_exact_twin(int(row)):
            selected.append(ident); selected_set.add(ident)
            if len(selected) >= cap: return tuple(selected)
    hue = np.array([np.arctan2(m.params.E[2] - m.params.E[1], m.params.E[0] - m.params.E[1]) for m in materials])
    bins: dict[int, list[int]] = {}
    for i in np.argsort(bank, kind="stable"):
        bins.setdefault(int(((hue[i] + np.pi) / (2 * np.pi) * 12) % 12), []).append(int(i))
    while len(selected) < cap:
        progressed = False
        for bucket in bins.values():
            while bucket and (ids[bucket[0]] in selected_set or _is_exact_twin(bucket[0])): bucket.pop(0)
            if bucket:
                selected.append(ids[bucket.pop(0)]); selected_set.add(selected[-1]); progressed = True
                if len(selected) >= cap: break
        if not progressed: break
    for i in np.argsort(bank, kind="stable"):
        if len(selected) >= cap: break
        if ids[int(i)] not in selected_set:
            selected.append(ids[int(i)]); selected_set.add(ids[int(i)])
    return tuple(selected)


def _tail_swap_candidates(
    adapter: PlanarStackAdapter,
    prepared: dict[str, Any],
    seed: tuple[str, ...],
    locked: tuple[str, ...],
    bank_free: tuple[str, ...],
) -> list[tuple[str, ...]]:
    """Generate balanced 1-swap neighbors across all removable spools targeting worst tail errors."""
    removable = [ident for ident in seed if ident not in locked]
    if not removable or len(seed) == 1:
        return []
    errors = adapter._errors(prepared, seed)
    w, t_lab = prepared["target"].weight, prepared["target"].lab
    tail_priority = errors * np.power(w / max(float(w.max()), 1e-12), 0.25)
    worst_targets: list[int] = [int(np.argmax(tail_priority))]
    for _ in range(min(5, len(t_lab) - 1)):
        d_min = np.min(np.linalg.norm(t_lab[:, None, :] - t_lab[worst_targets][None, :, :], axis=2), axis=1)
        pick = int(np.argmax(tail_priority * np.minimum(d_min / 20.0, 1.0)))
        if pick not in worst_targets:
            worst_targets.append(pick)
    for raw_i in np.argsort(errors, kind="stable")[-2:][::-1]:
        if int(raw_i) not in worst_targets:
            worst_targets.append(int(raw_i))
    max_adds = min(14, max(8, len(seed) + 2))
    mats, idx_map = prepared["materials"], prepared["index"]
    seed_set, add_ids = set(seed), []
    for t_idx in worst_targets:
        for m_idx in np.argsort(prepared["per_target"][t_idx], kind="stable")[:3]:
            ident = mats[int(m_idx)].id
            if ident not in seed_set and ident in bank_free and ident not in add_ids:
                add_ids.append(ident)
                if len(add_ids) >= max_adds:
                    break
        if len(add_ids) >= max_adds:
            break
    if isinstance(adapter, VolumetricDualWallAdapter) and not prepared["top"].any():
        # Include saturated bulk colors that lack useful thin planar recipes.
        bulk = prepared["bulk_lab"]
        nearest = adapter._distance(t_lab[worst_targets, None], bulk).argmin(axis=1)
        for row in nearest:
            ident = mats[row].id
            if ident not in seed_set and ident not in add_ids:
                add_ids.append(ident)
    if bank_free:
        brightest = max(bank_free, key=lambda ident: float(prepared["E"][idx_map[ident]].mean()))
        darkest = min(bank_free, key=lambda ident: float(prepared["E"][idx_map[ident]].mean()))
        for anchor in (brightest, darkest):
            if anchor not in seed_set and anchor not in add_ids:
                add_ids.append(anchor)
    drop_scores: list[tuple[float, str]] = []
    for ident in removable:
        reduced = tuple(other for other in seed if other != ident)
        marginal = adapter.quick_score(prepared, reduced) - adapter.quick_score(prepared, seed)
        other_idx = [idx_map[o] for o in reduced]
        min_sig = float(np.min(_distances(prepared, [idx_map[ident]], other_idx))) if other_idx else 99.0
        drop_scores.append((marginal + 0.35 * min_sig, ident))
    drops = [ident for _, ident in sorted(drop_scores, key=lambda item: item[0])]
    scored_swaps: list[tuple[float, tuple[str, ...]]] = []
    seen_cands: set[tuple[str, ...]] = set()
    for drop_id in drops:
        for add_id in add_ids:
            cand = tuple(sorted((*[ident for ident in seed if ident != drop_id], add_id)))
            if "bases" in prepared and prepared["bases"].isdisjoint(cand): continue
            if len(cand) == len(seed) and cand not in seen_cands:
                seen_cands.add(cand)
                scored_swaps.append((adapter.quick_score(prepared, cand), cand))
    scored_swaps.sort(key=lambda item: item[0])
    return [cand for _, cand in scored_swaps]


def _select_group(records: Sequence[MaterialRecord], request: PoolRequest, adapter: PlanarStackAdapter, target: TargetEvidence, budget: SearchBudget, prepared_out: dict[str, Any] | None = None) -> tuple[list[tuple[str, ...]], int, int, bool, str]:
    locked = tuple(dict.fromkeys((*request.locked, *request.must_include)))
    free = tuple(m.id for m in records if m.id not in locked)
    needed = request.k - len(locked)
    total = comb(len(free), needed)
    prepared = adapter.prepare(records, target, budget)
    if prepared_out is not None:
        prepared_out["prepared"] = prepared

    started = time.perf_counter()
    deadline = started + max(0, budget.max_ms) / 1000.0
    cache: dict[tuple[str, ...], PaletteScore] = {}

    def exact_eval(ids: tuple[str, ...]) -> PaletteScore:
        if ids not in cache: cache[ids] = adapter.score(prepared, ids)
        return cache[ids]

    bases = prepared.get("bases") if isinstance(adapter, LayerSwapReliefAdapter) else None
    if bases:
        prepared["locked_indices"] = tuple(prepared["index"][s] for s in locked)
    if bases and not needed and bases.isdisjoint(locked):
        raise PoolValidationError("no_opaque_base", "Locked relief spools leave no slot for an opaque base")
    if total == 1 or (len(records) <= 20 and total <= EXHAUSTIVE_COMBINATIONS):
        for ids in (tuple(sorted((*locked, *extra))) for extra in combinations(free, needed)):
            if bases and bases.isdisjoint(ids): continue
            if time.perf_counter() >= deadline and cache: break
            exact_eval(ids)
        scored = sorted(((val.objective, ids) for ids, val in cache.items()), key=lambda item: item[0])
        return [ids for _, ids in scored[:budget.finalist_count]], total, len(cache), time.perf_counter() >= deadline, "exhaustive"

    cap = max(64, min(budget.candidate_cap, 4 * request.k + 16))
    bank_free = tuple(i for i in _diverse_candidates(records, prepared, cap, locked) if i not in locked)
    if bases and bases.isdisjoint(locked) and bases.isdisjoint(bank_free):
        # A rare opaque base may be missing from the color shortlist.
        bank_free += (min(bases, key=lambda s: (prepared["bank"][prepared["index"][s]], s)),)
    is_fast_exact_mode = isinstance(adapter, (LayerSwapReliefAdapter, VolumetricDualWallAdapter))
    radial = isinstance(adapter, VolumetricDualWallAdapter) and not prepared["top"].any()

    def _greedy_expand(seed_list: list[str], use_exact_top: bool = False) -> tuple[str, ...]:
        seq = list(dict.fromkeys((*locked, *seed_list)))[:request.k]
        if bases and len(seq) == request.k and bases.isdisjoint(seq):
            seq.pop()
        while len(seq) < request.k:
            choices = [ident for ident in bank_free if ident not in seq]
            if bases and bases.isdisjoint(seq):
                choices = [s for s in choices if s in bases]
            if not choices: break
            if use_exact_top and time.perf_counter() < deadline:
                short = choices if radial else sorted(choices, key=lambda ident: (adapter.quick_score(prepared, tuple(sorted((*seq, ident)))), ident))[:24]
                best = min(short, key=lambda ident: (exact_eval(tuple(sorted((*seq, ident)))).objective, ident))
            else:
                best = min(choices, key=lambda ident: (adapter.quick_score(prepared, tuple(sorted((*seq, ident)))), ident))
            seq.append(best)
        return tuple(sorted(seq[:request.k]))

    if time.perf_counter() >= deadline:
        seed_ids = _greedy_expand(list(locked), use_exact_top=False)
        exact_eval(seed_ids)
        return [seed_ids], total, len(cache), True, "physical_beam_warm_start"

    pool_candidates: list[tuple[str, ...]] = [_greedy_expand(list(locked), use_exact_top=is_fast_exact_mode)]
    mats, w = prepared["materials"], target.weight
    if request.k >= 3:
        top_mass_t = int(np.argmax(w))
        chroma_t = int(np.argmax(np.linalg.norm(target.lab[:, 1:], axis=1) * np.power(w / max(float(w.max()), 1e-12), 0.2)))
        fp_idx = [top_mass_t]
        for _ in range(min(3, len(target.lab) - 1)):
            d2 = np.min(np.sum((target.lab[:, None, :] - target.lab[fp_idx][None, :, :]) ** 2, axis=2), axis=1)
            fp_idx.append(int(np.argmax(d2 * np.power(w / max(float(w.max()), 1e-12), 0.25))))
        for t_indices in ((top_mass_t, chroma_t), fp_idx):
            seed_init = list(locked)
            for t_idx in t_indices:
                best_m = mats[int(np.argmin(prepared["per_target"][t_idx]))].id
                if best_m not in seed_init and len(seed_init) < request.k: seed_init.append(best_m)
            cand_seed = _greedy_expand(seed_init, use_exact_top=False)
            if len(cand_seed) == request.k and cand_seed not in pool_candidates: pool_candidates.append(cand_seed)
        if bank_free:
            dark_id = min(bank_free, key=lambda ident: float(prepared["E"][prepared["index"][ident]].mean()))
            bright_id = max(bank_free, key=lambda ident: float(prepared["E"][prepared["index"][ident]].mean()))
            anchor_seed = _greedy_expand([*locked, dark_id, bright_id], use_exact_top=is_fast_exact_mode)
            if len(anchor_seed) == request.k and anchor_seed not in pool_candidates: pool_candidates.append(anchor_seed)

    l5_base_mean: float | None = None
    l5_guard_id: tuple[str, ...] | None = None
    is_deep_planar = type(adapter) is PlanarStackAdapter and adapter.layer_count >= 10
    if is_deep_planar and adapter.backing is None and request.k >= 2:
        short_adapter = copy(adapter)
        short_adapter.layer_count = 5
        short_budget = SearchBudget(budget.candidate_cap, budget.beam_width, 2, max(250, (budget.max_ms * 45) // 100))
        short_holder: dict[str, Any] = {}
        short_cands, _, _, _, _ = _select_group(records, request, short_adapter, target, short_budget, prepared_out=short_holder)
        if short_cands:
            l5_guard_id = short_cands[0]
            l5_base_mean = short_adapter.score(short_holder["prepared"], l5_guard_id).mean_de00
            pool_candidates.insert(0, l5_guard_id)
            white = min(records, key=lambda material: (float(np.square(material.params.E - 1.0).sum()), material.id)).id
            if white not in l5_guard_id:
                for removed in [ident for ident in l5_guard_id if ident not in locked][:2]:
                    cand = tuple(sorted((*[ident for ident in l5_guard_id if ident != removed], white)))
                    if len(cand) == request.k and cand not in pool_candidates: pool_candidates.append(cand)

    exact_map: dict[tuple[str, ...], PaletteScore] = {}
    for cand in pool_candidates:
        if time.perf_counter() >= deadline and exact_map: break
        exact_map[cand] = exact_eval(cand)

    max_rounds = 3 if is_deep_planar else 4
    swaps_per_round = 24 if is_deep_planar else 28
    if radial:
        # Radial pairs are cheap enough for a larger swap shortlist.
        swaps_per_round = request.k * 16
    explored = set()
    for _ in range(max_rounds):
        if time.perf_counter() >= deadline or not exact_map: break
        # If one seed stalls, use the remaining rounds to refine a different palette.
        untried = [cid for cid in exact_map if cid not in explored and
                   (l5_base_mean is None or exact_map[cid].mean_de00 <= l5_base_mean + 1e-9)]
        if not untried:
            break
        current_best = min(untried, key=lambda cid: exact_map[cid].objective)
        explored.add(current_best)
        for cand in _tail_swap_candidates(adapter, prepared, current_best, locked, bank_free)[:swaps_per_round]:
            if time.perf_counter() >= deadline: break
            if cand in exact_map: continue
            exact_map[cand] = exact_eval(cand)

    valid_candidates = list(exact_map.keys())
    if l5_base_mean is not None:
        no_regress = [cid for cid in valid_candidates if exact_map[cid].mean_de00 <= l5_base_mean + 1e-9]
        valid_candidates = no_regress if no_regress else ([l5_guard_id] if l5_guard_id in exact_map else valid_candidates)
    valid_candidates.sort(key=lambda cid: exact_map[cid].objective)
    return valid_candidates[:budget.finalist_count], total, len(cache), time.perf_counter() >= deadline, "physical_beam"


def _select_records(records: Sequence[MaterialRecord], request: PoolRequest, adapter: PlanarStackAdapter, target: TargetEvidence, budget: SearchBudget, prepared_out: dict[str, Any] | None = None) -> tuple[list[tuple[str, ...]], int, int, bool, str]:
    eligible, locked_group = validate_pool_request(records, request)
    groups = [locked_group] if locked_group else (
        ["__mixed__"] if request.allow_mixed_families else sorted({m.physical.compatibility_group for m in eligible})
    )
    if groups == ["__mixed__"] or len(groups) <= 1: return _select_group(eligible, request, adapter, target, budget, prepared_out=prepared_out)
    all_candidates: list[tuple[float, tuple[str, ...]]] = []
    total = evaluated = 0
    hit = False
    group_budget_ms = max(100, budget.max_ms)
    base_error = None
    for group in groups:
        group_records = [m for m in eligible if m.physical.compatibility_group == group]
        if len(group_records) < request.k: continue
        group_budget = SearchBudget(budget.candidate_cap, min(4, budget.beam_width), min(4, budget.finalist_count), group_budget_ms)
        holder: dict[str, Any] = {}
        try:
            candidates, group_total, group_evaluated, group_hit, _ = _select_group(group_records, request, adapter, target, group_budget, prepared_out=holder)
        except PoolValidationError as error:
            if error.code != "no_opaque_base": raise
            base_error = error
            continue
        prepared = holder.get("prepared") or adapter.prepare(group_records, target, group_budget)
        all_candidates.extend((adapter.score(prepared, ids).objective, ids) for ids in candidates)
        total += group_total; evaluated += group_evaluated; hit = hit or group_hit
    if not all_candidates and base_error: raise base_error
    all_candidates.sort(key=lambda x: x[0])
    return [ids for _, ids in all_candidates[:budget.finalist_count]], total, evaluated, hit, "compatibility_groups"

def _with_distance(adapter: PoolModeAdapter, distance_fn: DistanceFn | None) -> PoolModeAdapter:
    if distance_fn is None:
        return adapter
    if not isinstance(adapter, PlanarStackAdapter):
        raise ValueError("distance_fn requires a built-in adapter")
    configured = copy(adapter)
    configured.distance_fn = distance_fn
    return configured


def select_material_pool(
    target: np.ndarray, materials: Sequence[MaterialParams | MaterialRecord], target_count: int, *,
    locked_materials: Sequence[str] | None = None, excluded_materials: Sequence[str] | None = None,
    brands: Sequence[str] = (), series: Sequence[str] = (), families: Sequence[str] = (),
    color_groups: Sequence[str] = (), hue_buckets: Sequence[str] = (), owned: Sequence[str] = (),
    owned_only: bool = False, must_include: Sequence[str] = (), allow_mixed_families: bool = False,
    layer_count: int = DEFAULT_LAYER_COUNT, layer_height_mm: float = DEFAULT_LAYER_HEIGHT_MM,
    top_n: int = 3, pixel_weights: np.ndarray | None = None, color_space: Literal["rgb", "lab"] = "rgb",
    baseline_materials: Sequence[str] | None = None, budget: SearchBudget | None = None,
    adapter: PoolModeAdapter | None = None, mode: str | None = None, compute_contributions: bool = True,
    regions: Sequence[str] | None = None, color_pins: ColorPins | None = None, pin_weight: float = 0.15,
    coating_material: MaterialRecord | MaterialParams | None = None, coating_thickness_mm: float = 0.08,
    fixed_backing_material: MaterialRecord | MaterialParams | None = None,
    fixed_backing_linear_rgb: tuple[float, float, float] | None = None, distance_fn: DistanceFn | None = None,
) -> PoolSelection:
    records = tuple(_as_record(m) for m in materials)
    request = PoolRequest(target_count, tuple(locked_materials or ()), tuple(excluded_materials or ()), frozenset(brands), frozenset(series), frozenset(families), frozenset(color_groups), frozenset(hue_buckets), tuple(owned), owned_only, tuple(must_include), allow_mixed_families)
    quantized = _quantize(target, color_space, pixel_weights, regions, color_pins, pin_weight)
    evidence = TargetEvidence(quantized.lab, quantized.weights, quantized.regions, quantized.source_color_count)
    if adapter is not None:
        if coating_material is not None or fixed_backing_material is not None or fixed_backing_linear_rgb is not None:
            raise ValueError("configure coating and fixed backing on the supplied adapter")
        chosen = _with_distance(adapter, distance_fn)
    else:
        chosen = adapter_for_mode(
            mode or "planar", layer_count=layer_count, layer_height_mm=layer_height_mm, distance_fn=distance_fn,
            coating_material=coating_material, coating_thickness_mm=coating_thickness_mm,
            fixed_backing_material=fixed_backing_material, fixed_backing_linear_rgb=fixed_backing_linear_rgb,
        )
    if isinstance(chosen, PlanarStackAdapter) and chosen.coating is not None:
        coat_id = chosen.coating.id
        if coat_id not in (*request.locked, *request.must_include, *request.excluded):
            records = tuple(m for m in records if m.id != coat_id)
    bud = budget or SearchBudget()
    prepared_holder: dict[str, Any] = {}
    candidates, total, evaluated, hit, method = _select_records(records, request, chosen, evidence, bud, prepared_out=prepared_holder)
    eligible, _ = validate_pool_request(records, request)
    if not candidates: raise ValueError("no compatible material group can satisfy target_count")
    prepared = prepared_holder.get("prepared") or chosen.prepare(eligible, evidence, bud)
    eligible_ids = {m.id for m in eligible}
    baseline_names = tuple(baseline_materials or tuple(m.id for m in eligible[:target_count]))
    required = set(request.locked) | set(request.must_include)
    baseline_groups = {m.physical.compatibility_group for m in eligible if m.id in baseline_names}
    bases = prepared.get("bases") if isinstance(chosen, LayerSwapReliefAdapter) else None
    if (not set(baseline_names).issubset(eligible_ids) or (len(baseline_groups) > 1 and not allow_mixed_families)
            or (bases and bases.isdisjoint(baseline_names))):
        baseline_names = candidates[0]
    baseline_score = chosen.score(prepared, tuple(sorted(baseline_names)))
    bm = TargetMetrics(baseline_score.mean_de00, baseline_score.p95_de00, baseline_score.coverage_lt3, baseline_score.coverage_lt5)
    baseline = Baseline(tuple(sorted(baseline_names)), bm, "pool_order" if baseline_materials is None else "requested", required.issubset(baseline_names))
    recs = []
    scored_candidates = [(chosen.score(prepared, ids), ids) for ids in candidates]
    scored_candidates.sort(key=lambda item: item[0].objective)
    for score, ids in scored_candidates[:top_n]:
        metrics = TargetMetrics(score.mean_de00, score.p95_de00, score.coverage_lt3, score.coverage_lt5)
        impacts_list: list[SpoolContribution] = []
        if not compute_contributions:
            recs.append(Recommendation(ids, metrics, tuple(), BaselineComparison(bm.mean_delta_e00 - metrics.mean_delta_e00, bm.p95_delta_e00 - metrics.p95_delta_e00, metrics.coverage_lt3 - bm.coverage_lt3, metrics.coverage_lt5 - bm.coverage_lt5)))
            continue
        for material_id in ids:
            reduced = tuple(other for other in ids if other != material_id)
            if not reduced or (bases and bases.isdisjoint(reduced)):
                impacts_list.append(SpoolContribution(material_id, None, None, ()))
                continue
            increase = max(0.0, chosen.score(prepared, reduced).mean_de00 - score.mean_de00)
            errors = chosen._errors(prepared, reduced) if isinstance(chosen, PlanarStackAdapter) else None
            reps: list[TargetSwatch] = []
            worst_region = None
            if errors is not None:
                for index in np.argsort(errors, kind="stable")[-3:][::-1]:
                    rgb = tuple(int(v) for v in linear_to_srgb_uint8(lab_to_linear_srgb(evidence.lab[index])))
                    reps.append(TargetSwatch(rgb, float(evidence.weight[index]), float(errors[index])))
                if evidence.regions:
                    region_arr = np.asarray(evidence.regions)
                    region_values = {r: float(evidence.weight[region_arr == r] @ errors[region_arr == r] / evidence.weight[region_arr == r].sum()) for r in dict.fromkeys(evidence.regions)}
                    worst_region = max(region_values, key=region_values.get)
            impacts_list.append(SpoolContribution(material_id, increase, worst_region, tuple(reps)))
        recs.append(Recommendation(ids, metrics, tuple(impacts_list), BaselineComparison(bm.mean_delta_e00 - metrics.mean_delta_e00, bm.p95_delta_e00 - metrics.p95_delta_e00, metrics.coverage_lt3 - bm.coverage_lt3, metrics.coverage_lt5 - bm.coverage_lt5)))
    recommendation_tuple = tuple(recs)
    plans = tuple(chosen.finalize(prepared, recommendation.materials) for recommendation in recommendation_tuple)
    return PoolSelection(method, total, evaluated, quantized.source_color_count, len(quantized.lab), baseline, recommendation_tuple, evaluated, hit, plans, chosen.name)

def validate_pool_selection(pool: Sequence[str], target_count: int, locked_materials: Sequence[str] | None, baseline_materials: Sequence[str] | None, layer_count: int, layer_height_mm: float, top_n: int) -> None:
    if len(set(pool)) != len(pool) or any(not str(n).strip() for n in pool): raise ValueError("pool must contain unique, nonempty material directory names")
    if not isinstance(target_count, Integral) or target_count < 1 or target_count > len(pool): raise ValueError("target_count must fit the material pool")
    if not MIN_LAYER_COUNT <= layer_count <= MAX_LAYER_COUNT: raise ValueError(f"layer_count must be in [{MIN_LAYER_COUNT}, {MAX_LAYER_COUNT}]")
    if not 1 <= top_n <= MAX_OPTIONS: raise ValueError(f"top_n must be in [1, {MAX_OPTIONS}]")
    if locked_materials and (len(set(locked_materials)) != len(locked_materials) or not set(locked_materials).issubset(pool)): raise ValueError("locked_materials must contain distinct materials from the selected pool")
    if baseline_materials and not set(baseline_materials).issubset(pool): raise ValueError("baseline_materials must contain materials from the selected pool")


def recommend_missing_spools(
    target: np.ndarray, owned: Sequence[str] | Sequence[MaterialRecord | MaterialParams], catalog: Sequence[MaterialRecord | MaterialParams],
    *, max_additional: int = 2, layer_count: int = DEFAULT_LAYER_COUNT, layer_height_mm: float = DEFAULT_LAYER_HEIGHT_MM,
    color_space: Literal["rgb", "lab"] = "rgb", pixel_weights: np.ndarray | None = None,
    budget: SearchBudget | None = None, adapter: PoolModeAdapter | None = None,
    regions: Sequence[str] | None = None, color_pins: ColorPins | None = None, pin_weight: float = 0.15,
    distance_fn: DistanceFn | None = None,
) -> MissingSpoolPlan:
    """Rank one- and two-spool purchases from a real owned inventory."""
    if not 1 <= max_additional <= 2: raise ValueError("max_additional must be 1 or 2")
    records = tuple(_as_record(item) for item in catalog)
    by_id = {item.id: item for item in records}
    owned_ids = tuple(item if isinstance(item, str) else _as_record(item).id for item in owned)
    if not owned_ids or not set(owned_ids).issubset(by_id): raise ValueError("owned must contain material ids present in catalog")
    if len(set(owned_ids)) != len(owned_ids): raise ValueError("owned material ids must be distinct")
    quantized = _quantize(target, color_space, pixel_weights, regions, color_pins, pin_weight)
    evidence = TargetEvidence(quantized.lab, quantized.weights, quantized.regions, quantized.source_color_count)
    chosen = _with_distance(adapter or PlanarStackAdapter(layer_count, layer_height_mm), distance_fn)
    bud = budget or SearchBudget()
    eligible, _ = validate_pool_request(records, PoolRequest(len(owned_ids), locked=owned_ids))
    prepared, baseline_ids = chosen.prepare(eligible, evidence, bud), tuple(sorted(owned_ids))
    baseline_score = chosen.score(prepared, baseline_ids)
    coat_id = chosen.coating.id if isinstance(chosen, PlanarStackAdapter) and chosen.coating else None
    available = [item.id for item in eligible if item.id not in owned_ids and item.id != coat_id]
    qkey = lambda ids: (chosen.quick_score(prepared, ids) if hasattr(chosen, "quick_score") else ids)
    shortlist = sorted(available, key=lambda ident: qkey(tuple(sorted((*owned_ids, ident)))))[: min(48, len(available))]
    recommendations: list[MissingSpoolRecommendation] = []
    best_one = min(((ident, chosen.score(prepared, tuple(sorted((*owned_ids, ident))))) for ident in shortlist), key=lambda x: x[1].objective, default=None)
    if best_one is not None:
        ident, score = best_one
        recommendations.append(MissingSpoolRecommendation((ident,), baseline_score.mean_de00 - score.mean_de00, baseline_score.p95_de00 - score.p95_de00, score.mean_de00, score.p95_de00))
    if max_additional >= 2 and best_one is not None:
        first = best_one[0]
        top_firsts = sorted(shortlist, key=lambda ident: qkey(tuple(sorted((*owned_ids, ident)))))[:4]
        if first not in top_firsts: top_firsts.insert(0, first)
        best_two, seen_pairs = None, set()
        for f_id in top_firsts:
            second_pool = shortlist if f_id == first else sorted([x for x in shortlist if x != f_id], key=lambda x: qkey(tuple(sorted((*owned_ids, f_id, x)))))[:12]
            for ident in second_pool:
                if ident == f_id: continue
                pair = tuple(sorted((f_id, ident)))
                if pair in seen_pairs: continue
                seen_pairs.add(pair)
                score = chosen.score(prepared, tuple(sorted((*owned_ids, f_id, ident))))
                if best_two is None or score.objective < best_two[1].objective: best_two = (pair, score)
        if best_two is not None:
            pair, score = best_two
            recommendations.append(MissingSpoolRecommendation(pair, baseline_score.mean_de00 - score.mean_de00, baseline_score.p95_de00 - score.p95_de00, score.mean_de00, score.p95_de00))
    return MissingSpoolPlan(baseline_ids, TargetMetrics(baseline_score.mean_de00, baseline_score.p95_de00, baseline_score.coverage_lt3, baseline_score.coverage_lt5), tuple(recommendations))

PoolSelectorRequest, PoolSelectorResult = PoolRequest, PoolSelection
