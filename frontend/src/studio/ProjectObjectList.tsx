import { useEffect, useMemo, useRef, useState } from "react";
import { useStore } from "zustand";
import {
  ArrowPathIcon,
  DocumentDuplicateIcon,
  MinusIcon,
  ScissorsIcon,
  TrashIcon,
} from "@heroicons/react/24/outline";
import Button from "../components/ui/Button";
import { CropModal, type CropData } from "../components/ui/CropModal";
import { useI18n } from "../i18n/context";
import { getProjectWorkspace } from "../plate/workspace";
import type { ObjectDocument } from "../plate/types";
import { ACCEPT_IMAGE_FORMATS, isValidImageType } from "../stores/converter";
import { cropImage } from "../api/converter";
import apiClient from "../api/client";
import { isSvgImageFile, rotateImageFile } from "../utils/imageRotation";

export default function ProjectObjectList() {
  const workspace = getProjectWorkspace();
  const { t } = useI18n();
  const document = useStore(workspace.project, (state) => state.document);
  const selected = useStore(workspace.project, (state) => state.selectedObjectId);
  const busy = useStore(workspace.ui, (state) => state.busy);
  const replaceInputRef = useRef<HTMLInputElement>(null);
  const current = document.objects.find((object) => object.id === selected);
  const onPlate = document.objects.filter((object) => object.placement === "plate");
  const pending = document.objects.filter((object) => object.placement === "pending");

  const currentAssetId = current?.workingImage.assetId ?? null;
  const currentFile = useMemo(() => {
    if (!currentAssetId) return null;
    try {
      return workspace.assets.get(currentAssetId);
    } catch {
      return null;
    }
  }, [workspace, currentAssetId]);

  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [cropOpen, setCropOpen] = useState(false);
  const [cropLoading, setCropLoading] = useState(false);

  useEffect(() => {
    if (!currentFile) {
      setPreviewUrl(null);
      return;
    }
    const url = URL.createObjectURL(currentFile);
    setPreviewUrl(url);
    return () => {
      URL.revokeObjectURL(url);
    };
  }, [currentFile]);

  const handleCropConfirm = async (cropData: CropData) => {
    if (!current || !currentFile || !previewUrl) return;
    setCropLoading(true);
    try {
      let nextFile: File;
      if (isSvgImageFile(currentFile)) {
        if (cropData.rotation === 0) {
          setCropOpen(false);
          return;
        }
        nextFile = await rotateImageFile(currentFile, previewUrl, cropData.rotation);
      } else {
        const sourceForCrop =
          cropData.rotation !== 0
            ? await rotateImageFile(currentFile, previewUrl, cropData.rotation)
            : currentFile;
        const res = await cropImage(
          sourceForCrop,
          cropData.x,
          cropData.y,
          cropData.width,
          cropData.height,
        );
        const blobResp = await apiClient.get<Blob>(res.cropped_url, {
          responseType: "blob",
        });
        const baseName = currentFile.name.replace(/\.[^.]+$/, "");
        nextFile = new File([blobResp.data], `${baseName}_cropped.png`, {
          type: blobResp.data.type || "image/png",
        });
      }
      setCropOpen(false);
      await workspace.replaceObjectFile(current.id, nextFile);
    } finally {
      setCropLoading(false);
    }
  };

  const renderObject = (object: ObjectDocument) => {
    const source = document.sources.find((item) => item.id === object.sourceId);
    return (
      <button
        key={object.id}
        type="button"
        className="studio-object-row"
        disabled={busy}
        aria-pressed={selected === object.id}
        onClick={() => void workspace.activate(object.id)}
      >
        <span className="studio-object-kind" aria-hidden="true">
          {source?.kind === "svg"
            ? "SVG"
            : (source?.mimeType.split("/").at(-1)?.toUpperCase() ?? "—")}
        </span>
        <span className="studio-object-copy">
          <span className="studio-object-name" title={object.name}>
            {object.name}
          </span>
          <span className="studio-muted">
            {t(object.placement === "plate" ? "project_on_plate" : "project_pending")}
          </span>
        </span>
        <span className="studio-object-check" aria-hidden="true">
          {selected === object.id ? "●" : "○"}
        </span>
      </button>
    );
  };

  return (
    <section className="studio-object-section" aria-label={t("project_objects")}>
      <h2 className="studio-group-heading">
        {t("project_objects")} <span className="studio-muted">{onPlate.length}</span>
      </h2>
      <div className="studio-object-list" aria-busy={busy}>
        {onPlate.map(renderObject)}
      </div>
      <div className="studio-object-actions">
        <Button
          size="sm"
          label={t("project_duplicate")}
          leadingIcon={<DocumentDuplicateIcon className="size-4" />}
          disabled={busy || !current}
          onClick={() => current && void workspace.duplicate(current.id)}
        />
        <Button
          size="sm"
          label={t(current?.placement === "pending" ? "project_to_plate" : "project_to_pending")}
          leadingIcon={<MinusIcon className="size-4" />}
          disabled={busy || !current}
          onClick={() => current && void workspace.togglePlacement(current.id)}
        />
        <Button
          size="icon"
          label={t("project_delete")}
          icon={<TrashIcon className="size-4" />}
          tone="danger"
          disabled={busy || !current}
          onClick={() => current && void workspace.remove(current.id)}
        />
      </div>
      {current && (
        <div className="studio-object-preview-card" data-testid="project-object-preview-card">
          <input
            ref={replaceInputRef}
            type="file"
            accept={ACCEPT_IMAGE_FORMATS}
            className="hidden"
            aria-label={t("project_replace_object")}
            onChange={(event) => {
              const file = event.target.files?.[0];
              event.target.value = "";
              if (!file || !current) return;
              if (!isValidImageType(file.type, file.name)) return;
              void workspace.replaceObjectFile(current.id, file);
            }}
          />
          {previewUrl && (
            <div className="studio-object-preview-stage">
              <img
                src={previewUrl}
                alt={current.name}
                className="studio-object-preview-img"
                draggable={false}
              />
            </div>
          )}
          <div className="studio-object-preview-actions">
            <Button
              size="sm"
              variant="secondary"
              data-testid="project-object-replace-btn"
              label={t("project_replace_object")}
              leadingIcon={<ArrowPathIcon className="size-4" />}
              disabled={busy}
              onClick={() => replaceInputRef.current?.click()}
            />
            <Button
              size="sm"
              variant="secondary"
              data-testid="project-object-crop-edit-btn"
              label={t("basic_crop_image")}
              leadingIcon={<ScissorsIcon className="size-4" />}
              disabled={busy || !previewUrl}
              onClick={() => setCropOpen(true)}
            />
          </div>
          {previewUrl && currentFile && (
            <CropModal
              open={cropOpen}
              imageSrc={previewUrl}
              allowCrop={!isSvgImageFile(currentFile)}
              isLoading={cropLoading}
              onConfirm={(cropData) => void handleCropConfirm(cropData)}
              onUseOriginal={() => setCropOpen(false)}
              onClose={() => setCropOpen(false)}
            />
          )}
        </div>
      )}
      <details className="studio-pending-section">
        <summary>
          {t("project_pending")} <span className="studio-muted">{pending.length}</span>
        </summary>
        <div className="studio-object-list">{pending.map(renderObject)}</div>
      </details>
    </section>
  );
}
