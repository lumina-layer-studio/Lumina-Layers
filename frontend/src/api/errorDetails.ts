import { tRuntime } from "../i18n/runtime";

export interface ConverterErrorMeta {
  code: string | null;
  statusCode: number | null;
  recoverable: boolean;
  action: "rerun_preview" | null;
  stage: string | null;
  requestId: string | null;
}

export function isApiTransportFailure(error: unknown): boolean {
  if (!isRecord(error)) return false;
  if (error.isAxiosError === true || error.name === "AbortError") return true;
  // Resource downloads attach the same HTTP response facts to ordinary Error objects.
  return isRecord(error.response) && (typeof error.response.status === "number" || error.response.status === null);
}

export function extractApiErrorMeta(error: unknown): ConverterErrorMeta {
  const response = isRecord(error) && isRecord(error.response) ? error.response : null;
  const data = response?.data ?? (isRecord(error) && ("detail" in error || "recoverable" in error) ? error : null);
  const detail = isRecord(data) && isRecord(data.detail) ? data.detail : isRecord(data) ? data : {};
  const code = detail.code ?? detail.error;
  const statusCode = typeof response?.status === "number" ? response.status : null;
  const retryableStatus = statusCode !== null && (statusCode < 500 || [502, 503, 504, 507].includes(statusCode));
  const disconnected = statusCode === null && (isApiTransportFailure(error) ||
    isGenericNoResponseErrorMessage(errorMessageFromUnknown(error)));
  const recoverable = (isRecord(data) && data.recoverable === true) ||
    (typeof detail.recoverable === "boolean" ? detail.recoverable : retryableStatus || disconnected);
  return {
    code: typeof code === "string" ? code : null,
    statusCode,
    recoverable,
    action: detail.action === "rerun_preview" ? "rerun_preview" : null,
    stage: typeof detail.stage === "string" ? detail.stage : null,
    requestId: getResponseHeaderValue(response?.headers, "x-request-id"),
  };
}

function isServerErrorStatus(statusCode: number | null): boolean {
  return typeof statusCode === "number" && statusCode >= 500;
}

const HTTP_REASON_PHRASES: Record<number, string> = {
  400: "bad request",
  401: "unauthorized",
  402: "payment required",
  403: "forbidden",
  404: "not found",
  405: "method not allowed",
  408: "request timeout",
  409: "conflict",
  413: "payload too large",
  415: "unsupported media type",
  422: "unprocessable entity",
  429: "too many requests",
  500: "internal server error",
  502: "bad gateway",
  503: "service unavailable",
  504: "gateway timeout",
};

export function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

const VALIDATION_FIELDS: Record<string, string> = {
  session_id: "api_field_preview_session", params: "api_field_parameters",
  target_width_mm: "basic_width", target_height_mm: "basic_height", spacer_thick: "basic_thickness",
  coating_height_mm: "conv_coating_height", color_layers: "basic_color_layers_label",
  material_layer_count: "basic_color_layers_label", color_mode: "basic_color_mode_label",
  layer_height_mm: "basic_layer_height_label", material_layer_height_mm: "basic_material_layer_height_label",
  backing_infill_density_percent: "basic_backing_infill_density",
};

function formatValidationDetails(details: unknown[]): string | null {
  const messages = details.flatMap((item) => {
    if (!isRecord(item)) return typeof item === "string" ? [item] : [];
    if (typeof item.msg !== "string") return [];
    const location = Array.isArray(item.loc) ? item.loc : [];
    const name = location.slice().reverse().find((part) => typeof part === "string" && part in VALIDATION_FIELDS);
    const field = tRuntime(name ? VALIDATION_FIELDS[name] : "api_validation_field");
    const type = String(item.type ?? "");
    if (type === "missing" || /^field required$/i.test(item.msg)) return [tRuntime("api_validation_required", { field })];
    if (["greater_than", "greater_than_equal", "less_than", "less_than_equal"].includes(type)) {
      const limit = item.msg.match(/(-?\d+(?:\.\d+)?(?:e[+-]?\d+)?)\s*$/i)?.[1];
      if (limit) return [tRuntime(`api_validation_${type}`, { field, limit })];
    }
    if (/^int_|valid integer|whole number/i.test(type) || /valid integer|whole number/i.test(item.msg)) {
      return [tRuntime("api_validation_integer", { field })];
    }
    if (/^(float_|decimal_|finite_number)/.test(type) || /valid number/i.test(item.msg)) {
      return [tRuntime("api_validation_number", { field })];
    }
    if (["enum", "literal_error", "bool_parsing", "bool_type"].includes(type)) {
      return [tRuntime("api_validation_choice", { field })];
    }
    if (/^Input should |^Input must |^Invalid JSON/i.test(item.msg)) return [tRuntime("api_validation_invalid", { field })];
    const message = translateKnownDetail(item.msg.replace(/^Value error,\s*/i, ""));
    // Older API versions supply custom domain messages without a validation type.
    return [!type && location.length ? `${location.join(".")}: ${message}` : message];
  });
  return messages.length ? messages.join(" ") : null;
}

