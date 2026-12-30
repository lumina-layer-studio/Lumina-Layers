import type { WorkshopInstallSource } from "../runtime/health";
import type { SerialLeaseHandle } from "../serial/types";
import {
  createV3HostApi,
  type ManagedV3HostApi,
  type MeasurementJobOffer,
  type V3PluginHostApi,
  type WorkshopHostUiContext,
} from "./hostApi";
import type { V3ContributionSlot } from "./registry";
import type { WorkflowSnapshot } from "./workflowTypes";

export type { MeasurementJobOffer, WorkshopHostUiContext } from "./hostApi";

export interface V3PluginManifest {
  manifestVersion: 3;
  id: string;
  version: string;
  entry: string;
  nativeApi: { min: string; maxExclusive: string };
  requiredCapabilities?: readonly string[];
  optionalCapabilities?: readonly string[];
  source: WorkshopInstallSource | "local-dev" | "builtin";
  localDevId?: string;
}

export interface V3PluginModuleExports {
  activate(host: V3PluginHostApi, signal: AbortSignal): Promise<void> | void;
  mount?(
    slot: V3ContributionSlot,
    container: HTMLElement,
    toolbar?: HTMLElement | null,
  ): (() => void) | void;
  onJobOffer?(offer: MeasurementJobOffer | null): Promise<void> | void;
  onSerialLease?(lease: SerialLeaseHandle): Promise<void> | void;
  dispose?(): Promise<void> | void;
}

export interface ActivateV3Options {
  moduleLoader?: (url: string) => Promise<V3PluginModuleExports>;
  grantedOptionalCapabilities?: readonly string[];
  apiBaseUrl?: string;
  fetchImpl?: typeof fetch;
  onNotify?: (level: "info" | "success" | "warning" | "error", message: string) => void;
  cacheBustToken?: string;
  reuseActive?: boolean;
  expectedGeneration?: number;
}

interface ActivePluginInstance {
  readonly instanceKey: string;
  readonly generation: number;
  readonly manifest: V3PluginManifest;
  readonly exports: V3PluginModuleExports;
  readonly managedHost: ManagedV3HostApi;
  readonly abortController: AbortController;
  readonly activeMounts: Map<string, () => void>;
  jobOffer?: MeasurementJobOffer | null;
  desktopSerialOwnerId?: string | null;
  disposed: boolean;
}

const HOST_NATIVE_API_VERSION = "1.0.0";
const SUPPORTED_CAPABILITIES = new Set([
  "serial",
  "materials",
  "optical",
  "ui",
  "storage",
  "workflow/1",
]);

function parseSemver(v: string): [number, number, number] {
  const parts = v.split("-")[0].split(".").map((n) => Number.parseInt(n, 10));
  if (parts.length !== 3 || parts.some((n) => !Number.isFinite(n))) {
    throw new Error(`Invalid SemVer: ${v}`);
  }
  return [parts[0], parts[1], parts[2]];
}

function compareSemver(a: string, b: string): number {
  const [a0, a1, a2] = parseSemver(a);
  const [b0, b1, b2] = parseSemver(b);
  if (a0 !== b0) return a0 - b0;
  if (a1 !== b1) return a1 - b1;
  return a2 - b2;
}

export function isNativeApiCompatible(
  range: { min: string; maxExclusive: string },
  hostVersion = HOST_NATIVE_API_VERSION,
): boolean {
  return (
    compareSemver(hostVersion, range.min) >= 0
    && compareSemver(hostVersion, range.maxExclusive) < 0
  );
}

/**
 * Desandboxed Workshop v3 native ES module runtime.
 * - Per-module serialized activate/dispose queue with monotonic generation guards
 *   (prevents concurrent activate() races and leaked dispose()).
 * - Never auto-grants `optionalCapabilities`.
 * - Strict teardown order: revoke registrations & capability permissions FIRST,
 *   then abort tasks & close resources & unmount views, then run plugin `dispose()`.
 * - Verifies `serial` capability & lease owner match before attaching a serial lease.
 */
export class WorkshopV3Runtime {
  private generation = 0;
  private readonly instances = new Map<string, ActivePluginInstance>();
  private readonly moduleGenerations = new Map<string, number>();
  private readonly opQueues = new Map<string, Promise<void>>();
  private readonly builtinModules = new Map<string, V3PluginModuleExports>();
  private readonly localDevFingerprints = new Map<string, string>();
  private workflowSnapshotProvider: (() => WorkflowSnapshot) | null = null;
  private workflowSnapshotSubscriber: ((listener: (snapshot: WorkflowSnapshot) => void) => () => void) | null = null;
  private uiContextProvider: (() => WorkshopHostUiContext) | null = null;
  private uiContextSubscriber: ((listener: (context: WorkshopHostUiContext) => void) => () => void) | null = null;

