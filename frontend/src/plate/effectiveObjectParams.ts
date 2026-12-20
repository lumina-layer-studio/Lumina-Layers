import type {
  InheritableObjectSettings,
  InheritableParamKey,
  ObjectChanges,
  ObjectDocument,
  PlatePlan,
  PlateViewDisplaySettings,
  ProjectCommand,
  ProjectDocument,
} from "./types";

export type FieldScopeKind = "global" | "inheritable" | "object";

export type FieldConsumerKind = "preview" | "color" | "stack" | "export" | "view-only";

export interface FieldScopeDescriptor {
  key: string;
  scope: FieldScopeKind;
  consumers: readonly FieldConsumerKind[];
  /** Hidden in Object Settings view when true (all global-only fields). */
  hiddenInObjectView: boolean;
}

/**
 * Authoritative P16 (R22) field scope registry.
 * Maps every right-inspector / converter parameter to its exact ownership scope
 * and downstream consumers.
 */
export const FIELD_SCOPE_REGISTRY: readonly FieldScopeDescriptor[] = Object.freeze([
  // ── 1. Global-only (Plate-shared, hidden in Object Settings) ──
  { key: "plate.materialSlots", scope: "global", consumers: ["preview", "color", "stack", "export"], hiddenInObjectView: true },
  { key: "plate.lut", scope: "global", consumers: ["preview", "color", "stack", "export"], hiddenInObjectView: true },
  { key: "plate.color_mode", scope: "global", consumers: ["preview", "color", "stack", "export"], hiddenInObjectView: true },
  { key: "plate.source", scope: "global", consumers: ["preview", "color", "stack", "export"], hiddenInObjectView: true },
  { key: "plate.zBoundariesUm", scope: "global", consumers: ["stack", "export"], hiddenInObjectView: true },
  { key: "plate.stackingDirection", scope: "global", consumers: ["stack", "export"], hiddenInObjectView: true },
  { key: "plate.spacer_thick", scope: "global", consumers: ["preview", "stack", "export"], hiddenInObjectView: true },
  { key: "plate.backing_infill_density_percent", scope: "global", consumers: ["export"], hiddenInObjectView: true },
  { key: "plate.structure_mode", scope: "global", consumers: ["preview", "stack", "export"], hiddenInObjectView: true },
  { key: "plate.separate_backing", scope: "global", consumers: ["export"], hiddenInObjectView: true },
  { key: "plate.backing_output", scope: "global", consumers: ["export"], hiddenInObjectView: true },
  { key: "plate.coating", scope: "global", consumers: ["preview", "stack", "export"], hiddenInObjectView: true },
  { key: "plate.presets", scope: "global", consumers: ["export"], hiddenInObjectView: true },
  { key: "plate.device", scope: "global", consumers: ["export"], hiddenInObjectView: true },
  { key: "plate.viewDisplay.backgroundColor", scope: "global", consumers: ["view-only"], hiddenInObjectView: true },
  { key: "plate.viewDisplay.opacity", scope: "global", consumers: ["view-only"], hiddenInObjectView: true },

  // ── 2. Inheritable (Global default → optional per-object override) ──
  { key: "modeling_mode", scope: "inheritable", consumers: ["preview", "export"], hiddenInObjectView: false },
  { key: "quantize_colors", scope: "inheritable", consumers: ["preview", "color", "export"], hiddenInObjectView: false },
  { key: "quantize_colors_unlocked", scope: "inheritable", consumers: ["preview", "color"], hiddenInObjectView: false },
  { key: "enable_cleanup", scope: "inheritable", consumers: ["preview", "color", "export"], hiddenInObjectView: false },
  { key: "hue_enable", scope: "inheritable", consumers: ["preview", "color", "export"], hiddenInObjectView: false },
  { key: "use_lut_constrained", scope: "inheritable", consumers: ["preview", "color", "export"], hiddenInObjectView: false },
  { key: "auto_dynamic_range", scope: "inheritable", consumers: ["preview", "color", "export"], hiddenInObjectView: false },
  { key: "high_precision_3d_preview", scope: "inheritable", consumers: ["preview"], hiddenInObjectView: false },
  { key: "chroma_gate", scope: "inheritable", consumers: ["preview", "color", "export"], hiddenInObjectView: false },
  { key: "svg_pixels_per_mm", scope: "inheritable", consumers: ["preview", "export"], hiddenInObjectView: false },
  { key: "svg_hole_compensation_enabled", scope: "inheritable", consumers: ["preview", "export"], hiddenInObjectView: false },
  { key: "svg_hole_max_area_mm2", scope: "inheritable", consumers: ["preview", "export"], hiddenInObjectView: false },
  { key: "svg_hole_max_width_mm", scope: "inheritable", consumers: ["preview", "export"], hiddenInObjectView: false },
  { key: "enable_outline", scope: "inheritable", consumers: ["preview", "export"], hiddenInObjectView: false },
  { key: "outline_width", scope: "inheritable", consumers: ["preview", "export"], hiddenInObjectView: false },

  // ── 3. Object-only (Always per-object, never inherited from plate global) ──
  { key: "object.name", scope: "object", consumers: ["export"], hiddenInObjectView: false },
  { key: "object.placement", scope: "object", consumers: ["preview", "export"], hiddenInObjectView: false },
  { key: "object.transform", scope: "object", consumers: ["preview", "export"], hiddenInObjectView: false },
  { key: "object.workingImage", scope: "object", consumers: ["preview", "color", "export"], hiddenInObjectView: false },
  { key: "object.colorEdits", scope: "object", consumers: ["preview", "color", "stack", "export"], hiddenInObjectView: false },
  { key: "object.editorCheckpointAssetId", scope: "object", consumers: ["preview", "color", "stack", "export"], hiddenInObjectView: false },
  { key: "object.keychain_loop", scope: "object", consumers: ["preview", "export"], hiddenInObjectView: false },
  { key: "object.fridge_magnet", scope: "object", consumers: ["preview", "export"], hiddenInObjectView: false },
  { key: "object.relief", scope: "object", consumers: ["preview", "stack", "export"], hiddenInObjectView: false },
  { key: "object.cloisonne", scope: "object", consumers: ["preview", "stack", "export"], hiddenInObjectView: false },
  { key: "object.puzzle", scope: "object", consumers: ["preview", "export"], hiddenInObjectView: false },
  { key: "object.large_format", scope: "object", consumers: ["preview", "export"], hiddenInObjectView: false },
  { key: "object.color_ops", scope: "object", consumers: ["preview", "color", "stack", "export"], hiddenInObjectView: false },
]);

