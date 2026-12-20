import type { BackingRow, MeasurementConflict, MeasurementRecord } from "../workshop/v3/hostApi";
import apiClient from "./client";

function isValidBackingVersion(value: unknown): boolean {
  if (!value || typeof value !== "object") return false;
  const v = value as Record<string, unknown>;
  return typeof v.id === "string" && v.id.length > 0 && typeof v.revision === "string" && v.revision.length > 0;
}

function isValidBackingRow(value: unknown): value is BackingRow {
  if (!value || typeof value !== "object") return false;
  const row = value as Record<string, unknown>;
  if (
    typeof row.id !== "string"
    || typeof row.revision !== "string"
    || (row.side !== "white" && row.side !== "black")
    || typeof row.thickness_mm !== "number"
    || !Number.isFinite(row.thickness_mm)
    || !row.optics
    || typeof row.optics !== "object"
    || typeof (row.optics as Record<string, unknown>).channel_kind !== "string"
    || typeof (row.optics as Record<string, unknown>).geometry !== "string"
    || !Array.isArray(row.reflectance_ratio)
    || row.reflectance_ratio.length === 0
  ) {
    return false;
  }
  for (let i = 0; i < row.reflectance_ratio.length; i += 1) {
    const item = row.reflectance_ratio[i];
    if (typeof item !== "number" || !Number.isFinite(item)) return false;
  }
  if (row.backing_ref != null) {
    if (typeof row.backing_ref !== "object") return false;
    const pair = row.backing_ref as Record<string, unknown>;
    if (!isValidBackingVersion(pair.white) || !isValidBackingVersion(pair.black)) return false;
  }
  return true;
}

export async function readMeasurementRecords(signal: AbortSignal) {
  // The library reads all sources. Plugin host queries stay scoped to their own module.
  const base = "/workshop/v1/v3";
  async function read<T>(path: string, field = "records"): Promise<T[]> {
    const { data } = await apiClient.get(`${base}/${path}`, { signal });
    if (!Array.isArray(data[field])) throw new Error(path);
    return data[field];
  }
  async function readBackings(): Promise<BackingRow[]> {
    const rows = await read<unknown>("backings", "backings");
    if (!rows.every(isValidBackingRow)) {
      throw new Error("backings");
    }
    const sorted = [...rows];
    // Keep both sides together even when the store returns interleaved drafts and remeasurements.
    const pairKey = (row: BackingRow) => row.backing_ref?.white.revision ?? row.revision;
    sorted.sort((a, b) => Number(Boolean(a.draft)) - Number(Boolean(b.draft))
      || pairKey(a).localeCompare(pairKey(b)) || b.side.localeCompare(a.side));
    return sorted;
  }
  const [backings, inbox, conflicts, validations] = await Promise.allSettled([
    readBackings(),
    read<MeasurementRecord>("measurements/inbox"),
    read<MeasurementConflict>("measurements/conflicts"),
    read<MeasurementRecord>("recipe-validations"),
  ]);
  return { backings, inbox, conflicts, validations };
}
