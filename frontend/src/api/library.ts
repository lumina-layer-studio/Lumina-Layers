import apiClient from "./client";
import type { LibraryDeliverySummary, SlicerLaunchResponse } from "./types";

export interface LibraryStatusResponse {
  enabled: boolean;
  mode?: "disabled" | "managed" | "standalone";
  protocol?: string | null;
  schema_version?: number | null;
  library_id?: string | null;
  works_count: number;
  assets_count: number;
  managed_objects_count: number;
  managed_objects_bytes: number;
  deliveries_count: number;
  pending_count: number;
}

export interface LibraryArchiveRequest {
  download_url?: string;
  file_path?: string;
  op_id?: string;
  title?: string;
  mode?: string;
  work_id?: string;
  task_id?: string;
  project_id?: string;
  revision_id?: string;
  base_revision_id?: string;
  dirty_draft?: boolean;
  format_hint?: string;
  kind?: "model" | "project" | "image" | "attachment";
  summary?: Record<string, unknown>;
}

export interface LibraryDeliveryResponse {
  status: "success" | "error";
  message: string;
  delivery?: LibraryDeliverySummary | null;
}

export interface LibraryWorkItem {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  pinned: boolean;
  version_count: number;
  delivery_count: number;
  latest: {
    asset_id: string;
    kind: string;
    format: string;
    mode: string;
    via: string | null;
    dispatch_state: string | null;
    slicer: string | null;
    last_delivered_at: string | null;
    ownership: "managed" | "external" | null;
    size: number | null;
    sha256: string | null;
    thumbnail_relpath: string | null;
    summary: Record<string, unknown>;
  } | null;
}

export interface LibraryWorksListResponse {
  items: LibraryWorkItem[];
  has_more: boolean;
  next_cursor: { pinned: number; updated_at: string; id: string } | null;
}

export interface LibraryReopenSlicerRequest {
  asset_id: string;
  slicer_id: string;
  slicer_path?: string;
  op_id?: string;
}

/** 查询本地作品库桥接状态 */
export async function getLibraryStatus(): Promise<LibraryStatusResponse> {
  const response = await apiClient.get<LibraryStatusResponse>("/library/status");
  return response.data;
}

/** 显式将已生成产物存入本地作品库（不自动收录仅预览的中间产物） */
export async function archiveToLibrary(
  request: LibraryArchiveRequest
): Promise<LibraryDeliveryResponse> {
  const response = await apiClient.post<LibraryDeliveryResponse>(
    "/library/deliveries/archive",
    request
  );
  return response.data;
}

/** 游标分页查询本地作品库作品列表 */
export async function listLibraryWorks(params?: {
  limit?: number;
  cursor_pinned?: number;
  cursor_updated_at?: string;
  cursor_id?: string;
}): Promise<LibraryWorksListResponse> {
  const response = await apiClient.get<LibraryWorksListResponse>("/library/works", {
    params,
  });
  return response.data;
}

/** 通过受管 asset_id 重新在切片软件中打开隔离副本 */
export async function reopenLibraryAssetInSlicer(
  request: LibraryReopenSlicerRequest
): Promise<SlicerLaunchResponse> {
  const response = await apiClient.post<SlicerLaunchResponse>(
    "/library/slicer/reopen",
    request
  );
  return response.data;
}
