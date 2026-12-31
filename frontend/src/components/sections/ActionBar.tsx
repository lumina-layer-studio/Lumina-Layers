import { useMemo, useState, useRef, useEffect } from "react"
import { createPortal } from "react-dom"
import { useStore } from "zustand"
import { buildLayerImagesSourceKey, CONVERTER_ERROR_KEYS, resolveConverterSourceSelection, useConverterStore } from "../../stores/converter"
import Button from "../ui/Button"
import Checkbox from "../ui/Checkbox"
import CloseButton from "../ui/CloseButton"
import { useSettingsStore } from "../../stores/settingsStore"
import { supportsExternalSpool } from "../../stores/converter/nativeMaterialSelection"
import { exportsSeparateBackingProject } from "../../stores/converter/sources"
import { cardDividerClass } from "../ui/panelPrimitives"
import BatchResultSummary from "../ui/BatchResultSummary"
import LayerMaskViewerDialog from "../ui/LayerMaskViewerDialog"
import BedSizeSelector from "./BedSizeSelector"
import SlicerSelector from "./SlicerSelector"
import { StatusBanner } from "../ui/panelPrimitives"
import { useI18n } from "../../i18n/context"
import { useProjectExportStore } from "../../project/generationExport"
import { useWorkspaceMode } from "../../hooks/useWorkspaceMode"
import { getProjectWorkspace } from "../../plate/workspace"
import { usePlatePreviewStore } from "../../plate/platePreview"
import { formatCoatingAlignmentWarning } from "../../constants/coating"

const EMPTY_LAYER_IMAGES: { layer_index: number; name: string; url: string }[] = []

export interface ActionBarProps {
  studioMode?: boolean
  previewContainer?: HTMLElement | null
  outputContainer?: HTMLElement | null
}

