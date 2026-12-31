import { fitsPlate, objectBounds } from "./document";
import type { ObjectDocument, ObjectTransform, ProjectCommand, ProjectDocument } from "./types";

/** Bounds overlap is a conservative warning, not a claim that the exact silhouettes intersect. */
export function inspectLayout(document: ProjectDocument) {
  const placed = document.objects.filter(object => object.placement === "plate");
  const outsidePlate = placed.filter(object => !fitsPlate(object, document.plate)).map(object => object.id);
  const overlappingBounds: [string, string][] = [];
  const bounds = placed.map(objectBounds);
  for (let i = 0; i < placed.length; i++) {
    for (let j = i + 1; j < placed.length; j++) {
      if (bounds[i].minX < bounds[j].maxX && bounds[j].minX < bounds[i].maxX &&
          bounds[i].minY < bounds[j].maxY && bounds[j].minY < bounds[i].maxY) {
        overlappingBounds.push([placed[i].id, placed[j].id]);
      }
    }
  }
  return { outsidePlate, overlappingBounds };
}

/** Resolve a user's size edit once, using the stored ratio rather than rounded UI values. */
export function transformCommand(object: ObjectDocument, patch: Partial<ObjectTransform>): ProjectCommand {
  const transform = { ...object.transform, ...patch };
  if (transform.lockAspectRatio) {
    const ratio = object.transform.widthMm / object.transform.heightMm;
    if (patch.widthMm !== undefined && patch.heightMm === undefined) transform.heightMm = patch.widthMm / ratio;
    else if (patch.heightMm !== undefined && patch.widthMm === undefined) transform.widthMm = patch.heightMm * ratio;
    else if (patch.widthMm !== undefined && patch.heightMm !== undefined &&
      Math.abs(patch.widthMm / patch.heightMm - ratio) > 1e-9 * Math.max(1, ratio)) {
      throw new Error("Unlock the aspect ratio before changing both dimensions independently");
    }
  }
  return { type: "edit-object", objectId: object.id, changes: { transform } };
}

/** Conservative shelf packing of rotated, outlined bounds. Never resize or rotate artwork. */
export function arrangeCommand(document: ProjectDocument, gapMm: number): ProjectCommand {
  if (!Number.isFinite(gapMm) || gapMm < 0) throw new Error("Invalid layout gap");
  const entries = document.objects.filter(object => object.placement === "plate")
    .map((object, index) => ({ object, index, bounds: objectBounds(object) }))
    .sort((a, b) => b.bounds.heightMm - a.bounds.heightMm || a.index - b.index);
  const shelves: { y: number; height: number; nextX: number }[] = [];
  const commands: ProjectCommand[] = [];
  const failed: string[] = [];
  for (const { object, bounds } of entries) {
    if (bounds.widthMm > document.plate.widthMm || bounds.heightMm > document.plate.heightMm) {
      failed.push(object.name); continue;
    }
    let shelf = shelves.find(row => bounds.heightMm <= row.height && row.nextX + bounds.widthMm <= document.plate.widthMm);
    if (!shelf) {
      const previous = shelves.at(-1);
      const y = previous ? previous.y + previous.height + gapMm : 0;
      if (y + bounds.heightMm > document.plate.heightMm) { failed.push(object.name); continue; }
      shelf = { y, height: bounds.heightMm, nextX: 0 };
      shelves.push(shelf);
    }
    commands.push({ type: "edit-object", objectId: object.id, changes: { placement: "plate", transform: {
      ...object.transform, xMm: shelf.nextX + bounds.widthMm / 2, yMm: shelf.y + bounds.heightMm / 2,
    } } });
    shelf.nextX += bounds.widthMm + gapMm;
  }
  if (failed.length) throw new Error(`Could not place these objects without resizing: ${failed.join(", ")}`);
  return { type: "transaction", commands };
}
