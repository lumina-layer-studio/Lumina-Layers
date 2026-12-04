import { useEffect, useMemo, useRef, useState } from "react";
import { useStore } from "zustand";
import Button from "../components/ui/Button";
import LayerMaskViewerDialog, {
  type LayerMaskViewerDialogLayer,
  type LayerMaskViewerMode,
  type LayerMaskViewerOverallStatus,
} from "../components/ui/LayerMaskViewerDialog";
import { useI18n } from "../i18n/context";
import {
  buildPlateLayerComposites,
  resolvePlacedPlatePreviewSources,
} from "../plate/plateLayerPreview";
import { usePlatePreviewStore } from "../plate/platePreview";
import { getProjectWorkspace } from "../plate/workspace";
import { useConverterStore } from "../stores/converter";
import { buildLayerImagesSourceKey } from "../stores/converter/previewArtifacts";

export interface PlateLayerPreviewExternalRequest {
  nonce: number;
  mode?: LayerMaskViewerMode;
}

interface PlateLayerPreviewSectionProps {
  externalViewerRequest?: PlateLayerPreviewExternalRequest | null;
  onExternalViewerRequestHandled?: () => void;
}

export default function PlateLayerPreviewSection({
  externalViewerRequest = null,
  onExternalViewerRequestHandled,
}: PlateLayerPreviewSectionProps) {
  const { t } = useI18n();
  const workspace = getProjectWorkspace();
  const projectId = useStore(workspace.project, (s) => s.document.id);
  const projectEpoch = useStore(workspace.project, (s) => s.projectEpoch);
  const plate = useStore(workspace.project, (s) => s.document.plate);
  const objects = useStore(workspace.project, (s) => s.document.objects);
  const selectedObjectId = useStore(workspace.project, (s) => s.selectedObjectId);
  const plateEntries = usePlatePreviewStore((s) => s.entries);
  const platePreviewRunning = usePlatePreviewStore((s) => s.isRunning);
  const platePreviewError = usePlatePreviewStore((s) => s.error);

  const sessionId = useConverterStore((s) => s.sessionId);
  const previewImageUrl = useConverterStore((s) => s.previewImageUrl);
  const previewBaseImageUrl = useConverterStore((s) => s.previewBaseImageUrl);
  const layerImages = useConverterStore((s) => s.layerImages);
  const layerImagesSourceKey = useConverterStore((s) => s.layerImagesSourceKey);
  const isLoading = useConverterStore((s) => s.isLoading);
  const sourceVersion = useConverterStore((s) => s.source_version);
  const colorMode = useConverterStore((s) => s.color_mode);
  const structureMode = useConverterStore((s) => s.structure_mode);
  const spacerThick = useConverterStore((s) => s.spacer_thick);
  const nativeLayerHeightMm = useConverterStore((s) => s.layer_height_mm);
  const materialLayerHeightMm = useConverterStore((s) => s.materialLayerHeightMm);
  const selectedLutInfo = useConverterStore((s) => s.selectedLutInfo);
  const enableRelief = useConverterStore((s) => s.enable_relief);
  const enableCloisonne = useConverterStore((s) => s.enable_cloisonne);

  const defaultLayerHeightMm =
    sourceVersion === "material"
      ? materialLayerHeightMm > 0
        ? materialLayerHeightMm
        : 0.08
      : nativeLayerHeightMm ?? selectedLutInfo?.layer_height_mm ?? 0.08;

  const expectedLiveLayerBaseKey = useMemo(
    () =>
      buildLayerImagesSourceKey({
        sessionId,
        previewGlbUrl: null,
        previewBaseImageUrl,
        previewImageUrl,
      }),
    [sessionId, previewBaseImageUrl, previewImageUrl],
  );
  const liveLayerImagesMatched = useMemo(() => {
    if (!expectedLiveLayerBaseKey || !layerImagesSourceKey || layerImages.length === 0) {
      return [];
    }
    const storedBaseKey = layerImagesSourceKey.split("::owner:")[0];
    return storedBaseKey === expectedLiveLayerBaseKey ? layerImages : [];
  }, [expectedLiveLayerBaseKey, layerImages, layerImagesSourceKey]);

  const { placedObjects, readySources } = useMemo(
    () =>
      resolvePlacedPlatePreviewSources({
        objects,
        entries: plateEntries,
        selectedObjectId,
        liveConverter: {
          sessionId,
          previewImageUrl,
          previewBaseImageUrl,
          layerImages: liveLayerImagesMatched,
          layerHeightMm: defaultLayerHeightMm,
          spacerThick,
          structureMode,
        },
      }),
    [
      defaultLayerHeightMm,
      liveLayerImagesMatched,
      objects,
      plateEntries,
      previewBaseImageUrl,
      previewImageUrl,
      selectedObjectId,
      sessionId,
      spacerThick,
      structureMode,
    ],
  );

  const compositeDependencyKey = useMemo(
    () =>
      JSON.stringify({
        projectId,
        projectEpoch,
        plateW: plate.widthMm,
        plateH: plate.heightMm,
        zBoundariesUm: plate.zBoundariesUm,
        sourceVersion,
        colorMode,
        structureMode,
        spacerThick,
        enableRelief,
        enableCloisonne,
        defaultLayerHeightMm,
        sources: readySources.map((s) => ({
          id: s.object.id,
          sessionId: s.sessionId,
          overallUrl: s.overallUrl,
          layerUrls: s.preloadedLayers?.map((l) => l.url) ?? [],
          xMm: Number(s.object.transform.xMm.toFixed(3)),
          yMm: Number(s.object.transform.yMm.toFixed(3)),
          wMm: Number(s.object.transform.widthMm.toFixed(3)),
          hMm: Number(s.object.transform.heightMm.toFixed(3)),
          rot: Number(s.object.transform.rotationDeg.toFixed(3)),
        })),
      }),
    [
      colorMode,
      defaultLayerHeightMm,
      enableCloisonne,
      enableRelief,
      plate.heightMm,
      plate.widthMm,
      plate.zBoundariesUm,
      projectEpoch,
      projectId,
      readySources,
      sourceVersion,
      spacerThick,
      structureMode,
    ],
  );

  const [overallUrl, setOverallUrl] = useState<string | null>(null);
  const [plateLayers, setPlateLayers] = useState<LayerMaskViewerDialogLayer[]>([]);
  const [compositing, setCompositing] = useState(false);
  const [viewerOpen, setViewerOpen] = useState(false);
  const [viewerMode, setViewerMode] = useState<LayerMaskViewerMode>("layers");
  const [activeLayerIdx, setActiveLayerIdx] = useState<number | null>(null);

  const runSeqRef = useRef(0);
  const ownedObjectUrlsRef = useRef<string[]>([]);
  const lastExternalNonceRef = useRef<number | null>(null);

  const revokeOwnedObjectUrls = (urls: string[]) => {
    if (typeof URL.revokeObjectURL !== "function") return;
    for (const url of urls) {
      URL.revokeObjectURL(url);
    }
  };

  useEffect(() => {
    return () => {
      revokeOwnedObjectUrls(ownedObjectUrlsRef.current);
      ownedObjectUrlsRef.current = [];
    };
  }, []);

  useEffect(() => {
    const seq = ++runSeqRef.current;
    if (readySources.length === 0) {
      revokeOwnedObjectUrls(ownedObjectUrlsRef.current);
      ownedObjectUrlsRef.current = [];
      setOverallUrl(null);
      setPlateLayers([]);
      setCompositing(false);
      return;
    }

    let cancelled = false;
    setCompositing(true);

    void buildPlateLayerComposites({
      plate,
      totalPlacedObjects: placedObjects.length,
      readySources,
      sourceVersion,
      colorMode,
      structureMode,
      spacerThick,
      enableRelief,
      enableCloisonne,
      defaultLayerHeightMm,
    })
      .then((result) => {
        if (cancelled || runSeqRef.current !== seq) {
          revokeOwnedObjectUrls(result.createdObjectUrls);
          return;
        }
        const previous = ownedObjectUrlsRef.current;
        ownedObjectUrlsRef.current = result.createdObjectUrls;
        setOverallUrl(result.overallUrl);
        setPlateLayers(result.layers);
        setCompositing(false);
        revokeOwnedObjectUrls(previous);
      })
      .catch(() => {
        if (cancelled || runSeqRef.current !== seq) {
          return;
        }
        setCompositing(false);
      });

    return () => {
      cancelled = true;
    };
    // compositeDependencyKey captures all structural inputs cleanly.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [compositeDependencyKey]);

  useEffect(() => {
    setActiveLayerIdx((prev) => {
      if (prev === null) return prev;
      return plateLayers[prev] ? prev : plateLayers.length > 0 ? 0 : null;
    });
  }, [plateLayers]);

  useEffect(() => {
    if (
      !externalViewerRequest ||
      externalViewerRequest.nonce === lastExternalNonceRef.current
    ) {
      return;
    }
    lastExternalNonceRef.current = externalViewerRequest.nonce;
    const nextMode = externalViewerRequest.mode ?? "overall";
    setViewerMode(nextMode);
    if (nextMode === "layers") {
      setActiveLayerIdx((prev) =>
        prev !== null && plateLayers[prev]
          ? prev
          : plateLayers.length > 0
            ? 0
            : null,
      );
    }
    setViewerOpen(true);
    onExternalViewerRequestHandled?.();
  }, [externalViewerRequest, onExternalViewerRequestHandled, plateLayers]);

  const zPlanSummary = useMemo(() => {
    if (plateLayers.length === 0) return null;
    const first = plateLayers[0]?.zRangeLabel;
    const last = plateLayers[plateLayers.length - 1]?.zRangeLabel;
    if (first && last && first !== last) {
      return `${first} … ${last}`;
    }
    return first ?? last ?? null;
  }, [plateLayers]);

  const busy = platePreviewRunning || isLoading || compositing;
  const totalPlaced = placedObjects.length;
  const readyCount = readySources.length;
  const hasPartialReady = totalPlaced > 0 && readyCount > 0 && readyCount < totalPlaced;

  const overallStatus: LayerMaskViewerOverallStatus = busy
    ? "loading"
    : platePreviewError && !overallUrl
      ? "failed"
      : !overallUrl
        ? "unmatched"
        : hasPartialReady
          ? "stale"
          : "ready";

  const statusText =
    totalPlaced === 0
      ? t("plate_layer_preview_empty")
      : busy
        ? t("plate_layer_preview_loading")
        : overallStatus === "failed" && platePreviewError
          ? platePreviewError
          : readyCount === 0
            ? t("plate_layer_preview_unmatched")
            : hasPartialReady
              ? t("plate_layer_preview_partial")
                  .replace("{ready}", String(readyCount))
                  .replace("{total}", String(totalPlaced))
              : t("plate_layer_preview_ready")
                  .replace("{ready}", String(readyCount))
                  .replace("{total}", String(totalPlaced));

  const plateSummaryTitle = `${t("plate_layer_preview_title")} (${Math.round(plate.widthMm)}×${Math.round(plate.heightMm)} mm)`;

  return (
    <div
      data-testid="plate-layer-preview-section"
      className="flex flex-col gap-3"
    >
      <div
        data-testid="plate-preview-status-banner"
        data-status={overallStatus}
        role="status"
        className={`flex items-center justify-between gap-2 rounded-xl border px-2.5 py-1.5 text-xs ${
          overallStatus === "failed"
            ? "border-[var(--error-border)] bg-[var(--error-soft)] text-[var(--error-text)]"
            : overallStatus === "stale"
              ? "border-amber-500/40 bg-amber-500/10 text-amber-800 dark:text-amber-200"
              : overallStatus === "loading"
                ? "border-[var(--md-pink-accent)]/50 bg-[var(--md-primary-container)] text-[var(--md-on-primary-container)]"
                : "border-[var(--studio-line)] bg-[var(--md-surface-container)] text-[var(--studio-text)]"
        }`}
      >
        <span className="min-w-0 truncate">{statusText}</span>
        {totalPlaced > 0 && (
          <span className="shrink-0 font-mono text-[11px] tabular-nums opacity-75">
            {Math.round(plate.widthMm)}×{Math.round(plate.heightMm)}
          </span>
        )}
      </div>

      {totalPlaced > 0 && (readyCount < totalPlaced || !overallUrl) && (
        <Button
          size="sm"
          variant="secondary"
          data-testid="plate-preview-generate-all-btn"
          label={t("plate_layer_preview_generate_btn")}
          disabled={platePreviewRunning || isLoading}
          loading={platePreviewRunning}
          onClick={() => {
            void workspace.previewPlate({
              forceActive: true,
              forcePeers: true,
              switchTo3D: false,
            });
          }}
          className="w-full"
        />
      )}

      {overallUrl && (
        <button
          type="button"
          data-testid="plate-overall-preview-thumb"
          className="studio-preview-image block w-full cursor-pointer border-0 text-left"
          title={t("plate_layer_preview_open_btn")}
          onClick={() => {
            setViewerMode("overall");
            setViewerOpen(true);
          }}
        >
          <img
            src={overallUrl}
            alt={plateSummaryTitle}
            className="checkerboard-bg"
          />
        </button>
      )}

      <Button
        label={t("plate_layer_preview_open_btn")}
        variant="secondary"
        data-testid="open-plate-overall-preview-btn"
        disabled={!overallUrl && plateLayers.length === 0}
        onClick={() => {
          setViewerMode("overall");
          setViewerOpen(true);
        }}
        className="w-full"
      />

      {plateLayers.length > 0 && (
        <div className="flex flex-col gap-2" data-testid="plate-layer-preview-grid-section">
          <div className="flex items-center justify-between gap-2">
            <h4 className="text-xs font-medium text-slate-600 dark:text-slate-400">
              {t("plate_layer_preview_layers_title")} ({plateLayers.length})
            </h4>
            {zPlanSummary && (
              <span className="font-mono text-[10px] tabular-nums text-slate-500 dark:text-slate-400">
                {zPlanSummary}
              </span>
            )}
          </div>
          <div
            data-testid="plate-layer-preview-grid"
            className="grid grid-cols-2 gap-2 sm:grid-cols-3"
          >
            {plateLayers.map((layer, idx) => (
              <button
                key={layer.layer_index}
                type="button"
                data-testid={`plate-layer-thumb-${idx}`}
                className="group flex cursor-pointer flex-col items-center gap-1 rounded-lg border-0 bg-transparent p-0 text-left"
                onClick={() => {
                  setActiveLayerIdx(idx);
                  setViewerMode("layers");
                  setViewerOpen(true);
                }}
              >
                <div className="relative w-full overflow-hidden rounded-lg border border-slate-200/70 checkerboard-bg dark:border-slate-700/70">
                  <img
                    src={layer.url}
                    alt={`${t("action_layer_nth")}${idx + 1}${t("action_layer_unit")}`}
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
                  {t("action_layer_nth")}
                  {idx + 1}
                  {t("action_layer_unit")}
                </span>
                {layer.zRangeLabel && (
                  <span className="font-mono text-[10px] tabular-nums text-slate-500 dark:text-slate-400">
                    {layer.zRangeLabel}
                  </span>
                )}
              </button>
            ))}
          </div>
        </div>
      )}

      <LayerMaskViewerDialog
        open={viewerOpen}
        mode={viewerMode}
        onChangeMode={setViewerMode}
        overallPreviewUrl={overallUrl}
        overallStatus={overallStatus}
        overallStatusMessage={statusText}
        snapshotMeta={{
          objectName: plateSummaryTitle,
          zPlanSummary,
        }}
        layers={plateLayers}
        activeIndex={activeLayerIdx}
        onChangeIndex={setActiveLayerIdx}
        onClose={() => setViewerOpen(false)}
      />
    </div>
  );
}