// Keep the key until render so changing the interface language updates an existing error.
export const CARD_ERROR_KEYS: ReadonlyMap<string, string> = new Map([
  ["invalid_corner_points", "api_error_invalid_corner_points"],
  ["invalid_card_sampling", "api_error_invalid_card_sampling"],
  ["colorchecker_calibration_failed", "api_error_colorchecker_calibration_failed"],
  ["source_image_unreadable", "api_error_source_image_unreadable"],
]);

const STRUCTURED_DETAIL_TRANSLATION_KEYS: ReadonlyMap<string, string> = new Map([
  ...CARD_ERROR_KEYS,
  ["editor_project_export_failed", "api_error_editor_project_export_failed"],
  ["editor_project_invalid", "api_error_editor_project_invalid"],
  ["preview_worker_crashed", "api_error_preview_worker_crashed"],
  ["preview_session_expired", "api_error_preview_expired"],
  ["processing_timeout", "api_error_processing_timeout"],
  ["processing_worker_unavailable", "api_error_worker_unavailable"],
  ["processing_out_of_memory", "api_error_out_of_memory"],
  ["insufficient_storage", "api_error_storage_full"],
  ["file_permission_denied", "api_error_file_permission"],
  ["file_in_use", "api_error_file_in_use"],
  ["material_registry_catalog_missing", "api_error_registry_catalog_missing"],
  ["material_registry_unavailable", "api_error_registry_unavailable"],
  ["material_registry_proxy", "mat_sync_proxy_error"],
  ["lut_registry_proxy", "lut_sync_proxy_error"],
  ["material_registry_network", "mat_sync_network_error"],
  ["material_registry_timeout", "mat_sync_timeout_error"],
  ["material_sync_busy", "mat_sync_busy_error"],
  ["material_registry_package_invalid", "mat_sync_package_error"],
  ["material_registry_package_not_found", "mat_sync_entry_missing"],
  ["material_registry_entry_not_found", "mat_sync_entry_missing"],
  ["colorchecker_unavailable", "api_error_colorchecker_unavailable"],
  ["model_surface_selection_invalid", "api_error_surface_selection"],
  ["dynamic_material_preview_mismatch", "api_error_preview_expired"],
  ["model_surface_source_unavailable", "api_error_surface_source"],
  ["Source image is unavailable. Re-upload the image, run preview, and try again.", "api_error_source_reupload"],
  ["Color lookup data is unavailable. Re-select the LUT or materials, run preview, and try again.", "api_error_lut_reselect"],
  ["Surface model is unavailable. Re-upload the model, run preview, and try again.", "api_error_surface_source"],
  ["Surface overlay configuration is unavailable. Select a model surface, run preview, and try again.", "api_error_surface_selection"],
  ["Uploaded model file is unavailable.", "api_error_surface_source"],
  ["vectorizer_image_decode_failed", "vec.image_decode_failed"],
  ["vectorizer_empty_content", "vec.empty_content"],
  ["vectorizer_image_too_large", "vec.image_too_large"],
  ["vectorizer_image_too_small", "vec.image_too_small"],
  ["vectorizer_svg_input", "vec.svg_input_hint"],
  ["preview_cache_insufficient_storage", "api_error_preview_cache_insufficient_storage"],
  ["preview_cache_short_write", "api_error_preview_cache_short_write"],
  ["material_archive_unavailable", "api_error_material_archive_unavailable"],
  ["template_material_mapping", "api_error_template_material_mapping"],
  ["vector_native_requires_svg", "api_error_vector_native_requires_svg"],
  ["source_image_too_large", "api_error_source_image_too_large"],
  ["source_svg_invalid", "api_error_source_svg_invalid"],
  [
    "source_svg_no_renderable_geometry",
    "api_error_source_svg_no_renderable_geometry",
  ],
  ["model_surface_empty_geometry", "api_error_model_surface_empty_geometry"],
  ["model_surface_invalid_file", "api_error_model_surface_invalid_file"],
  [
    "model_surface_mesh_not_watertight",
    "api_error_model_surface_mesh_not_watertight",
  ],
  ["model_surface_mesh_not_volume", "api_error_model_surface_mesh_not_volume"],
  [
    "model_surface_thickness_unknown",
    "api_error_model_surface_thickness_unknown",
  ],
  [
    "model_surface_insufficient_thickness",
    "api_error_model_surface_insufficient_thickness",
  ],
  ["model_surface_boolean_failed", "api_error_model_surface_boolean_failed"],
  ["model_surface_artwork_no_overlap", "api_error_model_surface_artwork_no_overlap"],
  ["model_surface_no_planar_region", "api_error_model_surface_no_planar_region"],
  ["model_surface_area_too_small", "api_error_model_surface_area_too_small"],
  ["model_surface_invalid_face_index", "api_error_model_surface_invalid_face_index"],
  [
    "model_surface_multi_island_unsupported",
    "api_error_model_surface_multi_island_unsupported",
  ],
  [
    "model_surface_concavity_unsupported",
    "api_error_model_surface_concavity_unsupported",
  ],
  [
    "model_surface_selection_too_complex",
    "api_error_model_surface_selection_too_complex",
  ],
  ["The contribution server URL is invalid.", "community_err_invalid_url"],
  ["The material server returned invalid device credentials.", "community_err_invalid_credentials"],
  ["The contribution server has not been configured.", "community_err_unconfigured"],
  ["The revision archive exceeds the contribution limit.", "community_err_archive_too_large"],
  ["The material server could not be reached. Please retry.", "community_err_unreachable"],
  ["Reconnect your material account and try again.", "community_err_reconnect"],
  ["This material server needs the Studio community update.", "community_err_server_outdated"],
  ["The material server could not complete the request.", "community_err_request_failed"],
  ["The contribution server returned an invalid response.", "community_err_invalid_response"],
  ["Connect your existing material account first.", "community_err_connect_first"],
  ["Connect your community account.", "community_err_connect_first"],
  ["Open the contribution dialog in Lumina Studio.", "community_err_local_access"],
  ["Reconnect the original contribution account and reopen the form.", "community_err_wrong_account_form"],
  ["This revision does not belong to the connected account.", "community_err_not_owner"],
  ["The public activity snapshot could not be loaded.", "community_err_snapshot_failed"],
  ["Account activity could not be loaded.", "community_err_activity_failed"],
  ["The connected account changed. Try again.", "community_err_account_changed"],
  ["The connected account changed. Reopen the report.", "community_err_account_changed_report"],
  ["The connected account changed. Reopen the form and confirm attribution.", "community_err_account_changed_form"],
  ["Revise the submission before sending it for review again.", "community_err_revise_first"],
]);

