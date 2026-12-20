import type { BackingRow, MeasurementConflict, MeasurementRecord } from "../workshop/v3/hostApi";
import apiClient from "./client";

export async function readMeasurementRecords(signal: AbortSignal) {
  // The library reads all sources. Plugin host queries stay scoped to their own module.
  const base = "/workshop/v1/v3";
  async function read<T>(path: string, field = "records"): Promise<T[]> {
    const { data } = await apiClient.get(`${base}/${path}`, { signal });
    if (!Array.isArray(data[field])) throw new Error(path);
    return data[field];
  }
  const [backings, inbox, conflicts, validations] = await Promise.allSettled([
    read<BackingRow>("backings", "backings"),
    read<MeasurementRecord>("measurements/inbox"),
    read<MeasurementConflict>("measurements/conflicts"),
    read<MeasurementRecord>("recipe-validations"),
  ]);
  if (backings.status === "fulfilled") {
    // Keep both sides together even when the store returns interleaved drafts and remeasurements.
    const pairKey = (row: BackingRow) => row.backing_ref?.white.revision ?? row.revision;
    backings.value.sort((a, b) => Number(a.draft) - Number(b.draft)
      || pairKey(a).localeCompare(pairKey(b)) || b.side.localeCompare(a.side));
  }
  return { backings, inbox, conflicts, validations };
}