export const INHERITABLE_PARAM_KEYS: readonly InheritableParamKey[] = Object.freeze([
  "modeling_mode",
  "quantize_colors",
  "quantize_colors_unlocked",
  "enable_cleanup",
  "hue_enable",
  "use_lut_constrained",
  "auto_dynamic_range",
  "high_precision_3d_preview",
  "chroma_gate",
  "svg_pixels_per_mm",
  "svg_hole_compensation_enabled",
  "svg_hole_max_area_mm2",
  "svg_hole_max_width_mm",
  "enable_outline",
  "outline_width",
]);

export const DEFAULT_INHERITABLE_OBJECT_SETTINGS: Readonly<InheritableObjectSettings> = Object.freeze({
  modeling_mode: "high-fidelity",
  quantize_colors: 48,
  quantize_colors_unlocked: false,
  enable_cleanup: true,
  hue_enable: false,
  use_lut_constrained: false,
  auto_dynamic_range: false,
  high_precision_3d_preview: false,
  chroma_gate: 15,
  svg_pixels_per_mm: 10,
  svg_hole_compensation_enabled: false,
  svg_hole_max_area_mm2: 0.5,
  svg_hole_max_width_mm: 0.5,
  enable_outline: false,
  outline_width: 2.0,
});

export const DEFAULT_PLATE_VIEW_DISPLAY: Readonly<PlateViewDisplaySettings> = Object.freeze({
  backgroundColor: null,
  opacity: 1,
});

