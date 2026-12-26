import type { ObjectChanges, ObjectDocument, PlatePlan, ProjectCommand, ProjectDocument } from "./types";

function positive(value: number, field: string): void {
  if (!Number.isFinite(value) || value <= 0) throw new Error(`Invalid ${field}`);
}

function unique(ids: string[], field: string): void {
  if (ids.some(id => !id.trim()) || new Set(ids).size !== ids.length) {
    throw new Error(`Invalid or duplicate ${field}`);
  }
}

function jsonValue(value: unknown, depth = 0): boolean {
  if (depth > 64) return false;
  if (value === null || typeof value === "string" || typeof value === "boolean") return true;
  if (typeof value === "number") return Number.isFinite(value);
  if (Array.isArray(value)) return value.every(item => jsonValue(item, depth + 1));
  if (value && typeof value === "object" && Object.getPrototypeOf(value) === Object.prototype) {
    return Object.values(value).every(item => jsonValue(item, depth + 1));
  }
  return false;
}

export function validatePlate(plate: PlatePlan): void {
  positive(plate.widthMm, "plate width");
  positive(plate.heightMm, "plate height");
  unique(plate.materialSlots.map(slot => slot.id), "material slot");
  if (!["bottom-to-top", "top-to-bottom"].includes(plate.stackingDirection) ||
      plate.materialSlots.some(slot =>
        !slot.profileId ||
        !slot.profileVersion ||
        (slot.directoryName !== undefined && !slot.directoryName.trim()) ||
        (slot.opticalFingerprint !== undefined && typeof slot.opticalFingerprint !== "string")) ||
      (plate.recipeLibraryVersion !== null && typeof plate.recipeLibraryVersion !== "string") ||
      Object.values(plate.presets).some(value => value !== null && typeof value !== "string")) {
    throw new Error("Invalid plate material or preset reference");
  }
  const boundaries = plate.zBoundariesUm;
  if (boundaries.length === 1 || (boundaries.length > 0 && boundaries[0] !== 0)) {
    throw new Error("Z boundaries must start at zero and contain at least one layer");
  }
  boundaries.forEach((z, index) => {
    if (!Number.isSafeInteger(z) || z < 0 || (index > 0 && z <= boundaries[index - 1])) {
      throw new Error("Z boundaries must be increasing integer micrometres");
    }
  });
  if (plate.globalObjectDefaults !== undefined) {
    if (
      !plate.globalObjectDefaults ||
      Array.isArray(plate.globalObjectDefaults) ||
      typeof plate.globalObjectDefaults !== "object" ||
      !jsonValue(plate.globalObjectDefaults)
    ) {
      throw new Error("Invalid plate global object defaults");
    }
  }
  if (plate.viewDisplay !== undefined) {
    const vd = plate.viewDisplay;
    if (
      !vd ||
      typeof vd !== "object" ||
      (vd.backgroundColor !== null &&
        (typeof vd.backgroundColor !== "string" || !/^#[a-fA-F0-9]{6}$/.test(vd.backgroundColor))) ||
      typeof vd.opacity !== "number" ||
      !Number.isFinite(vd.opacity) ||
      vd.opacity < 0.1 ||
      vd.opacity > 1
    ) {
      throw new Error("Invalid plate view display settings");
    }
  }
}

export function validateDocument(document: ProjectDocument): void {
  if (document.format !== "samina-project" || document.schemaVersion !== 1 || !document.id.trim()) {
    throw new Error("Unsupported project document");
  }
  validatePlate(document.plate);
  if (typeof document.name !== "string") throw new Error("Invalid project name");
  unique(document.sources.map(source => source.id), "source ID");
  unique(document.objects.map(object => object.id), "object ID");
  for (const source of document.sources) {
    if (!["svg", "raster"].includes(source.kind) || typeof source.filename !== "string" || typeof source.mimeType !== "string") {
      throw new Error("Invalid source metadata");
    }
    positive(source.width, "source width");
    positive(source.height, "source height");
    if (!/^[a-f0-9]{64}$/.test(source.sha256) || !Number.isSafeInteger(source.byteLength) || source.byteLength < 0) {
      throw new Error("Invalid source content identity");
    }
    if (source.viewport) {
      positive(source.viewport.width, "viewport width");
      positive(source.viewport.height, "viewport height");
      if (!Number.isFinite(source.viewport.x) || !Number.isFinite(source.viewport.y)) throw new Error("Invalid viewport origin");
    }
  }
  const sourceIds = new Set(document.sources.map(source => source.id));
  for (const object of document.objects) {
    if (typeof object.name !== "string" || !["plate", "pending"].includes(object.placement) ||
        typeof object.transform.lockAspectRatio !== "boolean" || typeof object.outline.enabled !== "boolean" ||
        (object.editorCheckpointAssetId !== null && typeof object.editorCheckpointAssetId !== "string") ||
        !object.toolDrafts || Array.isArray(object.toolDrafts) || typeof object.toolDrafts !== "object" || !jsonValue(object.toolDrafts)) {
      throw new Error("Invalid object metadata or tool draft");
    }
    if (!sourceIds.has(object.sourceId)) throw new Error("Missing object source");
    positive(object.transform.widthMm, "object width");
    positive(object.transform.heightMm, "object height");
    for (const value of [object.transform.xMm, object.transform.yMm, object.transform.rotationDeg]) {
      if (!Number.isFinite(value)) throw new Error("Invalid object transform");
    }
    if (!Number.isFinite(object.outline.widthMm) || object.outline.widthMm < 0 ||
        (object.outline.innerWidthMm !== undefined && (!Number.isFinite(object.outline.innerWidthMm) || object.outline.innerWidthMm < 0))) {
      throw new Error("Invalid outline width");
    }
    if (!object.workingImage.assetId || !Number.isSafeInteger(object.workingImage.revision) || object.workingImage.revision < 0) {
      throw new Error("Invalid working image identity");
    }
    if (object.parameterOverrides !== undefined) {
      if (
        !object.parameterOverrides ||
        Array.isArray(object.parameterOverrides) ||
        typeof object.parameterOverrides !== "object" ||
        !jsonValue(object.parameterOverrides)
      ) {
        throw new Error("Invalid object parameter overrides");
      }
    }
    unique(object.colorEdits.map(edit => edit.id), "color edit ID");
    for (const edit of object.colorEdits) {
      if (typeof edit.enabled !== "boolean" || !["working-pixels", "svg-source"].includes(edit.coordinateSpace) ||
          !["target", "recipe"].includes(edit.constraint.kind) ||
          (edit.constraint.kind === "recipe" && !edit.constraint.recipeId)) {
        throw new Error("Invalid color constraint");
      }
      if (!edit.maskAssetId || edit.sourceRevision !== object.workingImage.revision) {
        throw new Error("Color mask must be mapped to the current working image revision");
      }
      if (edit.constraint.kind === "target" && !/^#[a-fA-F0-9]{6}$/.test(edit.constraint.hex)) {
        throw new Error("Invalid target color");
      }
    }
  }
}

/** Bounding-box check includes rotation and outline; does not move artwork. */
export function objectBounds(object: ObjectDocument) {
  const radians = (object.transform.rotationDeg % 360) * Math.PI / 180;
  const outline = object.outline.enabled ? 2 * object.outline.widthMm : 0;
  const w = object.transform.widthMm + outline;
  const h = object.transform.heightMm + outline;
  // Cardinal rotations must not manufacture a tiny out-of-bed overhang.
  const cos = Math.abs(Math.cos(radians)) < Number.EPSILON ? 0 : Math.abs(Math.cos(radians));
  const sin = Math.abs(Math.sin(radians)) < Number.EPSILON ? 0 : Math.abs(Math.sin(radians));
  const halfWidth = (cos * w + sin * h) / 2;
  const halfHeight = (sin * w + cos * h) / 2;
  return { minX: object.transform.xMm - halfWidth, minY: object.transform.yMm - halfHeight,
    maxX: object.transform.xMm + halfWidth, maxY: object.transform.yMm + halfHeight,
    widthMm: halfWidth * 2, heightMm: halfHeight * 2 };
}

export function fitsPlate(object: ObjectDocument, plate: PlatePlan): boolean {
  const bounds = objectBounds(object);
  return bounds.minX >= 0 && bounds.minY >= 0 && bounds.maxX <= plate.widthMm && bounds.maxY <= plate.heightMm;
}

export function createProject(id: string, name: string, plate: PlatePlan): ProjectDocument {
  const document: ProjectDocument = {
    format: "samina-project", schemaVersion: 1, id, name, sources: [], objects: [],
    plate: structuredClone(plate),
  };
  validateDocument(document);
  return document;
}

function applyObjectChanges(object: ObjectDocument, changes: ObjectChanges): void {
  Object.assign(object, structuredClone(changes));
}

/** Pure, atomic command application. Rejected commands never alter the input. */
export function applyProjectCommand(document: ProjectDocument, command: ProjectCommand): ProjectDocument {
  if (command.type === "transaction") {
    const result = command.commands.reduce(applyProjectCommand, document);
    return JSON.stringify(result) === JSON.stringify(document) ? document : result;
  }
  const next = structuredClone(document);
  switch (command.type) {
    case "import":
      next.sources.push(...structuredClone(command.sources));
      next.objects.push(...structuredClone(command.objects));
      break;
    case "edit-object": {
      const object = next.objects.find(item => item.id === command.objectId);
      if (!object) throw new Error("Object no longer exists");
      applyObjectChanges(object, command.changes);
      break;
    }
    case "replace-object-source": {
      const object = next.objects.find(item => item.id === command.objectId);
      if (!object) throw new Error("Object no longer exists");
      if (!next.sources.some(src => src.id === command.source.id)) {
        next.sources.push(structuredClone(command.source));
      }
      object.sourceId = command.source.id;
      applyObjectChanges(object, command.changes);
      break;
    }
    case "duplicate": {
      const original = next.objects.find(item => item.id === command.objectId);
      if (!original) throw new Error("Object no longer exists");
      const copy = structuredClone(original);
      copy.id = command.newId;
      copy.transform.xMm += 5;
      copy.transform.yMm += 5;
      if (!fitsPlate(copy, next.plate)) copy.placement = "pending";
      next.objects.push(copy);
      break;
    }
    case "delete":
      if (!next.objects.some(item => item.id === command.objectId)) return document;
      next.objects = next.objects.filter(item => item.id !== command.objectId);
      break;
    case "set-plate":
      next.plate = structuredClone(command.plate);
      break;
    case "rename":
      next.name = command.name;
      break;
  }
  validateDocument(next);
  return JSON.stringify(next) === JSON.stringify(document) ? document : next;
}
