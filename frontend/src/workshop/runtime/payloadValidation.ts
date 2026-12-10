import {
  WORKSHOP_SWATCH_CLIENT_DOWNLOAD_MAX_BYTES,
  type HostWorkshopRpcMethod,
  type WorkshopMaterialImportRequest,
  type WorkshopModuleIdentity,
} from "../contracts";


export const WORKSHOP_RPC_CONTROL_PAYLOAD_BYTES = 1 * 1024 * 1024;
export const WORKSHOP_RPC_BINARY_PAYLOAD_BYTES = 64 * 1024 * 1024;

const MAX_PAYLOAD_DEPTH = 100;
const MAX_PROJECT_ID_LENGTH = 256;
const MAX_SCHEMA_VERSION_LENGTH = 128;
const MAX_STATUS_TEXT_LENGTH = 500;
const MAX_DIAGNOSTIC_FIELDS = 64;
const MAX_BACKEND_INPUTS = 8;
const MAX_BACKEND_PARAMS_BYTES = 64 * 1024;
const BACKEND_TASK_ID = /^[0-9a-f]{32}$/;
const BACKEND_OPERATION = /^[a-z][a-z0-9.-]{0,63}$/;
const BACKEND_FILE_KEY = /^[a-z0-9][a-z0-9._-]{0,63}$/;
const BACKEND_FILE_NAME = /^[A-Za-z0-9][A-Za-z0-9._ -]{0,127}$/;
/** One Stage-A material archive per `material.import` call. */
export const WORKSHOP_MATERIAL_IMPORT_MAX_BYTES = 8 * 1024 * 1024;
const MATERIAL_IMPORT_FILE_NAME = /^[A-Za-z0-9][A-Za-z0-9._ -]{0,123}\.zip$/i;
const MAX_MATERIAL_SUMMARY_ITEMS = 16;
const MAX_MATERIAL_SUMMARY_NOTES = 8;
const MAX_MATERIAL_SUMMARY_TEXT = 120;
const BACKEND_MIME_TYPE =
  /^[a-z0-9][a-z0-9!#$&^_.+-]{0,63}\/[a-z0-9][a-z0-9!#$&^_.+-]{0,63}$/;

/** Workshop API 1.3.0 opaque identities (never session IDs or paths). */
const OPAQUE_SNAPSHOT_ID = /^snap_[A-Za-z0-9_-]{16,64}$/;
const OPAQUE_DOWNLOAD_TOKEN = /^dl_[A-Za-z0-9_-]{16,64}$/;
const STACK_ENTRY_ID = /^e_[0-9a-f]{16}$/;
const SWATCH_FILE_NAME = /^[A-Za-z0-9][A-Za-z0-9._-]{0,120}\.(3mf|zip)$/;
/** Client-buffer download branch: pure ASCII basename, paired suffix set. */
const SWATCH_CLIENT_FILE_NAME =
  /^[A-Za-z0-9][A-Za-z0-9._-]{0,120}\.(html|png|svg)$/;
const SWATCH_CLIENT_MIME_BY_EXTENSION = {
  html: "text/html;charset=utf-8",
  png: "image/png",
  svg: "image/svg+xml",
} as const;
const MAX_SWATCH_COLUMNS = 16;
const MAX_SWATCH_CARDS = 256;
const MAX_SWATCH_ENTRIES = 256;
const MAX_SWATCH_TEXT = 120;

/** Aggregate binary budget for one `stackResult.read` snapshot (64 MiB). */
export const WORKSHOP_STACK_RESULT_BINARY_MAX_BYTES =
  WORKSHOP_RPC_BINARY_PAYLOAD_BYTES;

export type RpcPayloadValidationCode =
  | "rpc-payload-invalid"
  | "rpc-payload-too-large"
  | "rpc-binary-too-large"
  | "rpc-identity-mismatch";

export class RpcPayloadValidationError extends Error {
  readonly code: RpcPayloadValidationCode;

  constructor(code: RpcPayloadValidationCode, message: string) {
    super(message);
    this.name = "RpcPayloadValidationError";
    this.code = code;
  }
}

interface PayloadMeasurement {
  controlBytes: number;
  binaryBytes: number;
}

interface MeasureState {
  active: WeakSet<object>;
  visited: WeakSet<object>;
}

function utf8Bytes(value: string): number {
  return new TextEncoder().encode(value).byteLength;
}

function invalidPayload(message: string): never {
  throw new RpcPayloadValidationError(
    "rpc-payload-invalid",
    message,
  );
}

function isBlobValue(value: object): value is Blob {
  const prototype = Object.getPrototypeOf(value) as
    | { constructor?: { name?: string } }
    | null;
  return (
    (typeof Blob !== "undefined" && value instanceof Blob) ||
    (Object.prototype.toString.call(value) === "[object Blob]" &&
      prototype?.constructor?.name === "Blob" &&
      typeof (value as Blob).slice === "function")
  );
}

function addMeasurement(
  left: PayloadMeasurement,
  right: PayloadMeasurement,
): PayloadMeasurement {
  return {
    controlBytes: left.controlBytes + right.controlBytes,
    binaryBytes: left.binaryBytes + right.binaryBytes,
  };
}

function measureValue(
  value: unknown,
  state: MeasureState,
  depth: number,
): PayloadMeasurement {
  if (depth > MAX_PAYLOAD_DEPTH) {
    return invalidPayload("Workshop RPC payload nesting is too deep.");
  }
  if (value === null || value === undefined) {
    return { controlBytes: 0, binaryBytes: 0 };
  }
  switch (typeof value) {
    case "string":
      return {
        controlBytes: utf8Bytes(value),
        binaryBytes: 0,
      };
    case "number":
    case "bigint":
      return { controlBytes: 8, binaryBytes: 0 };
    case "boolean":
      return { controlBytes: 1, binaryBytes: 0 };
    case "symbol":
    case "function":
      return invalidPayload(
        "Workshop RPC payload contains a non-cloneable value.",
      );
    case "object":
      break;
    default:
      return invalidPayload(
        "Workshop RPC payload contains an unsupported value.",
      );
  }

  const objectValue = value as object;
  if (state.active.has(objectValue)) {
    return invalidPayload(
      "Workshop RPC payload must not contain cycles.",
    );
  }
  if (state.visited.has(objectValue)) {
    return { controlBytes: 0, binaryBytes: 0 };
  }
  state.active.add(objectValue);
  let measurement: PayloadMeasurement;
  try {
    if (
      typeof SharedArrayBuffer !== "undefined" &&
      value instanceof SharedArrayBuffer
    ) {
      return invalidPayload(
        "SharedArrayBuffer is not allowed in Workshop RPC.",
      );
    }
    if (value instanceof ArrayBuffer) {
      measurement = {
        controlBytes: 8,
        binaryBytes: value.byteLength,
      };
    } else if (ArrayBuffer.isView(value)) {
      measurement = {
        controlBytes: 8,
        binaryBytes: value.byteLength,
      };
    } else if (isBlobValue(value)) {
      measurement = {
        controlBytes: utf8Bytes(value.type),
        binaryBytes: value.size,
      };
    } else if (value instanceof Date) {
      if (Number.isNaN(value.getTime())) {
        return invalidPayload(
          "Workshop RPC payload contains an invalid date.",
        );
      }
      measurement = { controlBytes: 8, binaryBytes: 0 };
    } else if (value instanceof RegExp) {
      measurement = {
        controlBytes:
          utf8Bytes(value.source) + utf8Bytes(value.flags),
        binaryBytes: 0,
      };
    } else if (value instanceof Map) {
      measurement = { controlBytes: 8, binaryBytes: 0 };
      for (const [key, item] of value) {
        measurement = addMeasurement(
          measurement,
          measureValue(key, state, depth + 1),
        );
        measurement = addMeasurement(
          measurement,
          measureValue(item, state, depth + 1),
        );
      }
    } else if (value instanceof Set) {
      measurement = { controlBytes: 8, binaryBytes: 0 };
      for (const item of value) {
        measurement = addMeasurement(
          measurement,
          measureValue(item, state, depth + 1),
        );
      }
    } else if (Array.isArray(value)) {
      measurement = { controlBytes: 8, binaryBytes: 0 };
      for (const item of value) {
        measurement = addMeasurement(
          measurement,
          measureValue(item, state, depth + 1),
        );
      }
    } else {
      const prototype = Object.getPrototypeOf(value);
      if (prototype !== Object.prototype && prototype !== null) {
        return invalidPayload(
          "Workshop RPC payload contains a class instance.",
        );
      }
      measurement = { controlBytes: 8, binaryBytes: 0 };
      for (const key of Reflect.ownKeys(value)) {
        if (typeof key !== "string") {
          return invalidPayload(
            "Workshop RPC payload contains a symbol key.",
          );
        }
        const descriptor = Object.getOwnPropertyDescriptor(value, key);
        if (
          descriptor?.get !== undefined ||
          descriptor?.set !== undefined
        ) {
          return invalidPayload(
            "Workshop RPC payload contains an accessor.",
          );
        }
        if (descriptor?.enumerable) {
          measurement.controlBytes += utf8Bytes(key);
          measurement = addMeasurement(
            measurement,
            measureValue(
              (value as Record<string, unknown>)[key],
              state,
              depth + 1,
            ),
          );
        }
      }
    }
  } finally {
    state.active.delete(objectValue);
  }
  state.visited.add(objectValue);
  return measurement;
}

export function assertRpcPayloadBounds(payload: unknown): void {
  const measurement = measureValue(
    payload,
    {
      active: new WeakSet<object>(),
      visited: new WeakSet<object>(),
    },
    0,
  );
  if (
    measurement.controlBytes >
    WORKSHOP_RPC_CONTROL_PAYLOAD_BYTES
  ) {
    throw new RpcPayloadValidationError(
      "rpc-payload-too-large",
      "Workshop RPC control payload exceeds 1 MiB.",
    );
  }
  if (
    measurement.binaryBytes >
    WORKSHOP_RPC_BINARY_PAYLOAD_BYTES
  ) {
    throw new RpcPayloadValidationError(
      "rpc-binary-too-large",
      "Workshop RPC binary payload exceeds 64 MiB.",
    );
  }
}

function isRecord(
  value: unknown,
): value is Record<string, unknown> {
  return (
    typeof value === "object" &&
    value !== null &&
    !Array.isArray(value) &&
    Object.getPrototypeOf(value) === Object.prototype
  );
}

function hasOnlyKeys(
  value: Record<string, unknown>,
  required: readonly string[],
  optional: readonly string[] = [],
): boolean {
  const keys = Object.keys(value);
  const allowed = new Set([...required, ...optional]);
  return (
    required.every((key) => key in value) &&
    keys.every((key) => allowed.has(key))
  );
}

function boundedString(
  value: unknown,
  maximum: number,
): value is string {
  return (
    typeof value === "string" &&
    value.length > 0 &&
    value.length <= maximum &&
    !value.includes("\0")
  );
}

function finiteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function cloneProjectValue(value: unknown): unknown {
  try {
    return structuredClone(value);
  } catch {
    return invalidPayload(
      "Workshop project payload is not structured-cloneable.",
    );
  }
}

function validateEmptyPayload(payload: unknown): Record<string, never> {
  if (!isRecord(payload) || Object.keys(payload).length !== 0) {
    return invalidPayload("Workshop RPC method expects an empty payload.");
  }
  return {};
}

function validateProjectSave(payload: unknown): unknown {
  if (
    !isRecord(payload) ||
    !hasOnlyKeys(payload, ["record"]) ||
    !isRecord(payload.record)
  ) {
    return invalidPayload("Project save payload is invalid.");
  }
  const record = payload.record;
  if (
    !hasOnlyKeys(record, [
      "projectId",
      "schemaVersion",
      "createdAt",
      "updatedAt",
      "project",
    ]) ||
    !boundedString(record.projectId, MAX_PROJECT_ID_LENGTH) ||
    !boundedString(
      record.schemaVersion,
      MAX_SCHEMA_VERSION_LENGTH,
    ) ||
    !boundedString(record.createdAt, 64) ||
    !boundedString(record.updatedAt, 64)
  ) {
    return invalidPayload("Workshop project record is invalid.");
  }
  return {
    record: {
      projectId: record.projectId,
      schemaVersion: record.schemaVersion,
      createdAt: record.createdAt,
      updatedAt: record.updatedAt,
      project: cloneProjectValue(record.project),
    },
  };
}

function validateProjectIdPayload(payload: unknown): unknown {
  if (
    !isRecord(payload) ||
    !hasOnlyKeys(payload, ["projectId"]) ||
    !boundedString(payload.projectId, MAX_PROJECT_ID_LENGTH)
  ) {
    return invalidPayload("Workshop project ID payload is invalid.");
  }
  return { projectId: payload.projectId };
}

function validateHandoff(
  payload: unknown,
  identity: WorkshopModuleIdentity,
): unknown {
  if (
    !isRecord(payload) ||
    !boundedString(payload.moduleId, 128) ||
    !boundedString(payload.moduleVersion, 128)
  ) {
    return invalidPayload("Workshop handoff identity is invalid.");
  }
  if (
    payload.moduleId !== identity.moduleId ||
    payload.moduleVersion !== identity.moduleVersion
  ) {
    throw new RpcPayloadValidationError(
      "rpc-identity-mismatch",
      "Workshop handoff identity does not match the active frame.",
    );
  }
  if (
    !hasOnlyKeys(
      payload,
      [
        "moduleId",
        "moduleVersion",
        "projectId",
        "pngBytes",
        "pixelWidth",
        "pixelHeight",
        "recommendedWidthMm",
        "recommendedHeightMm",
        "preserveCanvasBounds",
        "colorLibraryId",
        "recipeSource",
      ],
      ["layout", "svgBytes", "recommendedTotalThicknessMm"],
    ) ||
    !boundedString(payload.projectId, 256) ||
    !(payload.pngBytes instanceof ArrayBuffer) ||
    ("svgBytes" in payload &&
      !(payload.svgBytes instanceof ArrayBuffer)) ||
    !Number.isInteger(payload.pixelWidth) ||
    !Number.isInteger(payload.pixelHeight) ||
    (payload.pixelWidth as number) <= 0 ||
    (payload.pixelHeight as number) <= 0 ||
    !finiteNumber(payload.recommendedWidthMm) ||
    !finiteNumber(payload.recommendedHeightMm) ||
    payload.recommendedWidthMm <= 0 ||
    payload.recommendedHeightMm <= 0 ||
    ("recommendedTotalThicknessMm" in payload &&
      (!finiteNumber(payload.recommendedTotalThicknessMm) ||
        payload.recommendedTotalThicknessMm <= 0)) ||
    payload.preserveCanvasBounds !== true ||
    !(
      payload.colorLibraryId === null ||
      boundedString(payload.colorLibraryId, 256)
    ) ||
    !isRecord(payload.recipeSource)
  ) {
    return invalidPayload("Workshop image handoff payload is invalid.");
  }
  return {
    moduleId: identity.moduleId,
    moduleVersion: identity.moduleVersion,
    projectId: payload.projectId,
    pngBytes: payload.pngBytes,
    ...(payload.svgBytes instanceof ArrayBuffer
      ? { svgBytes: payload.svgBytes }
      : {}),
    pixelWidth: payload.pixelWidth,
    pixelHeight: payload.pixelHeight,
    recommendedWidthMm: payload.recommendedWidthMm,
    recommendedHeightMm: payload.recommendedHeightMm,
    ...(finiteNumber(payload.recommendedTotalThicknessMm)
      ? {
          recommendedTotalThicknessMm:
            payload.recommendedTotalThicknessMm,
        }
      : {}),
    preserveCanvasBounds: true,
    colorLibraryId: payload.colorLibraryId,
    recipeSource: cloneProjectValue(payload.recipeSource),
    ...("layout" in payload
      ? { layout: cloneProjectValue(payload.layout) }
      : {}),
  };
}

function validateProgress(payload: unknown): unknown {
  if (payload === null) {
    return null;
  }
  if (
    !isRecord(payload) ||
    !hasOnlyKeys(payload, ["phase", "completed", "total"]) ||
    !boundedString(payload.phase, MAX_STATUS_TEXT_LENGTH) ||
    !finiteNumber(payload.completed) ||
    !finiteNumber(payload.total) ||
    payload.completed < 0 ||
    payload.total < 0 ||
    payload.completed > payload.total
  ) {
    return invalidPayload("Workshop progress payload is invalid.");
  }
  return {
    phase: payload.phase,
    completed: payload.completed,
    total: payload.total,
  };
}

function validateVisibleError(payload: unknown): unknown {
  if (payload === null) {
    return null;
  }
  if (
    !isRecord(payload) ||
    !hasOnlyKeys(payload, ["code", "message", "retryable"]) ||
    !boundedString(payload.code, 128) ||
    !boundedString(payload.message, MAX_STATUS_TEXT_LENGTH) ||
    typeof payload.retryable !== "boolean"
  ) {
    return invalidPayload("Workshop error payload is invalid.");
  }
  return {
    code: payload.code,
    message: payload.message,
    retryable: payload.retryable,
  };
}

function validateDiagnostics(payload: unknown): unknown {
  if (!isRecord(payload)) {
    return invalidPayload("Workshop diagnostics payload is invalid.");
  }
  const entries = Object.entries(payload);
  if (
    entries.length > MAX_DIAGNOSTIC_FIELDS ||
    entries.some(
      ([key, value]) =>
        !boundedString(key, 128) ||
        !(
          value === null ||
          typeof value === "string" ||
          typeof value === "number" ||
          typeof value === "boolean"
        ) ||
        (typeof value === "string" &&
          value.length > MAX_STATUS_TEXT_LENGTH) ||
        (typeof value === "number" && !Number.isFinite(value)),
    )
  ) {
    return invalidPayload("Workshop diagnostics payload is invalid.");
  }
  return Object.fromEntries(entries);
}

function validateBackendSubmit(payload: unknown): unknown {
  if (
    !isRecord(payload) ||
    !hasOnlyKeys(payload, ["operation", "params", "inputs"], ["idempotencyKey"]) ||
    typeof payload.operation !== "string" ||
    !BACKEND_OPERATION.test(payload.operation) ||
    !isRecord(payload.params) ||
    !Array.isArray(payload.inputs) ||
    payload.inputs.length > MAX_BACKEND_INPUTS ||
    ("idempotencyKey" in payload &&
      !boundedString(payload.idempotencyKey, 128))
  ) {
    return invalidPayload("Workshop backend task request is invalid.");
  }
  let params: Record<string, unknown>;
  try {
    const encoded = JSON.stringify(payload.params);
    if (utf8Bytes(encoded) > MAX_BACKEND_PARAMS_BYTES) {
      throw new RpcPayloadValidationError(
        "rpc-payload-too-large",
        "Workshop backend task parameters exceed 64 KiB.",
      );
    }
    params = JSON.parse(encoded) as Record<string, unknown>;
  } catch (error) {
    if (error instanceof RpcPayloadValidationError) {
      throw error;
    }
    return invalidPayload("Workshop backend task parameters must be JSON.");
  }
  const names = new Set<string>();
  const inputs = payload.inputs.map((item) => {
    if (
      !isRecord(item) ||
      !hasOnlyKeys(item, ["name", "fileName", "mimeType", "bytes"]) ||
      typeof item.name !== "string" ||
      !BACKEND_FILE_KEY.test(item.name) ||
      names.has(item.name) ||
      typeof item.fileName !== "string" ||
      !BACKEND_FILE_NAME.test(item.fileName) ||
      /[. ]$/.test(item.fileName) ||
      typeof item.mimeType !== "string" ||
      !BACKEND_MIME_TYPE.test(item.mimeType) ||
      !(item.bytes instanceof ArrayBuffer) ||
      item.bytes.byteLength === 0
    ) {
      return invalidPayload("Workshop backend task input is invalid.");
    }
    names.add(item.name);
    return {
      name: item.name,
      fileName: item.fileName,
      mimeType: item.mimeType,
      bytes: item.bytes,
    };
  });
  return {
    operation: payload.operation,
    params,
    inputs,
    ...(typeof payload.idempotencyKey === "string"
      ? { idempotencyKey: payload.idempotencyKey }
      : {}),
  };
}

function validateBackendTaskId(payload: unknown): unknown {
  if (
    !isRecord(payload) ||
    !hasOnlyKeys(payload, ["taskId"]) ||
    typeof payload.taskId !== "string" ||
    !BACKEND_TASK_ID.test(payload.taskId)
  ) {
    return invalidPayload("Workshop backend task ID is invalid.");
  }
  return { taskId: payload.taskId };
}

function validateBackendOutput(payload: unknown): unknown {
  if (
    !isRecord(payload) ||
    !hasOnlyKeys(payload, ["taskId", "name"]) ||
    typeof payload.taskId !== "string" ||
    !BACKEND_TASK_ID.test(payload.taskId) ||
    typeof payload.name !== "string" ||
    !BACKEND_FILE_KEY.test(payload.name)
  ) {
    return invalidPayload("Workshop backend output request is invalid.");
  }
  return { taskId: payload.taskId, name: payload.name };
}

/** True when text contains C0 controls or DEL (newlines included). */
export function hasControlCharacter(value: string): boolean {
  for (let index = 0; index < value.length; index += 1) {
    const code = value.charCodeAt(index);
    if (code < 0x20 || code === 0x7f) {
      return true;
    }
  }
  return false;
}

function summaryText(value: unknown): value is string {
  return (
    boundedString(value, MAX_MATERIAL_SUMMARY_TEXT) &&
    // Plain single-line text. 仅允许单行纯文本。
    !hasControlCharacter(value)
  );
}

function validateMaterialImportSummary(
  value: unknown,
): WorkshopMaterialImportRequest["summary"] {
  if (
    !isRecord(value) ||
    !hasOnlyKeys(value, ["materials"]) ||
    !Array.isArray(value.materials) ||
    value.materials.length === 0 ||
    value.materials.length > MAX_MATERIAL_SUMMARY_ITEMS
  ) {
    return invalidPayload("Workshop material import summary is invalid.");
  }
  const materials = value.materials.map((item) => {
    if (
      !isRecord(item) ||
      !hasOnlyKeys(item, ["name"], ["brand", "notes"]) ||
      !summaryText(item.name) ||
      ("brand" in item && !summaryText(item.brand)) ||
      ("notes" in item &&
        (!Array.isArray(item.notes) ||
          item.notes.length > MAX_MATERIAL_SUMMARY_NOTES ||
          !item.notes.every(summaryText)))
    ) {
      return invalidPayload("Workshop material import summary is invalid.");
    }
    return {
      name: item.name,
      ...(typeof item.brand === "string" ? { brand: item.brand } : {}),
      ...(Array.isArray(item.notes)
        ? { notes: [...(item.notes as string[])] }
        : {}),
    };
  });
  return { materials };
}

function validateMaterialImport(
  payload: unknown,
): WorkshopMaterialImportRequest {
  if (
    !isRecord(payload) ||
    !hasOnlyKeys(payload, ["archiveBytes", "fileName"], ["summary"]) ||
    !(payload.archiveBytes instanceof ArrayBuffer) ||
    typeof payload.fileName !== "string" ||
    !MATERIAL_IMPORT_FILE_NAME.test(payload.fileName)
  ) {
    return invalidPayload("Workshop material import request is invalid.");
  }
  if (payload.archiveBytes.byteLength > WORKSHOP_MATERIAL_IMPORT_MAX_BYTES) {
    throw new RpcPayloadValidationError(
      "rpc-binary-too-large",
      "Workshop material archive exceeds 8 MiB.",
    );
  }
  if (payload.archiveBytes.byteLength === 0) {
    return invalidPayload("Workshop material archive is empty.");
  }
  return {
    archiveBytes: payload.archiveBytes,
    fileName: payload.fileName,
    ...("summary" in payload
      ? { summary: validateMaterialImportSummary(payload.summary) }
      : {}),
  };
}

function integerBetween(
  value: unknown,
  minimum: number,
  maximum: number,
): value is number {
  return (
    typeof value === "number" &&
    Number.isInteger(value) &&
    value >= minimum &&
    value <= maximum
  );
}

function numberBetween(
  value: unknown,
  minimum: number,
  maximum: number,
): value is number {
  return finiteNumber(value) && value >= minimum && value <= maximum;
}

function validateStackResultRead(payload: unknown): unknown {
  if (
    !isRecord(payload) ||
    !hasOnlyKeys(payload, [], ["includePreviewPng", "includePixelMap"]) ||
    ("includePreviewPng" in payload &&
      typeof payload.includePreviewPng !== "boolean") ||
    ("includePixelMap" in payload &&
      typeof payload.includePixelMap !== "boolean")
  ) {
    return invalidPayload("Workshop stack-result read request is invalid.");
  }
  return {
    includePreviewPng: payload.includePreviewPng !== false,
    includePixelMap: payload.includePixelMap !== false,
  };
}

function validateSwatchCardLayout(value: unknown): unknown {
  if (
    !isRecord(value) ||
    !hasOnlyKeys(
      value,
      [
        "columns",
        "swatchWidthMm",
        "swatchHeightMm",
        "gapMm",
        "marginMm",
        "includeOrientationNotch",
      ],
      [
        "spacerThickMm",
        "separateBacking",
        "enableCoating",
        "coatingHeightMm",
      ],
    ) ||
    !integerBetween(value.columns, 1, MAX_SWATCH_COLUMNS) ||
    !numberBetween(value.swatchWidthMm, 4.0, 40.0) ||
    !numberBetween(value.swatchHeightMm, 4.0, 40.0) ||
    !numberBetween(value.gapMm, 0.4, 10.0) ||
    !numberBetween(value.marginMm, 1.0, 15.0) ||
    ("spacerThickMm" in value &&
      value.spacerThickMm !== null &&
      !numberBetween(value.spacerThickMm, 0.2, 5.0)) ||
    ("separateBacking" in value &&
      typeof value.separateBacking !== "boolean") ||
    ("enableCoating" in value &&
      typeof value.enableCoating !== "boolean") ||
    ("coatingHeightMm" in value &&
      !numberBetween(value.coatingHeightMm, 0.04, 0.12)) ||
    typeof value.includeOrientationNotch !== "boolean"
  ) {
    return invalidPayload("Workshop swatch-card layout is invalid.");
  }
  return {
    columns: value.columns,
    swatchWidthMm: value.swatchWidthMm,
    swatchHeightMm: value.swatchHeightMm,
    gapMm: value.gapMm,
    marginMm: value.marginMm,
    ...(value.spacerThickMm === null ||
    typeof value.spacerThickMm === "number"
      ? { spacerThickMm: value.spacerThickMm }
      : {}),
    includeOrientationNotch: value.includeOrientationNotch,
    ...(typeof value.separateBacking === "boolean"
      ? { separateBacking: value.separateBacking }
      : {}),
    ...(typeof value.enableCoating === "boolean"
      ? { enableCoating: value.enableCoating }
      : {}),
    ...(typeof value.coatingHeightMm === "number"
      ? { coatingHeightMm: value.coatingHeightMm }
      : {}),
  };
}

function validateSwatchCardGenerate(payload: unknown): unknown {
  if (!isRecord(payload) || typeof payload.mode !== "string") {
    return invalidPayload("Workshop swatch-card request is invalid.");
  }
  if (payload.mode === "card") {
    if (
      !hasOnlyKeys(
        payload,
        [
          "mode",
          "snapshotId",
          "cardIndex",
          "totalCards",
          "cardTitle",
          "entryIds",
          "layout",
        ],
        ["useActiveConverterTarget"],
      ) ||
      typeof payload.snapshotId !== "string" ||
      !OPAQUE_SNAPSHOT_ID.test(payload.snapshotId) ||
      !integerBetween(payload.cardIndex, 1, MAX_SWATCH_CARDS) ||
      !integerBetween(payload.totalCards, 1, MAX_SWATCH_CARDS) ||
      (payload.cardIndex as number) > (payload.totalCards as number) ||
      !summaryText(payload.cardTitle) ||
      (payload.cardTitle as string).length > MAX_SWATCH_TEXT ||
      !Array.isArray(payload.entryIds) ||
      payload.entryIds.length < 1 ||
      payload.entryIds.length > MAX_SWATCH_ENTRIES ||
      !payload.entryIds.every(
        (entryId) =>
          typeof entryId === "string" && STACK_ENTRY_ID.test(entryId),
      ) ||
      new Set(payload.entryIds).size !== payload.entryIds.length ||
      ("useActiveConverterTarget" in payload &&
        typeof payload.useActiveConverterTarget !== "boolean")
    ) {
      return invalidPayload("Workshop swatch card request is invalid.");
    }
    return {
      mode: "card",
      snapshotId: payload.snapshotId,
      cardIndex: payload.cardIndex,
      totalCards: payload.totalCards,
      cardTitle: payload.cardTitle,
      entryIds: [...(payload.entryIds as string[])],
      layout: validateSwatchCardLayout(payload.layout),
      useActiveConverterTarget: payload.useActiveConverterTarget !== false,
    };
  }
  if (payload.mode === "bundle") {
    if (
      !hasOnlyKeys(payload, [
        "mode",
        "snapshotId",
        "bundleTitle",
        "cardDownloadTokens",
      ]) ||
      typeof payload.snapshotId !== "string" ||
      !OPAQUE_SNAPSHOT_ID.test(payload.snapshotId) ||
      !summaryText(payload.bundleTitle) ||
      (payload.bundleTitle as string).length > MAX_SWATCH_TEXT ||
      !Array.isArray(payload.cardDownloadTokens) ||
      payload.cardDownloadTokens.length < 2 ||
      payload.cardDownloadTokens.length > MAX_SWATCH_CARDS ||
      !payload.cardDownloadTokens.every(
        (token) =>
          typeof token === "string" && OPAQUE_DOWNLOAD_TOKEN.test(token),
      ) ||
      new Set(payload.cardDownloadTokens).size !==
        payload.cardDownloadTokens.length
    ) {
      return invalidPayload("Workshop swatch bundle request is invalid.");
    }
    return {
      mode: "bundle",
      snapshotId: payload.snapshotId,
      bundleTitle: payload.bundleTitle,
      cardDownloadTokens: [...(payload.cardDownloadTokens as string[])],
    };
  }
  return invalidPayload("Workshop swatch-card mode is not supported.");
}

function swatchClientMimeForFileName(fileName: string): string | null {
  const dot = fileName.lastIndexOf(".");
  if (dot < 0) {
    return null;
  }
  const extension = fileName.slice(dot + 1).toLowerCase();
  if (!Object.prototype.hasOwnProperty.call(
    SWATCH_CLIENT_MIME_BY_EXTENSION,
    extension,
  )) {
    return null;
  }
  return SWATCH_CLIENT_MIME_BY_EXTENSION[
    extension as keyof typeof SWATCH_CLIENT_MIME_BY_EXTENSION
  ];
}

function validateSwatchCardDownload(payload: unknown): unknown {
  if (!isRecord(payload)) {
    return invalidPayload("Workshop swatch-card download request is invalid.");
  }
  // Legacy branch: token downloads stay byte-compatible. A token can never be
  // combined with client-buffer keys because `hasOnlyKeys` rejects extras.
  if ("downloadToken" in payload) {
    if (
      !hasOnlyKeys(payload, ["downloadToken"], ["suggestedFileName"]) ||
      typeof payload.downloadToken !== "string" ||
      !OPAQUE_DOWNLOAD_TOKEN.test(payload.downloadToken) ||
      ("suggestedFileName" in payload &&
        (typeof payload.suggestedFileName !== "string" ||
          !SWATCH_FILE_NAME.test(payload.suggestedFileName)))
    ) {
      return invalidPayload(
        "Workshop swatch-card download request is invalid.",
      );
    }
    return {
      downloadToken: payload.downloadToken,
      ...(typeof payload.suggestedFileName === "string"
        ? { suggestedFileName: payload.suggestedFileName }
        : {}),
    };
  }
  // Closed client-buffer download branch: exact keys, strict suffix/MIME
  // pairing, a plain ArrayBuffer, and a 1 byte..16 MiB payload.
  if (
    !hasOnlyKeys(payload, ["fileName", "mimeType", "content"]) ||
    typeof payload.fileName !== "string" ||
    !SWATCH_CLIENT_FILE_NAME.test(payload.fileName) ||
    typeof payload.mimeType !== "string" ||
    payload.mimeType !== swatchClientMimeForFileName(payload.fileName)
  ) {
    return invalidPayload("Workshop swatch-card download request is invalid.");
  }
  const content = payload.content;
  if (
    !(content instanceof ArrayBuffer) ||
    (typeof SharedArrayBuffer !== "undefined" &&
      content instanceof SharedArrayBuffer)
  ) {
    return invalidPayload(
      "Workshop swatch-card download content must be a plain ArrayBuffer.",
    );
  }
  if (content.byteLength > WORKSHOP_SWATCH_CLIENT_DOWNLOAD_MAX_BYTES) {
    throw new RpcPayloadValidationError(
      "rpc-binary-too-large",
      "Workshop swatch-card download content exceeds 16 MiB.",
    );
  }
  if (content.byteLength < 1) {
    return invalidPayload(
      "Workshop swatch-card download content must not be empty.",
    );
  }
  return {
    fileName: payload.fileName,
    mimeType: payload.mimeType,
    content,
  };
}

/**
 * Enforce the 64 MiB aggregate binary budget on a snapshot the host is about
 * to hand to a module. The RPC schema permits one PNG plus one Uint16 buffer,
 * so both count toward the same budget as other Workshop binary payloads.
 * 校验即将交给模块的叠色快照二进制预算（PNG + 像素索引，合计 64 MiB）。
 */
export function assertStackResultBinaryBudget(
  snapshot: unknown,
  maximumBytes: number = WORKSHOP_STACK_RESULT_BINARY_MAX_BYTES,
): void {
  if (!isRecord(snapshot)) {
    return;
  }
  let totalBytes = 0;
  for (const [key, bufferKey] of [
    ["previewImage", "pngBytes"],
    ["pixelMap", "indexBuffer"],
  ] as const) {
    const value = snapshot[key];
    if (!isRecord(value)) continue;
    const buffer = value[bufferKey];
    if (buffer instanceof ArrayBuffer) {
      totalBytes += buffer.byteLength;
    } else if (ArrayBuffer.isView(buffer)) {
      totalBytes += buffer.byteLength;
    }
  }
  if (totalBytes > maximumBytes) {
    throw new RpcPayloadValidationError(
      "rpc-binary-too-large",
      "Workshop stack-result binary payload exceeds the RPC budget.",
    );
  }
}

export function validateMethodPayload(
  method: HostWorkshopRpcMethod,
  payload: unknown,
  identity: WorkshopModuleIdentity,
): unknown {
  assertRpcPayloadBounds(payload);
  switch (method) {
    case "backend.status":
    case "backend.list":
      return validateEmptyPayload(payload);
    case "backend.submit":
      return validateBackendSubmit(payload);
    case "backend.get":
    case "backend.cancel":
    case "backend.remove":
      return validateBackendTaskId(payload);
    case "backend.readOutput":
      return validateBackendOutput(payload);
    case "image.pick":
    case "project.latest":
    case "colorLibrary.read":
    case "ui.getState":
    case "lifecycle.ready":
      return validateEmptyPayload(payload);
    case "project.save":
      return validateProjectSave(payload);
    case "project.load":
    case "project.remove":
      return validateProjectIdPayload(payload);
    case "handoff.image":
      return validateHandoff(payload, identity);
    case "material.import":
      return validateMaterialImport(payload);
    case "stackResult.read":
      return validateStackResultRead(payload);
    case "swatchCard.generate":
      return validateSwatchCardGenerate(payload);
    case "swatchCard.download":
      return validateSwatchCardDownload(payload);
    case "status.progress":
      return validateProgress(payload);
    case "status.error":
      return validateVisibleError(payload);
    case "status.diagnostics":
      return validateDiagnostics(payload);
  }
}