export type ParamValueSource = "global" | "override";

export interface EffectiveObjectParamsResolution {
  objectId: string;
  values: InheritableObjectSettings;
  sources: Record<InheritableParamKey, ParamValueSource>;
  overrideKeys: InheritableParamKey[];
  hasOverrides: boolean;
  viewDisplay: PlateViewDisplaySettings;
}

const HEX_COLOR_RE = /^#[0-9a-fA-F]{6}$/;

export function normalizePlateViewDisplay(
  viewDisplay?: Partial<PlateViewDisplaySettings> | null,
): PlateViewDisplaySettings {
  const rawBg = viewDisplay?.backgroundColor;
  const backgroundColor =
    typeof rawBg === "string" && HEX_COLOR_RE.test(rawBg.trim())
      ? rawBg.trim().toLowerCase()
      : null;
  const rawOpacity = viewDisplay?.opacity;
  const opacity =
    typeof rawOpacity === "number" && Number.isFinite(rawOpacity)
      ? Math.min(1, Math.max(0.1, Number(rawOpacity.toFixed(2))))
      : DEFAULT_PLATE_VIEW_DISPLAY.opacity;
  return { backgroundColor, opacity };
}

/**
 * Extract the inheritable parameter values stored directly on a legacy or
 * initialized ObjectDocument (before applying plate-level inheritance).
 */
export function extractRawInheritableFromObject(
  object: ObjectDocument,
): Partial<InheritableObjectSettings> {
  const base = object.converterSettings?.base;
  const result: Partial<InheritableObjectSettings> = {
    enable_outline: object.outline.enabled,
    outline_width: object.outline.widthMm,
  };
  if (base) {
    if (typeof base.modeling_mode === "string") result.modeling_mode = base.modeling_mode;
    if (typeof base.quantize_colors === "number") result.quantize_colors = base.quantize_colors;
    if (typeof base.quantize_colors_unlocked === "boolean") {
      result.quantize_colors_unlocked = base.quantize_colors_unlocked;
    }
    if (typeof base.enable_cleanup === "boolean") result.enable_cleanup = base.enable_cleanup;
    if (typeof base.hue_enable === "boolean") result.hue_enable = base.hue_enable;
    if (typeof base.use_lut_constrained === "boolean") {
      result.use_lut_constrained = base.use_lut_constrained;
    }
    if (typeof base.auto_dynamic_range === "boolean") {
      result.auto_dynamic_range = base.auto_dynamic_range;
    }
    if (typeof base.high_precision_3d_preview === "boolean") {
      result.high_precision_3d_preview = base.high_precision_3d_preview;
    }
    if (typeof base.chroma_gate === "number") result.chroma_gate = base.chroma_gate;
    if (typeof base.svg_pixels_per_mm === "number") {
      result.svg_pixels_per_mm = base.svg_pixels_per_mm;
    }
    if (typeof base.svg_hole_compensation_enabled === "boolean") {
      result.svg_hole_compensation_enabled = base.svg_hole_compensation_enabled;
    }
    if (typeof base.svg_hole_max_area_mm2 === "number") {
      result.svg_hole_max_area_mm2 = base.svg_hole_max_area_mm2;
    }
    if (typeof base.svg_hole_max_width_mm === "number") {
      result.svg_hole_max_width_mm = base.svg_hole_max_width_mm;
    }
  }
  return result;
}

/**
 * Resolve complete plate global defaults, falling back cleanly for legacy
 * projects created before P16 introduced `plate.globalObjectDefaults`.
 */