  configureWorkflowBridge(
    getSnapshot: () => WorkflowSnapshot,
    subscribe: (listener: (snapshot: WorkflowSnapshot) => void) => () => void,
  ): void {
    this.workflowSnapshotProvider = getSnapshot;
    this.workflowSnapshotSubscriber = subscribe;
  }

  configureUiContextBridge(
    getContext: () => WorkshopHostUiContext,
    subscribe: (listener: (context: WorkshopHostUiContext) => void) => () => void,
  ): void {
    this.uiContextProvider = getContext;
    this.uiContextSubscriber = subscribe;
  }

  registerBuiltinModule(moduleId: string, exports: V3PluginModuleExports): void {
    this.builtinModules.set(moduleId, exports);
  }

  getActiveInstance(moduleId: string): { instanceKey: string; manifest: V3PluginManifest } | null {
    const inst = this.instances.get(moduleId);
    if (!inst || inst.disposed) return null;
    return { instanceKey: inst.instanceKey, manifest: inst.manifest };
  }

  listActiveInstances(): Array<{ instanceKey: string; manifest: V3PluginManifest }> {
    const list: Array<{ instanceKey: string; manifest: V3PluginManifest }> = [];
    for (const inst of this.instances.values()) {
      if (!inst.disposed) {
        list.push({ instanceKey: inst.instanceKey, manifest: inst.manifest });
      }
    }
    return list;
  }

  private enqueueModuleOp<T>(moduleId: string, task: () => Promise<T>): Promise<T> {
    const prev = this.opQueues.get(moduleId) ?? Promise.resolve();
    const run = prev.catch(() => {}).then(task);
    const tail = run.then(
      () => undefined,
      () => undefined,
    );
    this.opQueues.set(moduleId, tail);
    void tail.finally(() => {
      if (this.opQueues.get(moduleId) === tail) {
        this.opQueues.delete(moduleId);
      }
    });
    return run;
  }

  async activate(
    manifest: V3PluginManifest,
    options: ActivateV3Options = {},
  ): Promise<string> {
    if (manifest.manifestVersion !== 3) {
      throw new Error(`Unsupported manifestVersion for v3 runtime: ${manifest.manifestVersion}`);
    }
    if (!isNativeApiCompatible(manifest.nativeApi)) {
      throw new Error(
        `Plugin ${manifest.id}@${manifest.version} requires nativeApi [${manifest.nativeApi.min}, ${manifest.nativeApi.maxExclusive})`,
      );
    }

    const required = manifest.requiredCapabilities ?? [];
    const unknown = required.filter((cap) => !SUPPORTED_CAPABILITIES.has(cap));
    if (unknown.length > 0) {
      throw new Error(`Unsupported required capabilities: ${unknown.join(", ")}`);
    }

    const declaredOptional = new Set(manifest.optionalCapabilities ?? []);
    const approvedOptional = (options.grantedOptionalCapabilities ?? []).filter(
      (cap) => declaredOptional.has(cap) && SUPPORTED_CAPABILITIES.has(cap),
    );

    return this.enqueueModuleOp(manifest.id, async () => {
      if (
        options.expectedGeneration !== undefined
        && (this.moduleGenerations.get(manifest.id) ?? 0) !== options.expectedGeneration
      ) {
        throw new Error(`Workshop v3 activation superseded for ${manifest.id}`);
      }
      if (options.reuseActive) {
        const active = this.getActiveInstance(manifest.id);
        if (active) {
          if (active.manifest.version !== manifest.version) throw new Error("active_instance_version_stale");
          return active.instanceKey;
        }
      }
      await this.disposeImmediate(manifest.id);

      this.generation += 1;
      const myGen = this.generation;
      this.moduleGenerations.set(manifest.id, myGen);
      const instanceKey = `${manifest.source}:${manifest.id}@${manifest.version}#g${myGen}`;

      const exports = await this.loadModuleExports(
        manifest,
        options.moduleLoader,
        options.cacheBustToken,
      );
      if (this.moduleGenerations.get(manifest.id) !== myGen) {
        throw new Error(`Workshop v3 activation superseded for ${manifest.id}`);
      }
      if (typeof exports.activate !== "function") {
        throw new Error(`Workshop v3 module ${manifest.id} does not export activate(host, signal)`);
      }

      // Only grant declared required capabilities + explicitly user-approved optional capabilities.
      const granted = new Set<string>([...required, ...approvedOptional]);

      const abortController = new AbortController();
      const managedHost = createV3HostApi({
        instanceKey,
        moduleId: manifest.id,
        version: manifest.version,
        grantedCapabilities: granted,
        apiBaseUrl: options.apiBaseUrl,
        fetchImpl: options.fetchImpl,
        getWorkflowSnapshot: this.workflowSnapshotProvider ?? undefined,
        subscribeWorkflowSnapshot: this.workflowSnapshotSubscriber ?? undefined,
        getUiContext: this.uiContextProvider ?? undefined,
        subscribeUiContext: this.uiContextSubscriber ?? undefined,
        onNotify: options.onNotify,
      });

      const instance: ActivePluginInstance = {
        instanceKey,
        generation: myGen,
        manifest,
        exports,
        managedHost,
        abortController,
        activeMounts: new Map(),
        disposed: false,
      };
      this.instances.set(manifest.id, instance);

      try {
        await exports.activate(managedHost.api, abortController.signal);
      } catch (err) {
        await this.disposeInstance(instance);
        throw err;
      }

      if (this.moduleGenerations.get(manifest.id) !== myGen || instance.disposed) {
        await this.disposeInstance(instance);
        throw new Error(`Workshop v3 activation superseded for ${manifest.id}`);
      }

      return instanceKey;
    });
  }