const ERROR_STAGES = new Set(["preview", "export", "crop", "bed_preview", "large_format", "puzzle", "model_surface", "batch", "layer_images", "preview_3d", "preflight", "settings", "material_sync", "system", "api", "extractor", "calibration", "lut", "vectorizer", "workshop", "five_color", "slicer", "feedback", "project"]);

function translateKnownDetail(value: string): string {
  const trimmed = value.trim();
  const key = STRUCTURED_DETAIL_TRANSLATION_KEYS.get(trimmed);
  if (key) return tRuntime(key);
  if (/^Session (?:\S+ )?not found|^Project preview session expired|^(?:3D )?Preview (?:cache|data).*?(?:missing|unavailable|expired)|^Cached preview data is unavailable/i.test(trimmed)) {
    return tRuntime("api_error_preview_expired");
  }
  const legacyStage = {
    "Failed to generate bed preview": "bed_preview",
    "Image crop failed. Please retry or choose a different image.": "crop",
    "3MF generation failed. Re-run preview and try generating the model again.": "export",
    "Preview generation failed. Re-run preview and try again.": "preview",
    "3D preview could not be updated. Re-run preview and try again.": "preview_3d",
  }[trimmed];
  return legacyStage ? tRuntime("api_error_internal_stage", { stage: tRuntime(`api_stage_${legacyStage}`) }) : trimmed;
}

