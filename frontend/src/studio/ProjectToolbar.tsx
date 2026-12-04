import { useRef } from "react";
import { useStore } from "zustand";
import {
  ArrowUturnLeftIcon,
  ArrowUturnRightIcon,
  PlusIcon,
} from "@heroicons/react/24/outline";
import Button from "../components/ui/Button";
import { useI18n } from "../i18n/context";
import { hasUnsavedChanges } from "../plate/store";
import { getProjectWorkspace, importProjectImages } from "../plate/workspace";
import { ACCEPT_IMAGE_FORMATS } from "../stores/converter";

export default function ProjectToolbar({
  onImport,
  importLabel,
  disabled = false,
  inline = false,
}: {
  onImport?: () => void;
  importLabel?: string;
  disabled?: boolean;
  inline?: boolean;
}) {
  const workspace = getProjectWorkspace();
  const { t } = useI18n();
  const fileInputRef = useRef<HTMLInputElement>(null);
  const name = useStore(workspace.project, (state) => state.document.name);
  const dirty = useStore(
    workspace.project,
    (state) =>
      hasUnsavedChanges(state) &&
      (state.document.objects.length > 0 ||
        state.past.length > 0 ||
        state.savedDocument !== null),
  );
  const canUndo = useStore(workspace.project, (state) => state.past.length > 0);
  const canRedo = useStore(workspace.project, (state) => state.future.length > 0);
  const projectBusy = useStore(workspace.ui, (state) => state.busy);
  const busy = disabled || projectBusy;

  const triggerImport = () => {
    if (onImport) {
      onImport();
      return;
    }
    fileInputRef.current?.click();
  };

  const hiddenInput = !onImport ? (
    <input
      ref={fileInputRef}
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
  ) : null;

  const actions = (
    <div className="studio-toolbar-actions shrink-0 flex-nowrap">
      <Button
        size="sm"
        variant="secondary"
        data-testid="project-toolbar-import-btn"
        label={importLabel ?? t("project_import_objects")}
        leadingIcon={<PlusIcon className="size-4" />}
        disabled={busy}
        onClick={triggerImport}
      />
      <Button
        size="icon"
        label={t("btn_undo")}
        icon={<ArrowUturnLeftIcon className="size-4" />}
        disabled={busy || !canUndo}
        onClick={() => void workspace.undo()}
      />
      <Button
        size="icon"
        label={t("btn_redo")}
        icon={<ArrowUturnRightIcon className="size-4" />}
        disabled={busy || !canRedo}
        onClick={() => void workspace.redo()}
      />
    </div>
  );

  if (inline) {
    return (
      <div
        className="flex min-w-0 items-center gap-2"
        role="toolbar"
        aria-label={t("project_objects")}
      >
        {hiddenInput}
        {actions}
      </div>
    );
  }

  return (
    <div
      className="studio-project-toolbar flex-nowrap overflow-x-auto"
      role="toolbar"
      aria-label={t("project_objects")}
    >
      {hiddenInput}
      <div className="flex min-w-0 shrink-0 items-center gap-2">
        <strong className="studio-project-name" title={name}>
          {name}
        </strong>
        {dirty && (
          <span
            role="status"
            data-testid="project-unsaved-badge"
            className="md3-badge-in inline-flex shrink-0 items-center gap-1 rounded-full bg-[var(--md-primary-container)] px-2 py-0.5 text-[11px] font-medium text-[var(--md-on-primary-container)]"
          >
            <span className="h-1.5 w-1.5 rounded-full bg-[var(--md-primary)]" aria-hidden="true" />
            {t("project_unsaved")}
          </span>
        )}
      </div>
      {actions}
    </div>
  );
}