export default function ActionBar({
  studioMode = false,
  previewContainer,
  outputContainer,
}: ActionBarProps = {}) {
  const { t } = useI18n()
  const workspace = useWorkspaceMode()
  const projectWorkspace = getProjectWorkspace()
  const placedObjectCount = useStore(
    projectWorkspace.project,
    (s) => s.document.objects.filter((o) => o.placement === "plate").length,
  )
  const projectBusy = useStore(projectWorkspace.ui, (s) => s.busy)
  const platePreviewRunning = usePlatePreviewStore((s) => s.isRunning)
  const embedProject = useProjectExportStore((state) => state.embed)
  const [zoomedLayerIdx, setZoomedLayerIdx] = useState<number | null>(null)
  const fetchedLayerSourceRef = useRef<string | null>(null)
  const recoveringLayers = useRef<{ source: string; urls: Set<string> } | null>(null)

  const imageFile = useConverterStore((s) => s.imageFile)
  const lut_name = useConverterStore((s) => s.lut_name)
  const lut_names = useConverterStore((s) => s.lut_names)
  const lutListFull = useConverterStore((s) => s.lutListFull)
  const legacyCatalogGroups = useConverterStore((s) => s.legacyCatalogGroups)
  const sourceVersion = useConverterStore((s) => s.source_version)
  const autoReplaceGradientBanding = useSettingsStore((s) => s.autoReplaceGradientBanding)
  const setAutoReplaceGradientBanding = useSettingsStore((s) => s.setAutoReplaceGradientBanding)
  const selectedNativeBrandKey = useConverterStore((s) => s.selectedNativeBrandKey)
  const selectedNativeDbNames = useConverterStore((s) => s.selectedNativeDbNames)
  const nativeBrandGroups = useConverterStore((s) => s.nativeBrandGroups)
  const nativeColorLayers = useConverterStore((s) => s.color_layers)
  const nativeLayerHeightMm = useConverterStore((s) => s.layer_height_mm)
  const selectedMaterialDirNames = useConverterStore((s) => s.selectedMaterialDirNames)
  const materialLayerCount = useConverterStore((s) => s.materialLayerCount)
  const materialLayerHeightMm = useConverterStore((s) => s.materialLayerHeightMm)
  const isLoading = useConverterStore((s) => s.isLoading)
  const isGenerating = useConverterStore((s) => s.isGenerating)
  const replacePreviewLoading = useConverterStore((s) => s.replacePreviewLoading)
  const contentCommitStatus = useConverterStore((s) => s.contentCommitStatus)
  const reconcileUnknownContentCommit = useConverterStore((s) => s.reconcileUnknownContentCommit)
  const error = useConverterStore((s) => s.error)
  const errorMeta = useConverterStore((s) => s.errorMeta)
  const setError = useConverterStore((s) => s.setError)
  const previewImageUrl = useConverterStore((s) => s.previewImageUrl)
  const previewBaseImageUrl = useConverterStore((s) => s.previewBaseImageUrl)
  const puzzleOverlayUrl = useConverterStore((s) => s.puzzleOverlayUrl)
  const submitPreview = useConverterStore((s) => s.submitPreview)
  const openNativeMaterialSelection = useConverterStore((s) => s.openNativeMaterialSelection)
  const projectSettings = useConverterStore((s) => s.projectSettings)
  const setProjectSettings = useConverterStore((s) => s.setProjectSettings)
  const hasCustomTemplate = useSettingsStore((defaults) => Boolean((projectSettings ?? defaults).custom3mfTemplateId))
  const hasExternalSpool = useSettingsStore((defaults) => supportsExternalSpool(projectSettings ?? defaults))
  const nativeMaterialSelectionLoading = useConverterStore((s) => s.nativeMaterialSelectionLoading)
  const submitFullPipeline = useConverterStore((s) => s.submitFullPipeline)
  const threemfDiskPath = useConverterStore((s) => s.threemfDiskPath)
  const downloadUrl = useConverterStore((s) => s.downloadUrl)
  const downloadFormat = useConverterStore((s) => s.downloadFormat)
  const separateBackingProject = useConverterStore(exportsSeparateBackingProject)
  const generateWarnings = useConverterStore((s) => s.generateWarnings)
  const sessionId = useConverterStore((s) => s.sessionId)
  const largeFormatEnabled = useConverterStore((s) => s.largeFormatEnabled)
  const modelSurfaceEnabled = useConverterStore((s) => s.modelSurfaceEnabled)

  const batchMode = useConverterStore((s) => s.batchMode)
  const batchFiles = useConverterStore((s) => s.batchFiles)
  const batchLoading = useConverterStore((s) => s.batchLoading)
  const batchResult = useConverterStore((s) => s.batchResult)
  const submitBatch = useConverterStore((s) => s.submitBatch)

  const fetchLayerImages = useConverterStore((s) => s.fetchLayerImages)
  const layerImagesLoading = useConverterStore((s) => s.layerImagesLoading)
  const layerImages = useConverterStore((s) => s.layerImages)
  const layerImagesSourceKey = useConverterStore((s) => s.layerImagesSourceKey)
  const layerImagesCurrentKey = useConverterStore(buildLayerImagesSourceKey)
  const expiredLayerSource = useConverterStore((s) => s.layerImagesExpiredSourceKey)
  const layerSessionExpired = !!layerImagesCurrentKey && expiredLayerSource === layerImagesCurrentKey
  const sourceSelection = useMemo(
    () =>
      resolveConverterSourceSelection({
        source_version: sourceVersion,
        lut_name,
        lut_names,
        nativeBrandGroups,
        selectedNativeBrandKey,
        selectedNativeDbNames,
        color_layers: nativeColorLayers,
        layer_height_mm: nativeLayerHeightMm,
        selectedMaterialDirNames,
        materialLayerCount,
        materialLayerHeightMm,
        lutListFull,
        legacyCatalogGroups,
      }),
    [
      sourceVersion,
      lut_name,
      lut_names,
      nativeBrandGroups,
      selectedNativeBrandKey,
      selectedNativeDbNames,
      nativeColorLayers,
      nativeLayerHeightMm,
      selectedMaterialDirNames,
      materialLayerCount,
      materialLayerHeightMm,
      lutListFull,
      legacyCatalogGroups,
    ],
  )

  const canSubmit = !!imageFile && sourceSelection.isReady
  const largeFormatModelSurfaceConflict = largeFormatEnabled && modelSurfaceEnabled
  // Retained downloads remain available when the current modes cannot generate.
  const canSubmitSlicerOutput = canSubmit && (!largeFormatModelSurfaceConflict || !!downloadUrl)
  const batchInputsReady = batchFiles.length > 0 && sourceSelection.isReady
  const canBatchSubmit = batchInputsReady && !hasCustomTemplate
  const singleSourceHintKey =
    sourceVersion === "material"
      ? "action_select_material_hint"
      : sourceVersion === "native"
        ? "action_select_native_hint"
        : "action_select_lut_hint"
  const singleCombinedHintKey =
    sourceVersion === "material"
      ? "action_upload_hint_material"
      : sourceVersion === "native"
        ? "action_upload_hint_native"
        : "action_upload_hint"
  const singleSubmitHintKey = canSubmit
    ? null
    : imageFile
      ? singleSourceHintKey
      : sourceSelection.isReady
        ? "action_upload_image_hint"
        : singleCombinedHintKey
  const batchUploadHintKey =
    sourceVersion === "material"
      ? "action_batch_upload_hint_material"
      : sourceVersion === "native"
        ? "action_batch_upload_hint_native"
        : "action_batch_upload_hint"
  const previewDisplayUrl = puzzleOverlayUrl
    ? (previewBaseImageUrl ?? previewImageUrl)
    : previewImageUrl
  const activeLayerImages =
    layerImagesSourceKey === layerImagesCurrentKey ? layerImages : EMPTY_LAYER_IMAGES
  const hasPreview = !!previewDisplayUrl && !!sessionId
  const recoverLayerImage = () => {
    if (!layerImagesCurrentKey || layerImagesLoading || recoveringLayers.current?.source === layerImagesCurrentKey) return
    recoveringLayers.current = { source: layerImagesCurrentKey, urls: new Set(activeLayerImages.map(layer => layer.url)) }
    void fetchLayerImages(layerImagesCurrentKey)
  }

  useEffect(() => {
    if (!sessionId) {
      fetchedLayerSourceRef.current = null
      return
    }

    if (
      !hasPreview ||
      isLoading ||
      !layerImagesCurrentKey ||
      layerSessionExpired ||
      layerImagesLoading ||
      activeLayerImages.length > 0
    ) {
      return
    }

    if (fetchedLayerSourceRef.current === layerImagesCurrentKey) {
      return
    }

    fetchedLayerSourceRef.current = layerImagesCurrentKey
    void fetchLayerImages(layerImagesCurrentKey)
  }, [
    activeLayerImages.length,
    fetchLayerImages,
    hasPreview,
    isLoading,
    layerImagesCurrentKey,
    layerSessionExpired,
    layerImagesLoading,
    sessionId,
  ])

  useEffect(() => {
    setZoomedLayerIdx(null)
  }, [sessionId])

  useEffect(() => {
    setZoomedLayerIdx((previous) => {
      if (previous === null) {
        return previous
      }
      return activeLayerImages[previous] ? previous : null
    })
  }, [activeLayerImages])

  return (
    <div className="flex flex-col gap-3">
      {batchMode ? (
        <>
          {hasCustomTemplate && (
            <StatusBanner tone="warning" title={t(CONVERTER_ERROR_KEYS.batchCustomTemplateUnsupported)}>
              <Button
                label={t("action_batch_use_builtin_configuration")}
                variant="secondary"
                onClick={() => setProjectSettings({ custom3mfTemplateId: null })}
                disabled={batchLoading || nativeMaterialSelectionLoading}
              />
            </StatusBanner>
          )}
          {!batchInputsReady && (
            <p className="text-xs text-slate-500 dark:text-slate-400">
              {t(batchUploadHintKey)}
            </p>
          )}

          <div className={`gap-2 ${workspace.isCompact ? "grid grid-cols-1" : "flex flex-wrap"}`}>
            <Button
              label={t("action_batch_generate")}
              variant="primary"
              onClick={() => void submitBatch()}
              disabled={!canBatchSubmit || batchLoading || nativeMaterialSelectionLoading}
              loading={batchLoading}
            />
            {hasExternalSpool && (
              <Button
                label={t("native_material_edit_button")}
                variant="secondary"
                onClick={() => void openNativeMaterialSelection()}
                disabled={hasCustomTemplate || !sourceSelection.isReady || isGenerating || batchLoading}
                loading={nativeMaterialSelectionLoading}
              />
            )}
          </div>

          {batchResult && <BatchResultSummary result={batchResult} />}
        </>
      ) : (
        <>
          {contentCommitStatus === "unknown" && (
            <StatusBanner tone="warning" title={t("action_sync_editor_commit") }>
              <div className="flex flex-col gap-2">
                <span>{t("action_sync_editor_commit_hint")}</span>
                <Button
                  label={t("action_sync_editor_commit")}
                  variant="secondary"
                  onClick={() => void reconcileUnknownContentCommit()}
                  disabled={replacePreviewLoading || isGenerating}
                  className="w-full"
                />
              </div>
            </StatusBanner>
          )}
          {!canSubmit && (
            <p className="text-xs text-slate-500 dark:text-slate-400">
              {singleSubmitHintKey ? t(singleSubmitHintKey) : null}
            </p>
          )}

          <div className="grid grid-cols-1 gap-2">
            {(() => {
              const previewButton = (
                <div data-tutorial="preview-button" className="grid">
                  <Button
                    label={t(isLoading && sourceSelection.isMaterial && autoReplaceGradientBanding ? "action_preview_with_gradient" : "action_preview")}
                    variant="primary"
                    onClick={() => {
                      if (studioMode && placedObjectCount > 0) {
                        void projectWorkspace.previewPlate({
                          forceActive: true,
                          forcePeers: false,
                          switchTo3D: true,
                        })
                        return
                      }
                      void submitPreview()
                    }}
                    disabled={
                      studioMode && placedObjectCount > 0
                        ? !sourceSelection.isReady || isLoading || platePreviewRunning || projectBusy
                        : !canSubmit || isLoading
                    }
                    loading={isLoading || (studioMode && platePreviewRunning)}
                    className="w-full"
                  />
                </div>
              )
              return previewContainer ? createPortal(previewButton, previewContainer) : previewButton
            })()}
            {sourceSelection.isMaterial && (
              <div>
                <Checkbox
                  label={t("settings.auto_replace_gradient_heading")}
                  checked={autoReplaceGradientBanding}
                  onChange={setAutoReplaceGradientBanding}
                  disabled={isLoading || isGenerating || replacePreviewLoading}
                  tooltip={t("settings.auto_replace_gradient_description")}
                />
                {autoReplaceGradientBanding && (
                  <p className="text-xs text-slate-500 dark:text-slate-400">
                    {t("action_auto_gradient_hint")}
                  </p>
                )}
              </div>
            )}
            {largeFormatModelSurfaceConflict && error !== CONVERTER_ERROR_KEYS.largeFormatModelSurfaceConflict && (
              <p role="status" className="text-xs text-amber-700 dark:text-amber-300">
                {t("large_format_model_surface_conflict")}
              </p>
            )}
            <Button
              label={t("native_material_edit_button")}
              variant="secondary"
              onClick={() => void openNativeMaterialSelection()}
              disabled={!hasPreview || !sourceSelection.isReady || isLoading || isGenerating || batchLoading || replacePreviewLoading || contentCommitStatus === "unknown"}
              loading={nativeMaterialSelectionLoading}
              className="w-full min-h-9 px-4 py-2"
            />
          </div>
        </>
      )}

      {error &&
        error !== CONVERTER_ERROR_KEYS.batchCustomTemplateUnsupported &&
        !(layerSessionExpired && errorMeta?.statusCode === 404 && !errorMeta?.code) && (
          <StatusBanner
            tone={errorMeta?.action === "rerun_preview" ? "warning" : "error"}
            role={errorMeta?.action === "rerun_preview" ? "status" : "alert"}
            data-testid="converter-diagnostic-banner"
            action={
              <CloseButton
                label={t("action_dismiss_diagnostic")}
                onClick={() => setError(null)}
                disabled={isLoading || isGenerating || batchLoading}
                data-testid="converter-diagnostic-dismiss"
              />
            }
          >
            <div className="flex min-w-0 w-full flex-col items-start gap-2">
              <p className="min-w-0 w-full break-words [overflow-wrap:anywhere] text-[13px] leading-5">
                {t(error)}
              </p>
              {!batchMode && errorMeta?.action === "rerun_preview" && (
                <Button
                  label={t("action_rerun_preview")}
                  variant="secondary"
                  size="sm"
                  onClick={submitPreview}
                  disabled={!canSubmit || isLoading || isGenerating || replacePreviewLoading}
                  loading={isLoading}
                  data-testid="converter-diagnostic-rerun"
                />
              )}
            </div>
          </StatusBanner>
        )}

      <BedSizeSelector />

      <LayerMaskViewerDialog
        open={zoomedLayerIdx !== null && !!activeLayerImages[zoomedLayerIdx]}
        layers={activeLayerImages}
        activeIndex={zoomedLayerIdx}
        onChangeIndex={setZoomedLayerIdx}
        opticalLayers
        onImageError={recoverLayerImage}
        onClose={() => setZoomedLayerIdx(null)}
        isCompact={workspace.isCompact}
      />

      {layerSessionExpired && !(error && errorMeta?.action === "rerun_preview") && (
        <div role="status" className="text-sm text-[var(--surface-text-muted)]">
          {t("action_layer_session_expired")}
        </div>
      )}
      {activeLayerImages.length > 0 && (
        <div className="flex flex-col gap-3">
          <div className={cardDividerClass} aria-hidden="true" />
          <h4 className="text-xs font-medium text-slate-600 dark:text-slate-400">
            {t("action_layers_title")}
          </h4>
          <div
            className={`grid gap-2 ${workspace.isCompact ? "grid-cols-2 sm:grid-cols-3" : "grid-cols-3 sm:grid-cols-4 md:grid-cols-5"}`}
          >
            {activeLayerImages.map((layer, idx) => (
              <div
                key={layer.layer_index}
                className="group flex cursor-pointer flex-col items-center gap-1"
                onClick={() => setZoomedLayerIdx(idx)}
              >
                <div className="relative w-full overflow-hidden rounded-lg border border-slate-200/70 dark:border-slate-700/70">
                  <img
                    src={layer.url}
                    onError={recoverLayerImage}
                    onLoad={() => {
                      const pending = recoveringLayers.current
                      if (pending?.source === layerImagesCurrentKey && !pending.urls.has(layer.url)) {
                        recoveringLayers.current = null
                      }
                    }}
                    alt={t("action_optical_layer_number").replace("{layer}", String(idx + 1))}
                    className="w-full transition-transform group-hover:scale-105"
                    draggable={false}
                  />
                  <div className="absolute inset-0 flex items-center justify-center bg-black/0 transition-colors group-hover:bg-black/20">
                    <span className="text-sm text-white opacity-0 transition-opacity group-hover:opacity-100">
                      {t("action_zoom_icon")}
                    </span>
                  </div>
                </div>
                <span className="text-[11px] text-slate-600 dark:text-slate-400">
                  {t("action_optical_layer_number").replace("{layer}", String(idx + 1))}
                </span>
              </div>
            ))}
          </div>
        </div>
      )}

      {!batchMode &&
        downloadUrl &&
        generateWarnings.includes("wipe_tower_manual_adjustment_required") && (
          <StatusBanner
            tone="warning"
            title={t("wipe_tower_manual_adjustment_title")}
          >
            {t("wipe_tower_manual_adjustment_warning")}
          </StatusBanner>
        )}

      {!batchMode &&
        downloadUrl &&
        generateWarnings.includes("anycubic_save_copy_fine_layer_notice") && (
          <StatusBanner tone="info">{t("anycubic_save_copy_fine_layer_notice")}</StatusBanner>
        )}

      {!batchMode &&
        downloadUrl &&
        generateWarnings
          .map((warning) => ({
            warning,
            message: formatCoatingAlignmentWarning(warning, t),
          }))
          .filter((item): item is { warning: string; message: string } => item.message !== null)
          .map(({ warning, message }) => (
            <StatusBanner
              key={warning}
              tone="warning"
              title={t("coating_stepped_roof_alignment_warning_title")}
            >
              {message}
            </StatusBanner>
          ))}

      <div data-tutorial="print-output">
        <Checkbox
          label={t("project_embed")}
          checked={embedProject}
          onChange={(embed) => useProjectExportStore.setState({ embed })}
          disabled={isGenerating || batchLoading}
          tooltip={t("project_embed_detail")}
        />
        {(() => {
          const exportWholePlate = !batchMode && studioMode && placedObjectCount > 0
          const slicerOutput = (
            <SlicerSelector
              threemfDiskPath={threemfDiskPath}
              downloadUrl={downloadUrl}
              generationPending={batchMode ? batchLoading : isGenerating || (studioMode && projectBusy)}
              canSubmit={
                !nativeMaterialSelectionLoading &&
                (batchMode
                  ? canBatchSubmit && !batchLoading
                  : (exportWholePlate ? sourceSelection.isReady && !projectBusy : canSubmitSlicerOutput) &&
                    !isLoading && !replacePreviewLoading && contentCommitStatus !== "unknown")
              }
              largeFormat={downloadUrl && downloadFormat
                ? downloadFormat === "zip"
                : !batchMode && !exportWholePlate && (largeFormatEnabled || separateBackingProject)}
              onAutoGenerate={async (onGenerated) => {
                if (batchMode) {
                  await submitBatch(onGenerated)
                } else if (exportWholePlate) {
                  const artifact = await projectWorkspace.exportPlate(onGenerated)
                  return artifact?.downloadUrl ?? artifact?.threemfDiskPath ?? null
                } else {
                  await submitFullPipeline(onGenerated)
                }
                const state = useConverterStore.getState()
                return state.downloadUrl ?? state.threemfDiskPath ?? null
              }}
            />
          )
          return outputContainer ? createPortal(slicerOutput, outputContainer) : slicerOutput
        })()}
      </div>
    </div>
  )
}