function extractReadableDetail(data: unknown): string | null {
  if (typeof data === "string" && data.trim()) {
    return translateKnownDetail(data);
  }
  if (!isRecord(data)) {
    return null;
  }

  const detail = data.detail ?? data;
  if (typeof detail === "string" && detail.trim()) {
    return translateKnownDetail(detail);
  }
  if (Array.isArray(detail)) {
    const validationMessage = formatValidationDetails(detail);
    if (validationMessage) {
      return validationMessage;
    }
  }

  if (isRecord(detail)) {
    const detailCode =
      typeof detail.error === "string" ? detail.error : detail.code;
    if (detail.stage === "project_material" && typeof detailCode === "string" &&
        ["corrupt_archive", "missing_material_file", "integrity_mismatch", "material_not_in_project", "filesystem_error"].includes(detailCode)) {
      return tRuntime(`project_material_${detailCode}`);
    }
    if (detailCode === "core_validation_error" && detail.reason === "incompatible_printer") {
      return tRuntime("api_error_incompatible_printer");
    }
    if (detailCode === "internal_processing_error") {
      if (typeof detail.message === "string" && detail.message.trim()) {
        return detail.message.trim();
      }
      const stage = typeof detail.stage === "string" && ERROR_STAGES.has(detail.stage) ? detail.stage : "api";
      return tRuntime("api_error_internal_stage", { stage: tRuntime(`api_stage_${stage}`) });
    }
    if (detailCode === "preview_session_expired" && typeof detail.message === "string") {
      const key = STRUCTURED_DETAIL_TRANSLATION_KEYS.get(detail.message);
      if (key) return tRuntime(key);
    }
    if (detailCode === "template_layout_error" && typeof detail.field === "string" &&
        typeof detail.source_slots === "number" && typeof detail.target_slots === "number") {
      return tRuntime("api_error_template_layout", {
        slicer: [detail.source_slicer, detail.source_version].filter(Boolean).join(" "),
        field: detail.field, source: detail.source_slots, target: detail.target_slots,
      });
    }
    if (detailCode === "export_insufficient_storage" || detailCode === "export_file_in_use" ||
        detailCode === "export_permission_denied" || detailCode === "export_write_failed") {
      const message = tRuntime(detailCode, { volume: String(detail.volume ?? "") });
      return typeof detail.available_bytes === "number"
        ? message + " " + tRuntime("export_storage_available", { mib: (detail.available_bytes / 1048576).toFixed(1) })
        : message;
    }
    if (
      detailCode === "template_slot_capacity" &&
      typeof detail.required_slots === "number" &&
      Number.isInteger(detail.required_slots) && detail.required_slots > 0 &&
      typeof detail.available_slots === "number" &&
      Number.isInteger(detail.available_slots) && detail.available_slots >= 0
    ) {
      return tRuntime("api_error_template_slot_capacity", {
        requiredSlots: detail.required_slots,
        availableSlots: detail.available_slots,
      });
    }
    if (typeof detailCode === "string") {
      const translationKey = STRUCTURED_DETAIL_TRANSLATION_KEYS.get(detailCode);
      if (translationKey) {
        return tRuntime(translationKey);
      }
    }
    const detailMessage = detail.message;
    if (typeof detailMessage === "string" && detailMessage.trim()) {
      return translateKnownDetail(detailMessage);
    }
  }

  const message = data.message;
  if (typeof message === "string" && message.trim()) {
    return message.trim();
  }
  return null;
}

function isGenericHttpDetail(detail: string, statusCode: number | null): boolean {
  const normalized = detail.trim().toLowerCase();
  if (!normalized) {
    return true;
  }
  if (
    /^[a-z][a-z0-9]*(?:_[a-z0-9]+)+$/.test(normalized) ||
    /^[a-z][a-z0-9]*(?:-[a-z0-9]+)+$/.test(normalized)
  ) {
    return true;
  }
  if (
    typeof statusCode === "number" &&
    new RegExp(
      `^(?:request\\s+failed\\s+with\\s+status\\s+code\\s+|` +
        `(?:http\\s*)?(?:error|status(?:\\s+code)?)\\s*)?${statusCode}$`,
    ).test(normalized)
  ) {
    return true;
  }
  if (typeof statusCode === "number") {
    const reasonPhrase = HTTP_REASON_PHRASES[statusCode];
    if (reasonPhrase) {
      const escapedReason = reasonPhrase.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      if (
        new RegExp(
          `^(?:request\\s+failed\\s+with\\s+status\\s+code\\s+|` +
            `(?:http\\s*)?(?:error\\s+)?|status(?:\\s+code)?\\s*)?` +
            `${statusCode}\\s*(?::|-)?\\s*${escapedReason}\\.?$`,
        ).test(normalized)
      ) {
        return true;
      }
    }
  }
  return [
    "bad request",
    "unauthorized",
    "payment required",
    "forbidden",
    "not found",
    "method not allowed",
    "request timeout",
    "conflict",
    "payload too large",
    "unsupported media type",
    "unprocessable entity",
    "too many requests",
    "internal server error",
    "internal error",
    "bad gateway",
    "service unavailable",
    "gateway timeout",
  ].includes(normalized);
}

