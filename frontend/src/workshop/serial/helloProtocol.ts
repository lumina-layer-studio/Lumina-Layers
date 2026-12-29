import type { HelloIdentity, HelloRequestFrame } from "./types";

export const HELLO_PROTOCOL = "lumina.hardware.hello" as const;
export const HELLO_VERSION = 1 as const;
export const HELLO_BAUD_RATE = 115200 as const;
export const MAX_HELLO_FRAME_BYTES = 1024;
export const MAX_HELLO_TOTAL_BYTES = 8192;
export const MAX_HANDOFF_BUFFER_BYTES = 256 * 1024;
export const HELLO_TIMEOUT_MS = 2500;
export const HELLO_RETRY_DELAY_MS = 1100;
export const MAX_HELLO_JSON_DEPTH = 4;

// Strict lowercase ASCII namespaced identifiers (no wildcards, regexes, URLs, or scripts).
export const DEVICE_MODEL_PATTERN = /^[a-z0-9][a-z0-9-]{0,31}(?:\.[a-z0-9][a-z0-9_-]{0,31})+$/;
export const PLUGIN_ID_HINT_PATTERN = /^[a-z0-9]+(?:[.-][a-z0-9]+(?:[a-z0-9-]*[a-z0-9])?)*$/;

export function createHelloChallenge(): string {
  const bytes = new Uint8Array(16);
  if (typeof crypto !== "undefined" && typeof crypto.getRandomValues === "function") {
    crypto.getRandomValues(bytes);
  } else {
    for (let i = 0; i < bytes.length; i += 1) {
      bytes[i] = Math.floor(Math.random() * 256);
    }
  }
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

export function buildHelloRequestFrame(challenge: string): HelloRequestFrame {
  return {
    protocol: HELLO_PROTOCOL,
    version: HELLO_VERSION,
    type: "hello",
    challenge,
  };
}

export function encodeHelloRequest(challenge: string): Uint8Array {
  const line = `${JSON.stringify(buildHelloRequestFrame(challenge))}\n`;
  return new TextEncoder().encode(line);
}

/**
 * Scan raw JSON text for duplicate object keys and excessive nesting depth
 * before accepting the parsed object. Rejects malformed JSON as well.
 */
export function hasDuplicateKeysOrExcessiveDepth(jsonText: string, maxDepth = MAX_HELLO_JSON_DEPTH): boolean {
  let i = 0;
  const n = jsonText.length;

  function skipWs(): void {
    while (i < n && (jsonText[i] === " " || jsonText[i] === "\t" || jsonText[i] === "\r" || jsonText[i] === "\n")) {
      i += 1;
    }
  }

  function readString(): string | null {
    if (jsonText[i] !== "\"") return null;
    const start = i;
    i += 1;
    while (i < n) {
      const ch = jsonText[i];
      if (ch === "\\") {
        i += 2;
        if (i > n) return null;
        continue;
      }
      if (ch === "\"") {
        i += 1;
        try {
          return JSON.parse(jsonText.slice(start, i)) as string;
        } catch {
          return null;
        }
      }
      if (ch.charCodeAt(0) < 0x20) return null;
      i += 1;
    }
    return null;
  }

  function scanValue(depth: number): boolean {
    if (depth > maxDepth) return false;
    skipWs();
    if (i >= n) return false;
    const ch = jsonText[i];
    if (ch === "{") {
      i += 1;
      skipWs();
      if (jsonText[i] === "}") {
        i += 1;
        return true;
      }
      const keys = new Set<string>();
      while (i < n) {
        skipWs();
        const key = readString();
        if (key === null || keys.has(key)) return false;
        keys.add(key);
        skipWs();
        if (jsonText[i] !== ":") return false;
        i += 1;
        if (!scanValue(depth + 1)) return false;
        skipWs();
        if (jsonText[i] === ",") {
          i += 1;
          continue;
        }
        if (jsonText[i] === "}") {
          i += 1;
          return true;
        }
        return false;
      }
      return false;
    }
    if (ch === "[") {
      i += 1;
      skipWs();
      if (jsonText[i] === "]") {
        i += 1;
        return true;
      }
      while (i < n) {
        if (!scanValue(depth + 1)) return false;
        skipWs();
        if (jsonText[i] === ",") {
          i += 1;
          continue;
        }
        if (jsonText[i] === "]") {
          i += 1;
          return true;
        }
        return false;
      }
      return false;
    }
    if (ch === "\"") {
      return readString() !== null;
    }
    // primitive (number, boolean, null)
    const start = i;
    while (i < n && !",}] \t\r\n".includes(jsonText[i])) {
      i += 1;
    }
    if (i === start) return false;
    try {
      JSON.parse(jsonText.slice(start, i));
      return true;
    } catch {
      return false;
    }
  }

  const ok = scanValue(0);
  if (!ok) return true;
  skipWs();
  return i !== n;
}

export type ParseHelloLineResult =
  | { status: "matched"; identity: HelloIdentity }
  | { status: "ignore" }
  | { status: "invalid" };

export function parseHelloResponseLine(lineBytes: Uint8Array, expectedChallenge: string): ParseHelloLineResult {
  if (lineBytes.byteLength === 0 || lineBytes.byteLength > MAX_HELLO_FRAME_BYTES) {
    return { status: "invalid" };
  }
  let text: string;
  try {
    text = new TextDecoder("utf-8", { fatal: true }).decode(lineBytes);
  } catch {
    return { status: "invalid" };
  }
  const trimmed = text.replace(/\r$/, "").trim();
  if (!trimmed) return { status: "ignore" };
  if (!trimmed.startsWith("{")) return { status: "ignore" };
  if (hasDuplicateKeysOrExcessiveDepth(trimmed, MAX_HELLO_JSON_DEPTH)) {
    return { status: "invalid" };
  }

  let parsed: unknown;
  try {
    parsed = JSON.parse(trimmed);
  } catch {
    return { status: "invalid" };
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    return { status: "invalid" };
  }

  const record = parsed as Record<string, unknown>;
  if (record.protocol !== HELLO_PROTOCOL) return { status: "ignore" };
  if (record.version !== HELLO_VERSION) return { status: "invalid" };
  if (record.type === "hello") {
    // Echoed request frame: ignore, do not mistake for response.
    return { status: "ignore" };
  }
  if (record.type !== "hello_ack") return { status: "invalid" };
  if (typeof record.challenge !== "string" || record.challenge !== expectedChallenge) {
    return { status: "invalid" };
  }

  const deviceModel = record.device_model;
  if (
    typeof deviceModel !== "string"
    || deviceModel.length > 64
    || !DEVICE_MODEL_PATTERN.test(deviceModel)
  ) {
    return { status: "invalid" };
  }

  let pluginIdHint: string | null = null;
  if (record.plugin_id !== undefined && record.plugin_id !== null) {
    if (
      typeof record.plugin_id !== "string"
      || record.plugin_id.length === 0
      || record.plugin_id.length > 96
      || !PLUGIN_ID_HINT_PATTERN.test(record.plugin_id)
    ) {
      return { status: "invalid" };
    }
    pluginIdHint = record.plugin_id;
  }

  return {
    status: "matched",
    identity: {
      deviceModel,
      pluginIdHint,
    },
  };
}

function lineStartsWithJsonObject(lineBytes: Uint8Array): boolean {
  let idx = 0;
  while (
    idx < lineBytes.byteLength
    && (lineBytes[idx] === 0x20 || lineBytes[idx] === 0x09 || lineBytes[idx] === 0x0d)
  ) {
    idx += 1;
  }
  return idx < lineBytes.byteLength && lineBytes[idx] === 0x7b;
}

function decodePreHandshakeLine(
  lineBytes: Uint8Array,
  expectedChallenge: string,
): ParseHelloLineResult {
  if (lineBytes.byteLength === 0) return { status: "ignore" };
  if (lineBytes.byteLength > MAX_HELLO_FRAME_BYTES) return { status: "invalid" };
  if (lineStartsWithJsonObject(lineBytes)) {
    return parseHelloResponseLine(lineBytes, expectedChallenge);
  }
  let sawBrace = false;
  for (let idx = 0; idx < lineBytes.byteLength; idx += 1) {
    if (lineBytes[idx] !== 0x7b) continue;
    sawBrace = true;
    const candidate = parseHelloResponseLine(lineBytes.subarray(idx), expectedChallenge);
    if (candidate.status === "matched") return candidate;
  }
  const lossyText = new TextDecoder("utf-8", { fatal: false }).decode(lineBytes);
  return sawBrace && lossyText.includes(HELLO_PROTOCOL)
    ? { status: "invalid" }
    : { status: "ignore" };
}

export type HelloStreamStep =
  | { status: "pending" }
  | { status: "identified"; identity: HelloIdentity; trailingBytes: Uint8Array }
  | { status: "error"; reason: "invalid_protocol" | "conflicting_response" | "budget_exceeded" };

/**
 * Bounded byte-level JSONL stream decoder for single-shot `hello` probing.
 * Handles fragmented and coalesced frames, enforces 1 KiB/frame and 8 KiB/total caps,
 * rejects conflicting hello_ack frames, and preserves trailing bytes for atomic handoff.
 */
export class HelloStreamDecoder {
  private readonly expectedChallenge: string;
  private readonly maxFrameBytes: number;
  private readonly maxTotalBytes: number;
  private totalBytes = 0;
  private lineBuffer: number[] = [];
  private matchedIdentity: HelloIdentity | null = null;

  constructor(
    expectedChallenge: string,
    options: { maxFrameBytes?: number; maxTotalBytes?: number } = {},
  ) {
    this.expectedChallenge = expectedChallenge;
    this.maxFrameBytes = options.maxFrameBytes ?? MAX_HELLO_FRAME_BYTES;
    this.maxTotalBytes = options.maxTotalBytes ?? MAX_HELLO_TOTAL_BYTES;
  }

  // Only used for an unterminated line (no LF yet) at the 25 ms conflict boundary.
  // Returns true only for a plausible in-progress JSON object that could still become a hello_ack.
  hasPendingPartialProtocolFrame(): boolean {
    if (this.lineBuffer.length === 0 || this.lineBuffer.length > this.maxFrameBytes) return false;
    for (let i = 0; i < this.lineBuffer.length; i += 1) {
      const b = this.lineBuffer[i];
      if (b < 0x20 && b !== 0x09 && b !== 0x0d) return false;
    }
    let text: string;
    try {
      text = new TextDecoder("utf-8", { fatal: true }).decode(new Uint8Array(this.lineBuffer));
    } catch {
      return false;
    }
    const trimmed = text.trimStart();
    if (!trimmed.startsWith("{")) return false;
    const afterBrace = trimmed.slice(1).trimStart();
    if (afterBrace.length > 0 && !afterBrace.startsWith("\"")) return false;
    if (trimmed.includes("}") && !trimmed.includes(HELLO_PROTOCOL)) return false;
    const protoMatch = /"protocol"\s*:\s*"([^"]*)/.exec(trimmed);
    if (protoMatch) {
      const value = protoMatch[1];
      if (!HELLO_PROTOCOL.startsWith(value) && !value.startsWith(HELLO_PROTOCOL)) {
        return false;
      }
    }
    return true;
  }

  feed(chunk: Uint8Array): HelloStreamStep {
    if (chunk.byteLength === 0) return { status: "pending" };
    let trailingStartOffset = -1;
    let matchedInThisChunk = false;

    for (let i = 0; i < chunk.byteLength; i += 1) {
      if (!this.matchedIdentity && ++this.totalBytes > this.maxTotalBytes) {
        return { status: "error", reason: "budget_exceeded" };
      }
      const byte = chunk[i];
      if (byte === 0x0a) {
        if (this.matchedIdentity && this.lineBuffer.length > this.maxFrameBytes) {
          this.lineBuffer = [];
          continue;
        }
        const lineBytes = new Uint8Array(this.lineBuffer);
        this.lineBuffer = [];
        const result = this.matchedIdentity === null
          ? decodePreHandshakeLine(lineBytes, this.expectedChallenge)
          : parseHelloResponseLine(lineBytes, this.expectedChallenge);
        if (result.status === "invalid") {
          // Once a valid hello_ack has already been matched, non-hello business data
          // (including binary payloads) MUST NOT be misclassified as invalid_protocol;
          // only conflicting hello_ack frames should abort the probe.
          if (this.matchedIdentity === null) {
            return { status: "error", reason: "invalid_protocol" };
          }
          continue;
        }
        if (result.status === "matched") {
          if (this.matchedIdentity === null) {
            this.matchedIdentity = result.identity;
            trailingStartOffset = i + 1;
            matchedInThisChunk = true;
          } else if (
            this.matchedIdentity.deviceModel !== result.identity.deviceModel
            || this.matchedIdentity.pluginIdHint !== result.identity.pluginIdHint
          ) {
            return { status: "error", reason: "conflicting_response" };
          }
        }
      } else {
        // Keep at most one byte beyond the limit to skip long business lines until LF.
        if (this.lineBuffer.length <= this.maxFrameBytes) this.lineBuffer.push(byte);
        if (!this.matchedIdentity && this.lineBuffer.length > this.maxFrameBytes) {
          return { status: "error", reason: "budget_exceeded" };
        }
      }
    }

    if (this.matchedIdentity !== null) {
      const trailing = matchedInThisChunk && trailingStartOffset >= 0 && trailingStartOffset < chunk.byteLength
        ? chunk.slice(trailingStartOffset)
        : new Uint8Array(0);
      return {
        status: "identified",
        identity: this.matchedIdentity,
        trailingBytes: trailing,
      };
    }

    return { status: "pending" };
  }
}
