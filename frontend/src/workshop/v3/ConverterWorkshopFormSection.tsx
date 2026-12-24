import React, { useEffect, useState, useSyncExternalStore } from "react";
import Button from "../../components/ui/Button";
import { useSettingsStore } from "../../stores/settingsStore";
import { useConverterStore } from "../../stores/converter";
import { useProjectSessionStore } from "../../stores/projectSessionStore";
import { activateForkedProjectCopy, reopenPreservedProject, useProjectUi } from "../../project/controller";
import type { JsonValue, ProjectSnapshot, WorkflowDocument } from "../../project/types";
import type { WorkshopFormSelection } from "./workflowTypes";
import { tRuntime } from "../../i18n/runtime";
import { ensureWorkshopV3Bootstrapped } from "./bootstrap";
import { workshopV3Registry } from "./registry";
import { V3PluginErrorBoundary } from "./V3PluginErrorBoundary";
import { evaluateWorkshopFormExportGuard } from "./workflowBridge";

let registrySnapshotVersion = 0;
const subscribeRegistry = (cb: () => void) =>
  workshopV3Registry.subscribe(() => {
    registrySnapshotVersion += 1;
    cb();
  });
const getRegistrySnapshot = () => registrySnapshotVersion;

const ConverterWorkshopFormInner: React.FC = () => {
  const language = useSettingsStore((s) => s.language);
  const isZh = language === "zh";
  const workshopForm = useConverterStore((s) => s.workshopForm);
  const setWorkshopForm = (next: typeof workshopForm) =>
    useConverterStore.setState({ workshopForm: next });
  const activeSnapshot = useProjectSessionStore((s) => s.snapshot);
  const preservedSnapshots = useProjectSessionStore((s) => s.preservedSnapshots);
  const projectSessionStatus = useProjectSessionStore((s) => s.status);
  const projectOperationBusy =
    projectSessionStatus === "saving"
    || projectSessionStatus === "opening"
    || projectSessionStatus === "recovering";
  const preservedSourceProjectId =
    activeSnapshot?.project.sourceProjectId &&
    preservedSnapshots[activeSnapshot.project.sourceProjectId]
      ? activeSnapshot.project.sourceProjectId
      : null;
  const [flatCopy, setFlatCopy] = useState<ProjectSnapshot | null>(null);

  useEffect(() => {
    ensureWorkshopV3Bootstrapped();
  }, []);

  useSyncExternalStore(subscribeRegistry, getRegistrySnapshot, getRegistrySnapshot);

  const formContributions = workshopV3Registry.listBySlot("converter.form");
  const controlConflicts = workshopV3Registry.detectControlConflicts();
  const hasForms = formContributions.length > 0 || workshopForm !== null;
  const showSection = hasForms || controlConflicts.length > 0;
  if (!showSection && !preservedSourceProjectId) return null;

  const exportGuard = evaluateWorkshopFormExportGuard(workshopForm);

  const selectFlat = () => setWorkshopForm(null);

  // P1-10: Never overwrite/clear the original missing-plugin project's workshopForm in-place.
  // Fork an independent flat project snapshot while preserving the original project's snapshot & form state.
  const duplicateAsFlatProject = () => {
    if (!workshopForm) return;
    const preservedForm: WorkshopFormSelection = {
      ...workshopForm,
      params: { ...workshopForm.params },
      managedAssetRefs: [...workshopForm.managedAssetRefs],
    };
    const copyId = `flat-copy-${Date.now()}`;
    const serializedForm = JSON.parse(JSON.stringify(preservedForm)) as JsonValue;

    const patchConverterDocs = (
      docs: Record<string, WorkflowDocument>,
      formValue: JsonValue,
    ): Record<string, WorkflowDocument> => {
      const next: Record<string, WorkflowDocument> = {};
      let touchedConverter = false;
      for (const [docId, doc] of Object.entries(docs)) {
        if (doc.kind === "converter" || docId === "converter") {
          touchedConverter = true;
          next[docId] = {
            ...doc,
            payload: {
              ...doc.payload,
              workshopForm: formValue,
            },
          };
        } else {
          next[docId] = doc;
        }
      }
      if (!touchedConverter) {
        next.converter = {
          documentId: "converter",
          kind: "converter",
          schemaVersion: 1,
          payload: { workshopForm: formValue },
          inputRevisionIds: [],
          resourceRefs: [],
          requiredCapabilities: [],
        };
      }
      return next;
    };

    const liveConverter = useConverterStore.getState();
    const preservedConverterData: Record<string, unknown> = {};
    for (const [key, value] of Object.entries(liveConverter)) {
      if (typeof value !== "function") {
        preservedConverterData[key] = value;
      }
    }
    preservedConverterData.workshopForm = preservedForm;

    const liveProjectUi = useProjectUi.getState();
    const preservedUiBinding = {
      entry: liveProjectUi.entry,
      name: liveProjectUi.name,
      draftId: liveProjectUi.draftId,
      activeWorkId: liveProjectUi.activeWorkId,
      limited: [...liveProjectUi.limited],
    };

    const { originalProjectId, forkedSnapshot } = useProjectSessionStore
      .getState()
      .forkAsNewProject({
        copyId,
        copyNameSuffix: isZh ? "（基础平面副本）" : " (Flat Copy)",
        ensureOriginalDocuments: (docs) => patchConverterDocs(docs, serializedForm),
        transformForkDocuments: (docs) => patchConverterDocs(docs, null),
        preserveMeta: {
          restoreWorkflow: () => {
            useConverterStore.setState(preservedConverterData as Partial<typeof liveConverter>);
            useProjectUi.setState({
              entry: preservedUiBinding.entry,
              name: preservedUiBinding.name,
              draftId: preservedUiBinding.draftId,
              activeWorkId: preservedUiBinding.activeWorkId,
              limited: preservedUiBinding.limited,
            });
          },
        },
      });

    try {
      const state = useConverterStore.getState();
      const flatSnapshot = {
        copyId,
        sourceProjectId: originalProjectId,
        createdAt: new Date().toISOString(),
        sourceFormId: preservedForm.formId,
        workshopForm: null,
        target_width_mm: state.target_width_mm,
        aspectRatio: state.aspectRatio,
      };
      if (typeof window !== "undefined" && window.sessionStorage) {
        window.sessionStorage.setItem(
          `lumina.workshop.flatCopy.${copyId}`,
          JSON.stringify(flatSnapshot),
        );
      }
    } catch {
      // Best-effort snapshot persistence in environments without sessionStorage.
    }
    setFlatCopy(forkedSnapshot);
  };

  const openDuplicatedFlatCopy = () => {
    if (flatCopy && !projectOperationBusy && activateForkedProjectCopy(flatCopy)) {
      setFlatCopy(null);
    }
  };

  const handleReopenPreservedOriginal = () => {
    if (!preservedSourceProjectId || projectOperationBusy) return;
    const session = useProjectSessionStore.getState();
    reopenPreservedProject(preservedSourceProjectId, {
      confirmDiscard: () => {
        if (!session.dirty) return true;
        if (typeof window === "undefined" || typeof window.confirm !== "function") return true;
        return window.confirm(
          isZh
            ? "当前基础平面副本有未保存的修改。是否仍切换回原项目？（副本快照会保留在会话中）"
            : "The current flat copy has unsaved changes. Switch back to the original project anyway? (A snapshot of the flat copy will be preserved in this session.)",
        );
      },
    });
  };

  const selectForm = (formId: string) => {
    const provider = workshopV3Registry.getProviderByFormId(formId);
    if (!provider) return;
    setWorkshopForm({
      formId: provider.provider.formId,
      providerId: provider.qualifiedId,
      providerVersion: provider.provider.version,
      schemaVersion: provider.provider.schemaVersion,
      params: { ...provider.provider.defaultParams },
      managedAssetRefs: [],
    });
  };

  const originalNotice = preservedSourceProjectId ? (
    <div
      role="status"
      className="rounded-[8px] border border-[var(--surface-card-outline)] bg-[var(--surface-card)] p-2.5 text-xs flex flex-wrap items-center justify-between gap-2"
    >
      <span className="text-[var(--text-secondary)]">
        {isZh
          ? "当前为独立基础平面副本（已脱离原项目保存目标），原项目已完整保留。"
          : "Editing independent flat copy (detached from original save target); original project is preserved."}
      </span>
      <Button
        variant="secondary"
        size="sm"
        disabled={projectOperationBusy}
        onClick={handleReopenPreservedOriginal}
        label={isZh ? "重新打开保留的原项目" : "Reopen Preserved Original Project"}
      />
    </div>
  ) : null;
  if (!showSection) return originalNotice;

  const title = tRuntime("workshop.form.title");
  return (
    <section
      aria-label={title}
      className="mt-3 rounded-[10px] border border-[var(--surface-card-outline)] bg-[var(--surface-well)] p-3 space-y-2.5"
    >
      <div className="text-xs font-semibold text-[var(--text-primary)]">{title}</div>
      {originalNotice}
      {hasForms && exportGuard.allowed && (
        <div className="flex flex-wrap gap-1.5">
          <Button
            variant={!workshopForm ? "primary" : "secondary"}
            size="sm"
            onClick={selectFlat}
            label={isZh ? "基础平面" : "Flat Base"}
          />
          {formContributions.map((item) => {
            const active = workshopForm?.formId === item.qualifiedId;
            const handlePickForm = () => selectForm(item.qualifiedId);
            const localizedLabel = item.titleByLocale?.[isZh ? "zh" : "en"] ?? item.title;
            return (
              <Button
                key={item.qualifiedId}
                variant={active ? "primary" : "secondary"}
                size="sm"
                onClick={handlePickForm}
                label={localizedLabel}
              />
            );
          })}
        </div>
      )}

      {!exportGuard.allowed ? (
        <div
          role="alert"
          className="rounded-[8px] border border-[var(--status-warning)] bg-[var(--surface-card)] p-2.5 text-xs space-y-2"
        >
          <p className="text-[var(--text-primary)]">{exportGuard.message}</p>
          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant="secondary"
              size="sm"
              onClick={duplicateAsFlatProject}
              label={isZh ? "复制为基础平面项目" : "Duplicate as Flat Project"}
            />
            {flatCopy ? (
              <Button
                variant="primary"
                size="sm"
                disabled={projectOperationBusy}
                onClick={openDuplicatedFlatCopy}
                label={isZh ? "打开新建的基础平面副本" : "Open Flat Copy"}
              />
            ) : null}
          </div>
          {flatCopy ? (
            <p className="text-[11px] text-[var(--text-secondary)]" role="status">
              {isZh
                ? "已创建基础平面副本，原项目已保留。"
                : "Flat copy created. The original project is preserved."}
            </p>
          ) : null}
        </div>
      ) : null}

      {controlConflicts.length > 0 ? (
        <div role="alert" className="text-[11px] text-[var(--status-warning)]">
          {isZh
            ? `附加控件属性冲突：${controlConflicts.map((c) => c.property).join(", ")}`
            : `Control property conflicts: ${controlConflicts.map((c) => c.property).join(", ")}`}
        </div>
      ) : null}
    </section>
  );
};

export const ConverterWorkshopFormSection: React.FC = () => (
  <V3PluginErrorBoundary pluginId="workshop-v3-forms">
    <ConverterWorkshopFormInner />
  </V3PluginErrorBoundary>
);