export function resolvePlateGlobalDefaults(
  plate: PlatePlan,
  fallbackObject?: ObjectDocument,
): InheritableObjectSettings {
  const fromPlate = plate.globalObjectDefaults;
  const fromFallback = !fromPlate && fallbackObject ? extractRawInheritableFromObject(fallbackObject) : undefined;
  const resolved = { ...DEFAULT_INHERITABLE_OBJECT_SETTINGS };
  for (const key of INHERITABLE_PARAM_KEYS) {
    if (fromPlate && fromPlate[key] !== undefined) {
      (resolved as Record<string, unknown>)[key] = fromPlate[key];
    } else if (fromFallback && fromFallback[key] !== undefined) {
      (resolved as Record<string, unknown>)[key] = fromFallback[key];
    }
  }
  return resolved;
}

/**
 * Authoritative pure resolver for a single object against its plate.
 *
 * Precedence:
 * 1. If `plate.globalObjectDefaults` is present (P16+ project):
 *    - Explicit `object.parameterOverrides[key]` wins (`source: "override"`).
 *    - Otherwise `plate.globalObjectDefaults[key]` (or canonical default) wins (`source: "global"`).
 * 2. If `plate.globalObjectDefaults` is absent (pre-P16 legacy `.samina.json`):
 *    - Preserves the object's stored `converterSettings.base` & `outline` values
 *      so upgrading/opening old projects never silently alters effective parameters.
 */
export function resolveEffectiveObjectParamsForObject(
  object: ObjectDocument,
  plate: PlatePlan,
): EffectiveObjectParamsResolution {
  const hasScopedGlobal = plate.globalObjectDefaults !== undefined;
  const globalDefaults = resolvePlateGlobalDefaults(plate, hasScopedGlobal ? undefined : object);
  const rawLegacy = hasScopedGlobal ? undefined : extractRawInheritableFromObject(object);
  const overrides = object.parameterOverrides;

  const values = { ...globalDefaults };
  const sources = {} as Record<InheritableParamKey, ParamValueSource>;
  const overrideKeys: InheritableParamKey[] = [];

  for (const key of INHERITABLE_PARAM_KEYS) {
    if (overrides && Object.prototype.hasOwnProperty.call(overrides, key) && overrides[key] !== undefined) {
      (values as Record<string, unknown>)[key] = overrides[key];
      sources[key] = "override";
      overrideKeys.push(key);
    } else if (!hasScopedGlobal && rawLegacy && rawLegacy[key] !== undefined) {
      (values as Record<string, unknown>)[key] = rawLegacy[key];
      sources[key] = "global";
    } else {
      sources[key] = "global";
    }
  }

  return {
    objectId: object.id,
    values,
    sources,
    overrideKeys,
    hasOverrides: overrideKeys.length > 0,
    viewDisplay: normalizePlateViewDisplay(plate.viewDisplay),
  };
}

/**
 * Authoritative pure resolver by `(document, objectId)`.
 */
export function resolveEffectiveObjectParams(
  document: Pick<ProjectDocument, "plate" | "objects">,
  objectId: string,
): EffectiveObjectParamsResolution {
  const object = document.objects.find((item) => item.id === objectId);
  if (!object) {
    throw new Error(`Object not found: ${objectId}`);
  }
  return resolveEffectiveObjectParamsForObject(object, document.plate);
}

/**
 * Losslessly migrate a legacy pre-P16 ProjectDocument into explicit
 * `plate.globalObjectDefaults` + minimal per-object `parameterOverrides`.
 *
 * Invariant: for every object in the document, `resolveEffectiveObjectParams`
 * produces identical `values` before and after migration.
 */