function withRequestId(
  message: string,
  statusCode: number | null,
  requestId: string | null = null,
): string {
  if (!requestId || !isServerErrorStatus(statusCode)) {
    return message;
  }
  return tRuntime("api_error_with_request_id", { message, requestId });
}

function fallbackHttpStatusMessage(
  statusCode: number | null,
  requestId: string | null = null,
): string {
  switch (statusCode) {
    case 400:
      return tRuntime("api_error_http_400");
    case 401:
      return tRuntime("api_error_http_401");
    case 402:
      return tRuntime("api_error_http_402");
    case 403:
      return tRuntime("api_error_http_403");
    case 404:
      return tRuntime("api_error_http_404");
    case 405:
      return tRuntime("api_error_http_405");
    case 408:
      return tRuntime("api_error_http_408");
    case 409:
      return tRuntime("api_error_http_409");
    case 413:
      return tRuntime("api_error_http_413");
    case 415:
      return tRuntime("api_error_http_415");
    case 422:
      return tRuntime("api_error_http_422");
    case 429:
      return tRuntime("api_error_http_429");
    case 500:
      if (requestId) {
        return tRuntime("api_error_http_500_with_request_id", { requestId });
      }
      return tRuntime("api_error_http_500");
    case 502:
      return withRequestId(tRuntime("api_error_http_502"), statusCode, requestId);
    case 503:
      return withRequestId(tRuntime("api_error_http_503"), statusCode, requestId);
    case 507:
      return tRuntime("api_error_http_507");
    case 504:
      return withRequestId(tRuntime("api_error_http_504"), statusCode, requestId);
    default:
      if (typeof statusCode !== "number") {
        return tRuntime("api_error_no_response");
      }
      if (statusCode >= 400 && statusCode < 500) {
        return tRuntime("api_error_http_client_default");
      }
      if (statusCode >= 500 && statusCode < 600) {
        return withRequestId(
          tRuntime("api_error_http_server_default"),
          statusCode,
          requestId,
        );
      }
      return tRuntime("api_error_http_default");
  }
}

export function apiStatusCodeToVisibleMessage(
  statusCode: number | null,
  requestId: string | null = null,
): string {
  return fallbackHttpStatusMessage(statusCode, requestId);
}

export function readableApiErrorMessage(
  data: unknown,
  statusCode: number | null,
  error: unknown,
  requestId: string | null = null,
): string {
  const detail = extractReadableDetail(data);
  if (
    detail &&
    !isGenericHttpDetail(detail, statusCode)
  ) {
    return statusCode === 500 && isRecord(data) && isRecord(data.detail) && data.detail.code === "internal_processing_error"
      ? withRequestId(detail, statusCode, requestId) : detail;
  }
  const fallback = fallbackHttpStatusMessage(statusCode, requestId);
  if (fallback) {
    return fallback;
  }
  return error instanceof Error ? error.message : String(error ?? "API request failed");
}

function errorMessageFromUnknown(error: unknown): string {
  if (error instanceof Error) {
    return error.message.trim();
  }
  if (typeof error === "string") {
    return error.trim();
  }
  return String(error ?? "").trim();
}

function extractStatusCodeFromGenericErrorMessage(message: string): number | null {
  const match = message
    .trim()
    .toLowerCase()
    .match(
      /(?:request\s+failed\s+with\s+status\s+code|http(?:\s+error)?|(?:error|status(?:\s+code)?))\s*(\d{3})\b/,
    );
  if (!match) {
    return null;
  }
  const statusCode = Number(match[1]);
  return Number.isInteger(statusCode) ? statusCode : null;
}

