export type SerialTransportKind =
  | "desktop-native"
  | "web-serial"
  | "unavailable";

export type SerialErrorCode =
  | "user_cancelled"
  | "policy_disabled"
  | "permission_revoked"
  | "browser_unsupported"
  | "serial_binding_missing"
  | "serial_no_ports"
  | "serial_all_ports_busy"
  | "serial_port_busy"
  | "serial_open_failed"
  | "serial_write_failed"
  | "serial_close_failed"
  | "serial_operation_timeout"
  | "serial_worker_exited"
  | "serial_data_overflow"
  | "invalid_lease"
  | "lease_not_open"
  | "port_faulted_worker_stuck"
  | "untrusted_sender"
  | "unknown_error";

export type SerialLeaseEvent =
  | { type: "data"; data: Uint8Array }
  | { type: "closed"; reason: string }
  | { type: "error"; error: SerialErrorCode | string };

export interface SerialLeaseHandle {
  readonly leaseId: string;
  readonly ownerInstanceId: string;
  readonly generation: number;
  readonly displayLabel: string;
  readonly transport: SerialTransportKind;
  readonly isOpen: boolean;
  write(bytes: Uint8Array, signal?: AbortSignal): Promise<void>;
  subscribe(listener: (event: SerialLeaseEvent) => void): () => void;
  close(): Promise<void>;
}

export interface HelloRequestFrame {
  protocol: "lumina.hardware.hello";
  version: 1;
  type: "hello";
  challenge: string;
}

export interface HelloIdentity {
  deviceModel: string;
  pluginIdHint: string | null;
}

export type HelloProbeOutcome =
  | {
      status: "identified";
      identity: HelloIdentity;
      displayLabel: string;
      /**
       * Atomically hand off the already-open serial lease to an enabled, user-confirmed plugin.
       * Invalidates the probe token immediately without closing and reopening the port.
       */
      handoffTo: (nextOwnerInstanceId: string) => Promise<SerialLeaseHandle>;
      /** Release the open probe lease (e.g., when user cancels or needs to download/install). */
      release: () => Promise<void>;
    }
  | {
      status: "unidentified";
      reason: "no_response" | "invalid_protocol" | "conflicting_response" | "budget_exceeded";
    }
  | {
      status: "cancelled";
    }
  | {
      status: "error";
      error: SerialErrorCode;
      message?: string;
    };

export interface DesktopSerialIpcBridge {
  status: () => Promise<{ status: string; error?: string | null; activeLeaseCount?: number }>;
  requestProbeLease?: () => Promise<{
    status: string;
    leaseHandle?: string;
    ownerInstanceId?: string;
    generation?: number;
    displayLabel?: string;
    error?: string;
  }>;
  requestPluginLease?: (ownerInstanceId: string) => Promise<{
    status: string;
    leaseHandle?: string;
    ownerInstanceId?: string;
    generation?: number;
    displayLabel?: string;
    error?: string;
  }>;
  requestLease?: (ownerInstanceId: string) => Promise<{
    status: string;
    leaseHandle?: string;
    ownerInstanceId?: string;
    generation?: number;
    displayLabel?: string;
    error?: string;
  }>;
  registerPluginOwner?: (payload: {
    ownerInstanceId?: string;
    moduleId: string;
    version: string;
    capabilities?: string[];
  }) => Promise<{
    ok: boolean;
    ownerInstanceId?: string;
    grantedCapabilities?: string[];
    error?: string | null;
  }>;
  revokePluginOwner?: (ownerInstanceId: string) => Promise<{ ok: boolean; error?: string | null }>;
  open: (leaseHandle: string, options?: { baudRate?: number }) => Promise<{ status: string; error?: string }>;
  write: (leaseHandle: string, bytes: Uint8Array) => Promise<{ status: string; error?: string }>;
  pauseLease?: (leaseHandle: string) => Promise<{ status: string; generation?: number; bufferedCount?: number; error?: string }>;
  handoff: (
    leaseHandle: string,
    payload: { nextOwnerInstanceId: string; trailingBytes?: Uint8Array; authContext?: Record<string, unknown> },
  ) => Promise<{
    status: string;
    leaseHandle?: string;
    ownerInstanceId?: string;
    generation?: number;
    displayLabel?: string;
    error?: string;
  }>;
  resumeLease: (leaseHandle: string) => Promise<{ status: string; flushedCount?: number; error?: string }>;
  close: (leaseHandle: string) => Promise<{ status: string; error?: string }>;
  releaseProbeLeases?: () => Promise<{ status: string; releasedCount?: number; error?: string }>;
  releaseOwner?: (ownerInstanceId: string) => Promise<{ status: string; releasedCount?: number; error?: string }>;
  subscribeLease: (
    leaseHandle: string,
    listener: (payload: {
      generation: number;
      type: "data" | "closed" | "error";
      data?: Uint8Array;
      reason?: string;
      error?: string;
    }) => void,
  ) => () => void;
}