export function migrateLegacyProjectScopedSettings(document: ProjectDocument): ProjectDocument {
  if (document.plate.globalObjectDefaults !== undefined) {
    return document;
  }
  const next = structuredClone(document);
  const baselineObject = next.objects[0];
  const baseline = resolvePlateGlobalDefaults(next.plate, baselineObject);
  next.plate.globalObjectDefaults = baseline;

  for (const object of next.objects) {
    const raw = extractRawInheritableFromObject(object);
    const overrides: Partial<InheritableObjectSettings> = {};
    for (const key of INHERITABLE_PARAM_KEYS) {
      if (raw[key] !== undefined && !Object.is(raw[key], baseline[key])) {
        (overrides as Record<string, unknown>)[key] = raw[key];
      }
    }
    if (Object.keys(overrides).length > 0) {
      object.parameterOverrides = overrides;
    } else {
      delete object.parameterOverrides;
    }
  }
  return next;
}

/**
 * Apply resolved inheritable values onto an ObjectDocument's mirror fields
 * (`outline` and `converterSettings.base`) so all geometry/bounds/legacy readers
 * remain synchronized with the effective parameter resolution.
 */
function buildSyncedObjectChanges(
  object: ObjectDocument,
  resolved: InheritableObjectSettings,
  nextOverrides: Partial<InheritableObjectSettings> | undefined,
): ObjectChanges {
  const changes: ObjectChanges = {
    outline: {
      ...object.outline,
      enabled: resolved.enable_outline,
      widthMm: resolved.outline_width,
    },
    parameterOverrides:
      nextOverrides && Object.keys(nextOverrides).length > 0 ? { ...nextOverrides } : undefined,
  };
  if (object.converterSettings) {
    const base = structuredClone(object.converterSettings.base);
    base.modeling_mode = resolved.modeling_mode;
    base.quantize_colors = resolved.quantize_colors;
    base.quantize_colors_unlocked = resolved.quantize_colors_unlocked;
    base.enable_cleanup = resolved.enable_cleanup;
    base.hue_enable = resolved.hue_enable;
    base.use_lut_constrained = resolved.use_lut_constrained;
    base.auto_dynamic_range = resolved.auto_dynamic_range;
    base.high_precision_3d_preview = resolved.high_precision_3d_preview;
    base.chroma_gate = resolved.chroma_gate;
    base.svg_pixels_per_mm = resolved.svg_pixels_per_mm;
    base.svg_hole_compensation_enabled = resolved.svg_hole_compensation_enabled;
    base.svg_hole_max_area_mm2 = resolved.svg_hole_max_area_mm2;
    base.svg_hole_max_width_mm = resolved.svg_hole_max_width_mm;
    changes.converterSettings = {
      ...object.converterSettings,
      base,
    };
  }
  return changes;
}

/**
 * Build a single atomic, undoable command that updates plate global inheritable
 * defaults and propagates the new values to every object that does not override
 * those keys (including pending objects, preserving their inheritance).
 */
export function buildSetGlobalObjectDefaultsCommand(
  document: ProjectDocument,
  patch: Partial<InheritableObjectSettings>,
): ProjectCommand {
  const baseDoc =
    document.plate.globalObjectDefaults === undefined
      ? migrateLegacyProjectScopedSettings(document)
      : document;
  const currentGlobals = resolvePlateGlobalDefaults(baseDoc.plate);
  const nextGlobals: InheritableObjectSettings = { ...currentGlobals };
  for (const key of INHERITABLE_PARAM_KEYS) {
    if (Object.prototype.hasOwnProperty.call(patch, key) && patch[key] !== undefined) {
      (nextGlobals as unknown as Record<string, unknown>)[key] = patch[key];
    }
  }
  const nextPlate: PlatePlan = {
    ...baseDoc.plate,
    globalObjectDefaults: nextGlobals,
  };
  const commands: ProjectCommand[] = [{ type: "set-plate", plate: nextPlate }];
  for (const object of baseDoc.objects) {
    const resolved = resolveEffectiveObjectParamsForObject(object, nextPlate);
    commands.push({
      type: "edit-object",
      objectId: object.id,
      changes: buildSyncedObjectChanges(object, resolved.values, object.parameterOverrides),
    });
  }
  return { type: "transaction", commands };
}