  /**
   * Poll the local-dev directory fingerprint endpoint and reload ONLY when files on disk changed.
   */
  async checkLocalDevReload(
    manifest: V3PluginManifest,
    options: ActivateV3Options = {},
  ): Promise<boolean> {
    if (manifest.source !== "local-dev") return false;
    const devId = manifest.localDevId || manifest.id;
    const apiBase = (options.apiBaseUrl ?? "/api/workshop/v1").replace(/\/+$/, "");
    const doFetch = options.fetchImpl ?? fetch;
    const resp = await doFetch(
      `${apiBase}/v3/local-dev/${encodeURIComponent(devId)}/version`,
      { method: "GET" },
    );
    if (!resp.ok) return false;
    const payload = (await resp.json()) as { fingerprint?: string };
    const nextFp = payload.fingerprint;
    if (!nextFp) return false;
    const prevFp = this.localDevFingerprints.get(devId);
    if (prevFp === nextFp && this.getActiveInstance(manifest.id) !== null) {
      return false;
    }
    this.localDevFingerprints.set(devId, nextFp);
    await this.activate(manifest, { ...options, cacheBustToken: nextFp });
    return true;
  }

  mount(
    moduleId: string,
    slot: V3ContributionSlot,
    container: HTMLElement,
    toolbar?: HTMLElement | null,
  ): () => void {
    const inst = this.instances.get(moduleId);
    if (!inst || inst.disposed) {
      throw new Error(`Workshop v3 plugin ${moduleId} is not active`);
    }
    const mountKey = `${slot}:${Math.random().toString(36).slice(2, 8)}`;
    const cleanup = inst.exports.mount?.(slot, container, toolbar);
    const unmount = () => {
      if (!inst.activeMounts.has(mountKey)) return;
      inst.activeMounts.delete(mountKey);
      try {
        cleanup?.();
      } catch {
        // Isolate plugin unmount errors.
      }
    };
    inst.activeMounts.set(mountKey, unmount);
    return unmount;
  }

  getModuleGeneration(moduleId: string): number {
    return this.moduleGenerations.get(moduleId) ?? 0;
  }

  snapshotModuleGenerations(): Map<string, number> {
    return new Map(this.moduleGenerations);
  }

  snapshotActiveInstances(): Map<string, { instanceKey: string; generation: number }> {
    const out = new Map<string, { instanceKey: string; generation: number }>();
    for (const [id, inst] of this.instances) {
      if (!inst.disposed && !inst.abortController.signal.aborted) {
        out.set(id, { instanceKey: inst.instanceKey, generation: inst.generation });
      }
    }
    return out;
  }