function cleanHttpStatusSuffix(suffix: string): string {
  const trimmed = suffix.trim();
  if (!trimmed) {
    return "";
  }
  const symbolSeparated = trimmed.match(/^(?::|-)\s*(.*)$/);
  if (symbolSeparated) {
    return symbolSeparated[1]?.trim() ?? "";
  }
  const wordSeparated = trimmed.match(/^(?:at|for)\s+(.+)$/i);
  if (wordSeparated) {
    return wordSeparated[1]?.trim() ?? "";
  }
  return trimmed;
}

function statusPrefixedErrorVisibleMessage(
  message: string,
  statusCode: number | null,
  requestId: string | null = null,
): string | null {
  if (typeof statusCode !== "number") {
    return null;
  }
  const escapedStatus = String(statusCode).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = message.trim().match(
    new RegExp(
      `^(?:axioserror:\\s*)?` +
        `(?:request\\s+failed\\s+with\\s+status\\s+code|` +
        `http(?:\\s+error)?|status(?:\\s+code)?)` +
        `\\s*${escapedStatus}\\b` +
        `(.*)$`,
      "i",
    ),
  );
  if (!match) {
    return null;
  }

  const suffix = cleanHttpStatusSuffix(match[1] ?? "");
  if (
    !suffix ||
    isGenericHttpDetail(suffix, statusCode)
  ) {
    return fallbackHttpStatusMessage(statusCode, requestId);
  }
  return suffix;
}

function isGenericNoResponseErrorMessage(message: string): boolean {
  const normalized = message.trim().toLowerCase();
  if (!normalized) {
    return false;
  }
  return (
    normalized === "network error" ||
    normalized === "failed to fetch" ||
    normalized.includes("networkerror when attempting to fetch resource") ||
    /^timeout of \d+ms exceeded$/.test(normalized) ||
    normalized === "econnaborted" ||
    normalized.includes("econnaborted")
  );
}

export function apiErrorToVisibleMessage(
  error: unknown,
  fallback: string = tRuntime("api_error_http_default"),
): string {
  const response = isRecord(error) && isRecord(error.response) ? error.response : null;
  const statusCode =
    typeof response?.status === "number"
      ? response.status
      : extractStatusCodeFromGenericErrorMessage(errorMessageFromUnknown(error));
  const requestId = getResponseHeaderValue(response?.headers, "x-request-id");
  if (response) {
    return readableApiErrorMessage(response.data, statusCode, error, requestId);
  }

  const rawMessage = errorMessageFromUnknown(error);
  if (!(error instanceof Error)) {
    if (
      typeof statusCode === "number" &&
      isGenericHttpDetail(rawMessage, statusCode)
    ) {
      return fallbackHttpStatusMessage(statusCode, requestId);
    }
    if (isGenericNoResponseErrorMessage(rawMessage)) {
      return fallbackHttpStatusMessage(null);
    }
    return fallback;
  }
  const statusPrefixedMessage = statusPrefixedErrorVisibleMessage(
    rawMessage,
    statusCode,
    requestId,
  );
  if (statusPrefixedMessage) {
    return statusPrefixedMessage;
  }
  if (
    typeof statusCode === "number" &&
    isGenericHttpDetail(rawMessage, statusCode)
  ) {
    return fallbackHttpStatusMessage(statusCode, requestId);
  }
  if (isGenericNoResponseErrorMessage(rawMessage)) {
    return fallbackHttpStatusMessage(null);
  }
  return rawMessage || fallback;
}

export function previewRequiredError() {
  return {
    error: tRuntime("converter_session_expired"),
    errorMeta: { code: "preview_session_expired", statusCode: null, recoverable: true,
      action: "rerun_preview", stage: "preview", requestId: null } satisfies ConverterErrorMeta,
  };
}

export function converterFailure(error: unknown, fallback?: string) {
  return { error: apiErrorToVisibleMessage(error, fallback), errorMeta: extractApiErrorMeta(error) };
}

export function getResponseHeaderValue(
  headers: unknown,
  name: string,
): string | null {
  if (!headers) {
    return null;
  }
  const lowerName = name.toLowerCase();
  if (
    typeof (headers as { get?: unknown }).get === "function"
  ) {
    const value = (headers as { get: (headerName: string) => unknown }).get(name);
    return typeof value === "string" && value.trim() ? value.trim() : null;
  }
  if (isRecord(headers)) {
    for (const [key, value] of Object.entries(headers)) {
      if (key.toLowerCase() !== lowerName) {
        continue;
      }
      return typeof value === "string" && value.trim() ? value.trim() : null;
    }
  }
  return null;
}
