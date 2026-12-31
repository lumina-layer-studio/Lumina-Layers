import { useRef, useState } from "react";
import type { ReactNode } from "react";
import { motion } from "framer-motion";
import { useStore } from "zustand";
import BasicSettings from "../components/sections/BasicSettings";
import Button from "../components/ui/Button";
import { ConverterDropIntentBanner, useConverterDropRouting } from "../hooks/useConverterDropRouting";
import { useConverterDataInit } from "../hooks/useConverterDataInit";
import { useI18n } from "../i18n/context";
import { normalizePlateViewDisplay } from "../plate/effectiveObjectParams";
import { getProjectWorkspace, importProjectImages } from "../plate/workspace";
import { usePlatePreviewStore } from "../plate/platePreview";
import { resolveWorkbenchExportPlan } from "../plate/plateExport";
import { ACCEPT_IMAGE_FORMATS, useConverterStore } from "../stores/converter";
import ProjectToolbar from "./ProjectToolbar";
import ProjectObjectList from "./ProjectObjectList";
import ObjectInspector from "./ObjectInspector";
import ProjectLayoutCanvas from "./ProjectLayoutCanvas";
import "./studio.css";

/** Desktop presentation over the multi-object plate engine and converter contracts. */
export default function StudioWorkspacePage({
  children,
  hideToolbar = false,
}: {
  children: ReactNode;
  hideToolbar?: boolean;
}) {
  useConverterDataInit();
  const { dropImportIntent } = useConverterDropRouting(importProjectImages);
  const { t } = useI18n();
  const workspace = getProjectWorkspace();
  const busy = useStore(workspace.ui, (state) => state.busy);
  const error = useStore(workspace.ui, (state) => state.error);
  const document = useStore(workspace.project, (state) => state.document);
  const projectId = document.id;
  const objects = document.objects;
  const plate = document.plate;
  const selectedObjectId = useStore(workspace.project, (state) => state.selectedObjectId);
  const contentCommitStatus = useConverterStore((state) => state.contentCommitStatus);
  const replacePreviewLoading = useConverterStore((state) => state.replacePreviewLoading);
  const isGenerating = useConverterStore((state) => state.isGenerating);
  const reconcileUnknownContentCommit = useConverterStore(
    (state) => state.reconcileUnknownContentCommit,
  );
  const batchMode = useConverterStore((state) => state.batchMode);
  const puzzleEnabled = useConverterStore((state) => state.puzzleEnabled);
  const largeFormatEnabled = useConverterStore((state) => state.largeFormatEnabled);
  const modelSurfaceEnabled = useConverterStore((state) => state.modelSurfaceEnabled);
  const separateBacking = useConverterStore((state) => state.separate_backing);
  const backingOutput = useConverterStore((state) => state.backingOutput);
  const backingInfillDensityPercent = useConverterStore(
    (state) => state.backing_infill_density_percent,
  );
  const modelingMode = useConverterStore((state) => state.modeling_mode);
  const enableRelief = useConverterStore((state) => state.enable_relief);
  const enableCloisonne = useConverterStore((state) => state.enable_cloisonne);
  const enableFridgeMagnet = useConverterStore((state) => state.enable_fridge_magnet);
  const enableCoating = useConverterStore((state) => state.enable_coating);
  const enableOutline = useConverterStore((state) => state.enable_outline || state.enable_inner_outline);
  const addLoop = useConverterStore((state) => state.add_loop);
  const currentName = objects.find((object) => object.id === selectedObjectId)?.name;
  const bedLabel = useConverterStore((state) => state.bed_label);
  const imageFile = useConverterStore((state) => state.imageFile);
  const exportPlan = resolveWorkbenchExportPlan({
    inWorkbench: true,
    projectId,
    objects,
    plate,
    activeObjectId: workspace.bridge.activeObjectId ?? selectedObjectId,
    liveState: {
      batchMode,
      puzzleEnabled,
      largeFormatEnabled,
      modelSurfaceEnabled,
      separate_backing: separateBacking,
      backingOutput,
      backing_infill_density_percent: backingInfillDensityPercent,
      modeling_mode: modelingMode,
      enable_relief: enableRelief,
      enable_cloisonne: enableCloisonne,
      enable_fridge_magnet: enableFridgeMagnet,
      enable_coating: enableCoating,
      enable_outline: enableOutline,
      add_loop: addLoop,
    },
    hasActiveImage: Boolean(imageFile),
    sourceReady: true,
    batchReady: false,
    largeFormatModelSurfaceConflict: largeFormatEnabled && modelSurfaceEnabled,
  });
  const [sourceContainer, setSourceContainer] = useState<HTMLDivElement | null>(null);
  const [objectContainer, setObjectContainer] = useState<HTMLDivElement | null>(null);
  const importInputRef = useRef<HTMLInputElement>(null);
  const view = usePlatePreviewStore((state) => state.studioViewportView);
  const setView = usePlatePreviewStore((state) => state.setStudioViewportView);

  const viewDisplay = normalizePlateViewDisplay(plate.viewDisplay);

  return (
    <div className="studio-workspace" data-testid="studio-workspace">
      <input
        ref={importInputRef}
        type="file"
        multiple
        accept={ACCEPT_IMAGE_FORMATS}
        className="hidden"
        aria-label={t("project_import_object")}
        onChange={(event) => {
          const files = event.target.files ? Array.from(event.target.files) : [];
          event.target.value = "";
          if (files.length > 0) {
            void importProjectImages(files);
          }
        }}
      />
      {!hideToolbar && (
        <ProjectToolbar onImport={() => importInputRef.current?.click()} />
      )}
      {contentCommitStatus === "unknown" && (
        <div
          role="alert"
          data-testid="studio-commit-unknown-banner"
          className="flex flex-none flex-wrap items-center justify-between gap-2 border-b border-amber-500/40 bg-amber-500/10 px-4 py-2 text-xs text-amber-900 dark:text-amber-200"
        >
          <span>{t("action_sync_editor_commit_hint")}</span>
          <Button
            size="sm"
            variant="secondary"
            label={t("action_sync_editor_commit")}
            data-testid="studio-sync-editor-commit-btn"
            disabled={replacePreviewLoading || isGenerating}
            onClick={() => void reconcileUnknownContentCommit()}
          />
        </div>
      )}
      <div className="studio-workbench">
        <aside className="studio-sidebar" aria-label={t("project_objects")}>
          <div className="studio-sidebar-content">
            <ProjectObjectList />
            <div ref={setSourceContainer} className="studio-settings-slot studio-color-source" />
          </div>
        </aside>
        <section className="studio-viewport" aria-label={t("action_preview")}>
          <div className="studio-viewport-heading">
            <div className="studio-view-switch" role="group" aria-label={t("layout_view")}>
              {(["layout", "preview"] as const).map((mode) => (
                <button
                  key={mode}
                  type="button"
                  aria-pressed={view === mode}
                  onClick={() => setView(mode)}
                >
                  {view === mode && (
                    <motion.span
                      layoutId="studio-view-switch-pill"
                      className="studio-view-switch-pill"
                      transition={{ type: "spring", stiffness: 520, damping: 38, mass: 0.7 }}
                    />
                  )}
                  <span className="studio-view-switch-label">
                    {t(mode === "layout" ? "layout_view" : "action_preview")}
                  </span>
                </button>
              ))}
            </div>
            <span className="studio-muted">{currentName ?? t("project_no_selection")}</span>
          </div>
          <div className="studio-canvas-boundary">
            <div
              className="studio-view-panel"
              hidden={view !== "layout"}
              data-testid="studio-layout-stage"
            >
              <ProjectLayoutCanvas />
            </div>
            <div
              className="studio-view-panel"
              data-inactive={view !== "preview" ? "true" : undefined}
              aria-hidden={view !== "preview"}
              data-testid="studio-preview-stage"
              style={{
                ...(viewDisplay.backgroundColor
                  ? { backgroundColor: viewDisplay.backgroundColor }
                  : {}),
                opacity: viewDisplay.opacity,
              }}
            >
              {children}
            </div>
          </div>
        </section>
        <ObjectInspector onObjectContainer={setObjectContainer} />
      </div>
      <footer className="studio-statusbar">
        <span className="studio-device-label">{bedLabel}</span>
        <span>
          {t("project_objects")}: {objects.length}
        </span>
        <div className="studio-operation-status" aria-live="polite">
          {busy ? (
            <span>{t("project_working")}</span>
          ) : error ? (
            <span role="alert">
              {t("project_operation_failed")}: {error}
            </span>
          ) : null}
        </div>
        {exportPlan.kind === "blocked" && exportPlan.warningMessage && (
          <span
            role="status"
            data-testid={
              exportPlan.reasonCode === "puzzle"
                ? "plate-puzzle-warning"
                : "plate-export-warning"
            }
            className="studio-export-limitation"
          >
            {exportPlan.warningMessage}
          </span>
        )}
      </footer>
      <BasicSettings
        studioSlots={{ input: null, source: sourceContainer, object: objectContainer }}
      />
      <ConverterDropIntentBanner intent={dropImportIntent} />
    </div>
  );
}