  waitForInstanceReady(moduleId: string, expectedInstanceKey: string): Promise<boolean> {
    return this.enqueueModuleOp(moduleId, async () => {
      const inst = this.instances.get(moduleId);
      return Boolean(
        inst
        && !inst.disposed
        && !inst.abortController.signal.aborted
        && this.moduleGenerations.get(moduleId) === inst.generation
        && inst.instanceKey === expectedInstanceKey,
      );
    });
  }

  hasDesktopSerialOwner(moduleId: string, expectedInstanceKey?: string): boolean {
    const inst = this.instances.get(moduleId);
    return Boolean(
      inst
      && !inst.disposed
      && !inst.abortController.signal.aborted
      && (!expectedInstanceKey || inst.instanceKey === expectedInstanceKey)
      && inst.desktopSerialOwnerId,
    );
  }

  bindDesktopSerialOwner(moduleId: string, hostOwnerInstanceId: string): void {
    const inst = this.instances.get(moduleId);
    if (!inst || inst.disposed) return;
    inst.desktopSerialOwnerId = hostOwnerInstanceId;
    inst.managedHost.bindDesktopSerialOwner(hostOwnerInstanceId);
  }

  bindDesktopSerialOwnerIfMatch(
    moduleId: string,
    expectedInstanceKey: string,
    hostOwnerInstanceId: string,
  ): boolean {
    const inst = this.instances.get(moduleId);
    if (
      !inst
      || inst.disposed
      || inst.abortController.signal.aborted
      || this.moduleGenerations.get(moduleId) !== inst.generation
      || inst.instanceKey !== expectedInstanceKey
    ) {
      return false;
    }
    inst.desktopSerialOwnerId = hostOwnerInstanceId;
    inst.managedHost.bindDesktopSerialOwner(hostOwnerInstanceId);
    return true;
  }

  async disposeIfInstance(moduleId: string, expectedInstanceKey: string): Promise<boolean> {
    const active = this.instances.get(moduleId);
    if (active && !active.disposed && active.instanceKey === expectedInstanceKey) {
      this.generation += 1;
      this.moduleGenerations.set(moduleId, this.generation);
      active.managedHost.revokePermissionsAndRegistrations();
      active.abortController.abort();
    }
    return this.enqueueModuleOp(moduleId, async () => {
      const inst = this.instances.get(moduleId);
      if (!inst || inst.instanceKey !== expectedInstanceKey) return false;
      await this.disposeInstance(inst);
      return true;
    });
  }

  getJobOffer(moduleId: string): MeasurementJobOffer | null {
    return this.instances.get(moduleId)?.jobOffer ?? null;
  }

  activeMeasurementModule(): string | undefined {
    let candidate: string | undefined;
    for (const [id, inst] of this.instances) {
      if (inst.disposed || !inst.exports.onJobOffer || !inst.managedHost.hasCapability("materials")) continue;
      candidate ??= id;
      if (inst.managedHost.hasCapability("serial") && inst.managedHost.api.serial.getActiveLeases().some(lease => lease.isOpen)) {
        return id;
      }
    }
    return candidate;
  }

  listActiveMeasurementCandidates(): Array<{ moduleId: string; instanceKey: string; version: string; hasOpenSerial: boolean }> {
    const out: Array<{ moduleId: string; instanceKey: string; version: string; hasOpenSerial: boolean }> = [];
    for (const [id, inst] of this.instances) {
      if (inst.disposed || !inst.exports.onJobOffer) continue;
      const hasOpenSerial =
        inst.managedHost.hasCapability("serial")
        && inst.managedHost.api.serial.getActiveLeases().some(lease => lease.isOpen);
      out.push({ moduleId: id, instanceKey: inst.instanceKey, version: inst.manifest.version, hasOpenSerial });
    }
    out.sort((a, b) => Number(b.hasOpenSerial) - Number(a.hasOpenSerial));
    return out;
  }

  dispatchJobOffer(
    moduleId: string,
    offer: MeasurementJobOffer | null,
    options: { expectedInstanceKey?: string; shouldCancel?: () => boolean } = {},
  ): Promise<boolean> {
    // Resolve the instance inside the activation queue. Pending submissions keep their own payload.
    return this.enqueueModuleOp(moduleId, async () => {
      if (options.shouldCancel?.()) return false;
      const inst = this.instances.get(moduleId);
      if (
        !inst
        || inst.disposed
        || inst.abortController.signal.aborted
        || this.moduleGenerations.get(moduleId) !== inst.generation
        || (options.expectedInstanceKey && inst.instanceKey !== options.expectedInstanceKey)
        || !inst.exports.onJobOffer
        || !inst.managedHost.hasCapability("materials")
      ) {
        return false;
      }
      await inst.exports.onJobOffer(offer);
      if (
        inst.disposed
        || inst.abortController.signal.aborted
        || this.instances.get(moduleId) !== inst
        || this.moduleGenerations.get(moduleId) !== inst.generation
      ) {
        return false;
      }
      inst.jobOffer = offer;
      return true;
    });
  }