/**
 * Build a single atomic, undoable command that sets one or more explicit
 * per-object parameter overrides without affecting plate globals or other objects.
 */
export function buildSetObjectParameterOverrideCommand(
  document: ProjectDocument,
  objectId: string,
  patch: Partial<InheritableObjectSettings>,
): ProjectCommand {
  const baseDoc =
    document.plate.globalObjectDefaults === undefined
      ? migrateLegacyProjectScopedSettings(document)
      : document;
  const object = baseDoc.objects.find((item) => item.id === objectId);
  if (!object) {
    throw new Error(`Object not found: ${objectId}`);
  }
  const nextOverrides: Partial<InheritableObjectSettings> = {
    ...(object.parameterOverrides ?? {}),
  };
  for (const key of INHERITABLE_PARAM_KEYS) {
    if (Object.prototype.hasOwnProperty.call(patch, key) && patch[key] !== undefined) {
      (nextOverrides as Record<string, unknown>)[key] = patch[key];
    }
  }
  const candidateObject: ObjectDocument = {
    ...object,
    parameterOverrides: nextOverrides,
  };
  const resolved = resolveEffectiveObjectParamsForObject(candidateObject, baseDoc.plate);
  const commands: ProjectCommand[] = [];
  if (document.plate.globalObjectDefaults === undefined) {
    commands.push({ type: "set-plate", plate: baseDoc.plate });
    for (const peer of baseDoc.objects) {
      if (peer.id !== objectId && peer.parameterOverrides) {
        commands.push({
          type: "edit-object",
          objectId: peer.id,
          changes: { parameterOverrides: peer.parameterOverrides },
        });
      }
    }
  }
  commands.push({
    type: "edit-object",
    objectId,
    changes: buildSyncedObjectChanges(object, resolved.values, nextOverrides),
  });
  return commands.length === 1 ? commands[0] : { type: "transaction", commands };
}

/**
 * Build a single atomic, undoable command that clears explicit overrides on an
 * object (specific keys or all keys), immediately restoring inheritance from
 * `plate.globalObjectDefaults`.
 */
export function buildClearObjectParameterOverrideCommand(
  document: ProjectDocument,
  objectId: string,
  keys?: readonly InheritableParamKey[],
): ProjectCommand {
  const object = document.objects.find((item) => item.id === objectId);
  if (!object) {
    throw new Error(`Object not found: ${objectId}`);
  }
  const nextOverrides: Partial<InheritableObjectSettings> = keys
    ? { ...(object.parameterOverrides ?? {}) }
    : {};
  if (keys) {
    for (const key of keys) {
      delete nextOverrides[key];
    }
  }
  const normalizedOverrides =
    Object.keys(nextOverrides).length > 0 ? nextOverrides : undefined;
  const candidateObject: ObjectDocument = {
    ...object,
    parameterOverrides: normalizedOverrides,
  };
  const resolved = resolveEffectiveObjectParamsForObject(candidateObject, document.plate);
  return {
    type: "edit-object",
    objectId,
    changes: buildSyncedObjectChanges(object, resolved.values, normalizedOverrides),
  };
}

/**
 * Build a single atomic, undoable command to update global-only viewport display
 * settings (background color, preview opacity).
 */
export function buildSetPlateViewDisplayCommand(
  document: ProjectDocument,
  patch: Partial<PlateViewDisplaySettings>,
): ProjectCommand {
  const current = normalizePlateViewDisplay(document.plate.viewDisplay);
  const nextDisplay = normalizePlateViewDisplay({
    backgroundColor:
      patch.backgroundColor !== undefined ? patch.backgroundColor : current.backgroundColor,
    opacity: patch.opacity !== undefined ? patch.opacity : current.opacity,
  });
  return {
    type: "set-plate",
    plate: {
      ...document.plate,
      viewDisplay: nextDisplay,
    },
  };
}
