import type { WorkflowProvider, WorkshopFormSelection } from "./workflowTypes";

export type V3ContributionSlot =
  | "workspace.tab"
  /** Registration-only in v3 foundation phase; materials tab mounting ships in a follow-up PR. */
  | "materials.tab"
  | "converter.form"
  | "converter.controls";

export interface V3UiContribution {
  readonly id: string;
  readonly slot: V3ContributionSlot;
  readonly title: string;
  readonly titleByLocale?: Readonly<Record<"zh" | "en", string>>;
  readonly requiredCapabilities?: readonly string[];
  readonly supportedInputs?: readonly ("raster" | "svg")[];
  readonly paramsSchemaVersion?: number;
  /** Optional property keys this control writes, used to detect conflicts between additive controls. */
  readonly writesProperties?: readonly string[];
}

export interface RegisteredV3Contribution extends V3UiContribution {
  readonly instanceKey: string;
  readonly moduleId: string;
  readonly version: string;
  readonly qualifiedId: string;
}

export interface RegisteredWorkflowProvider {
  readonly instanceKey: string;
  readonly moduleId: string;
  readonly version: string;
  readonly qualifiedId: string;
  readonly provider: WorkflowProvider;
}

export interface ControlConflict {
  readonly property: string;
  readonly contributorIds: readonly string[];
}

/**
 * Unified revocable registry for Workshop v3 UI contributions and workflow providers.
 * - Single active primary form at a time;
 * - Additive converter controls have deterministic ordering & explicit conflict reporting;
 * - Revoking an instance atomically removes every contribution & provider it registered.
 */
export class WorkshopV3ContributionRegistry {
  private readonly contributions = new Map<string, RegisteredV3Contribution>();
  private readonly providers = new Map<string, RegisteredWorkflowProvider>();
  private readonly listeners = new Set<() => void>();

  private notify(): void {
    for (const listener of Array.from(this.listeners)) {
      try {
        listener();
      } catch {
        // Isolate subscriber exceptions.
      }
    }
  }

  subscribe(listener: () => void): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  registerContribution(
    instanceKey: string,
    moduleId: string,
    version: string,
    contribution: V3UiContribution,
  ): () => void {
    const qualifiedId = `${moduleId}/${contribution.id}`;
    if (this.contributions.has(qualifiedId)) {
      throw new Error(`Duplicate Workshop v3 contribution id: ${qualifiedId}`);
    }
    const entry: RegisteredV3Contribution = {
      ...contribution,
      instanceKey,
      moduleId,
      version,
      qualifiedId,
    };
    this.contributions.set(qualifiedId, entry);
    this.notify();
    return () => {
      if (this.contributions.get(qualifiedId)?.instanceKey === instanceKey) {
        this.contributions.delete(qualifiedId);
        this.notify();
      }
    };
  }

  registerWorkflowProvider(
    instanceKey: string,
    moduleId: string,
    version: string,
    provider: WorkflowProvider,
  ): () => void {
    const qualifiedId = provider.id.startsWith(`${moduleId}/`)
      ? provider.id
      : `${moduleId}/${provider.id}`;
    if (this.providers.has(qualifiedId)) {
      throw new Error(`Duplicate Workshop v3 workflow provider id: ${qualifiedId}`);
    }
    const entry: RegisteredWorkflowProvider = {
      instanceKey,
      moduleId,
      version,
      qualifiedId,
      provider,
    };
    this.providers.set(qualifiedId, entry);
    this.notify();
    return () => {
      if (this.providers.get(qualifiedId)?.instanceKey === instanceKey) {
        this.providers.delete(qualifiedId);
        this.notify();
      }
    };
  }

  revokeInstance(instanceKey: string): void {
    let changed = false;
    for (const [key, item] of Array.from(this.contributions.entries())) {
      if (item.instanceKey === instanceKey) {
        this.contributions.delete(key);
        changed = true;
      }
    }
    for (const [key, item] of Array.from(this.providers.entries())) {
      if (item.instanceKey === instanceKey) {
        this.providers.delete(key);
        changed = true;
      }
    }
    if (changed) this.notify();
  }

  listBySlot(slot: V3ContributionSlot): RegisteredV3Contribution[] {
    return Array.from(this.contributions.values())
      .filter((item) => item.slot === slot)
      .sort((a, b) => a.qualifiedId.localeCompare(b.qualifiedId));
  }

  getProviderByFormId(formId: string): RegisteredWorkflowProvider | null {
    const matches = Array.from(this.providers.values())
      .filter((item) => item.provider.formId === formId)
      .sort((a, b) => a.qualifiedId.localeCompare(b.qualifiedId));
    return matches[0] ?? null;
  }

  /**
   * Strict match verifying formId, full module-qualified providerId, providerVersion,
   * and paramsSchemaVersion. Never silently substitutes another module's provider or version.
   */
  getMatchingProvider(selection: WorkshopFormSelection): RegisteredWorkflowProvider | null {
    const matches = Array.from(this.providers.values())
      .filter((item) => {
        if (
          item.provider.formId !== selection.formId
          || item.provider.version !== selection.providerVersion
          || item.provider.schemaVersion !== selection.schemaVersion
        ) {
          return false;
        }
        if (item.qualifiedId === selection.providerId) {
          return true;
        }
        // Legacy compatibility for bare short providerId only when formId explicitly scopes to the same module.
        if (
          !selection.providerId.includes("/")
          && selection.formId.startsWith(`${item.moduleId}/`)
          && (item.provider.id === selection.providerId
            || item.qualifiedId === `${item.moduleId}/${selection.providerId}`)
        ) {
          return true;
        }
        return false;
      })
      .sort((a, b) => a.qualifiedId.localeCompare(b.qualifiedId));
    return matches[0] ?? null;
  }

  getProviderById(qualifiedOrProviderId: string): RegisteredWorkflowProvider | null {
    const direct = this.providers.get(qualifiedOrProviderId);
    if (direct) return direct;
    return (
      Array.from(this.providers.values()).find(
        (item) => item.provider.id === qualifiedOrProviderId,
      ) ?? null
    );
  }

  /**
   * Detect property write conflicts among active additive `converter.controls`
   * so two plugins writing the same property never silently overwrite each other.
   */
  detectControlConflicts(enabledControlIds?: ReadonlySet<string>): ControlConflict[] {
    const writers = new Map<string, string[]>();
    for (const item of this.listBySlot("converter.controls")) {
      if (enabledControlIds && !enabledControlIds.has(item.qualifiedId)) continue;
      for (const prop of item.writesProperties ?? []) {
        const list = writers.get(prop) ?? [];
        list.push(item.qualifiedId);
        writers.set(prop, list);
      }
    }
    const conflicts: ControlConflict[] = [];
    for (const [property, contributorIds] of writers.entries()) {
      if (contributorIds.length > 1) {
        conflicts.push({ property, contributorIds });
      }
    }
    return conflicts.sort((a, b) => a.property.localeCompare(b.property));
  }
}

export const workshopV3Registry = new WorkshopV3ContributionRegistry();