  async attachSerialLease(moduleId: string, lease: SerialLeaseHandle): Promise<void> {
    const inst = this.instances.get(moduleId);
    if (!inst || inst.disposed) {
      await lease.close().catch(() => {});
      throw new Error(`Workshop v3 plugin ${moduleId} is not active`);
    }
    if (!inst.managedHost.hasCapability("serial")) {
      await lease.close().catch(() => {});
      throw new Error(`Capability "serial" not granted to ${moduleId}`);
    }
    if (
      lease.ownerInstanceId !== inst.instanceKey
      && lease.ownerInstanceId !== inst.desktopSerialOwnerId
    ) {
      await lease.close().catch(() => {});
      throw new Error(`Serial lease owner mismatch for ${moduleId}`);
    }
    inst.managedHost.adoptSerialLease(lease);
    try {
      await inst.exports.onSerialLease?.(lease);
    } catch (err) {
      await inst.managedHost.releaseSerialLease(lease).catch(() => {});
      throw err;
    }
  }

  private async disposeInstance(inst: ActivePluginInstance): Promise<void> {
    if (inst.disposed) return;
    inst.disposed = true;
    if (this.instances.get(inst.manifest.id) === inst) {
      this.instances.delete(inst.manifest.id);
    }

    // 1. Revoke registrations & capability permissions FIRST (synchronous!)
    inst.managedHost.revokePermissionsAndRegistrations();

    // 2. Abort background tasks, unmount views, and close leases / object URLs
    inst.abortController.abort();
    for (const unmount of Array.from(inst.activeMounts.values())) {
      unmount();
    }
    inst.activeMounts.clear();
    await inst.managedHost.closeResources();

    // 3. Run plugin dispose() idempotently
    try {
      await inst.exports.dispose?.();
    } catch {
      // Plugin dispose errors must not break host teardown.
    }
  }

  private async disposeImmediate(moduleId: string): Promise<void> {
    const inst = this.instances.get(moduleId);
    if (!inst) return;
    await this.disposeInstance(inst);
  }

  async dispose(moduleId: string): Promise<void> {
    this.generation += 1;
    this.moduleGenerations.set(moduleId, this.generation);
    const active = this.instances.get(moduleId);
    if (active && !active.disposed) {
      active.managedHost.revokePermissionsAndRegistrations();
      active.abortController.abort();
    }
    return this.enqueueModuleOp(moduleId, () => this.disposeImmediate(moduleId));
  }

  async disposeAll(): Promise<void> {
    const ids = new Set<string>([
      ...Array.from(this.instances.keys()),
      ...Array.from(this.opQueues.keys()),
    ]);
    await Promise.all(Array.from(ids, (id) => this.dispose(id)));
  }

  private async loadModuleExports(
    manifest: V3PluginManifest,
    customLoader?: (url: string) => Promise<V3PluginModuleExports>,
    cacheBustToken?: string,
  ): Promise<V3PluginModuleExports> {
    if (manifest.source === "builtin") {
      const builtin = this.builtinModules.get(manifest.id);
      if (!builtin) throw new Error(`Unknown built-in Workshop v3 plugin: ${manifest.id}`);
      return builtin;
    }

    const entryPath = manifest.entry.replace(/^\/+/, "");
    const bust = cacheBustToken ? `?v=${encodeURIComponent(cacheBustToken)}` : `?t=${Date.now()}`;
    const url =
      manifest.source === "local-dev"
        ? `/api/workshop/v1/v3/local-dev/${encodeURIComponent(manifest.localDevId || manifest.id)}/assets/${entryPath}${bust}`
        : `/api/workshop/v1/v3/modules/${encodeURIComponent(manifest.id)}/${encodeURIComponent(manifest.version)}/assets/${entryPath}`;

    if (customLoader) {
      return customLoader(url);
    }
    return (await import(/* @vite-ignore */ url)) as V3PluginModuleExports;
  }
}

export const workshopV3Runtime = new WorkshopV3Runtime();
