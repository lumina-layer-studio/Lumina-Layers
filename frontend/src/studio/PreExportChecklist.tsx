import { useEffect, useMemo } from "react";
import { useStore } from "zustand";
import { useI18n } from "../i18n/context";
import { fitsPlate } from "../plate/document";
import { getProjectWorkspace } from "../plate/workspace";
import {
  resolveConverterSourceSelection,
  useConverterStore,
} from "../stores/converter";
import { useSettingsStore } from "../stores/settingsStore";

interface ChecklistItem {
  id: string;
  label: string;
  detail: string;
  status: "pass" | "warning" | "error";
}

function ChecklistStatusIcon({ status }: { status: "pass" | "warning" | "error" }) {
  return (
    <svg
      className="h-3.5 w-3.5 shrink-0"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {status === "pass" ? (
        <>
          <circle cx="12" cy="12" r="10" />
          <polyline points="9 12 11.5 14.5 16 9.5" />
        </>
      ) : status === "warning" ? (
        <>
          <path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z" />
          <line x1="12" y1="9" x2="12" y2="13" />
          <line x1="12" y1="17" x2="12.01" y2="17" />
        </>
      ) : (
        <>
          <circle cx="12" cy="12" r="10" />
          <line x1="15" y1="9" x2="9" y2="15" />
          <line x1="9" y1="9" x2="15" y2="15" />
        </>
      )}
    </svg>
  );
}

export interface PreExportChecklistProps {
  onAlertStateChange?: (hasAlert: boolean) => void;
}

export default function PreExportChecklist({
  onAlertStateChange,
}: PreExportChecklistProps = {}) {
  const { t, lang } = useI18n();
  const isZh = lang === "zh";
  const workspace = getProjectWorkspace();

  const objects = useStore(workspace.project, (s) => s.document.objects);
  const plate = useStore(workspace.project, (s) => s.document.plate);
  const plateExportStale = useStore(workspace.ui, (s) => s.plateExportStale);

  const printerModel = useSettingsStore((s) => s.printerModel);
  const slicerSoftware = useSettingsStore((s) => s.slicerSoftware);
  const nozzleSize = useSettingsStore((s) => s.nozzleSize);

  const sourceVersion = useConverterStore((s) => s.source_version);
  const lutName = useConverterStore((s) => s.lut_name);
  const lutNames = useConverterStore((s) => s.lut_names);
  const nativeBrandGroups = useConverterStore((s) => s.nativeBrandGroups);
  const selectedNativeBrandKey = useConverterStore((s) => s.selectedNativeBrandKey);
  const selectedNativeDbNames = useConverterStore((s) => s.selectedNativeDbNames);
  const colorLayers = useConverterStore((s) => s.color_layers);
  const layerHeightMm = useConverterStore((s) => s.layer_height_mm);
  const selectedMaterialDirNames = useConverterStore((s) => s.selectedMaterialDirNames);
  const materialLayerCount = useConverterStore((s) => s.materialLayerCount);
  const materialLayerHeightMm = useConverterStore((s) => s.materialLayerHeightMm);
  const lutListFull = useConverterStore((s) => s.lutListFull);
  const legacyCatalogGroups = useConverterStore((s) => s.legacyCatalogGroups);
  const contentCommitStatus = useConverterStore((s) => s.contentCommitStatus);

  const items = useMemo<ChecklistItem[]>(() => {
    const placed = objects.filter((o) => o.placement === "plate");
    const outOfBounds = placed.filter((o) => !fitsPlate(o, plate));
    const sourceSelection = resolveConverterSourceSelection({
      source_version: sourceVersion,
      lut_name: lutName,
      lut_names: lutNames,
      lutListFull,
      legacyCatalogGroups,
      nativeBrandGroups,
      selectedNativeBrandKey,
      selectedNativeDbNames,
      color_layers: colorLayers,
      layer_height_mm: layerHeightMm,
      selectedMaterialDirNames,
      materialLayerCount,
      materialLayerHeightMm,
    });
    const list: ChecklistItem[] = [
      {
        id: "objects",
        label: isZh ? "在盘对象" : "Placed objects",
        detail:
          placed.length > 0
            ? isZh
              ? `${placed.length} 个对象已排布`
              : `${placed.length} object(s) on plate`
            : isZh
              ? "请至少导入并放置 1 个对象"
              : "Import and place at least 1 object",
        status: placed.length > 0 ? "pass" : "error",
      },
      {
        id: "bounds",
        label: isZh ? "盘面边界" : "Build plate bounds",
        detail:
          outOfBounds.length === 0
            ? `${plate.widthMm} × ${plate.heightMm} mm`
            : isZh
              ? `${outOfBounds.length} 个对象超出盘面边界`
              : `${outOfBounds.length} object(s) extend outside the plate`,
        status: outOfBounds.length === 0 ? "pass" : "error",
      },
      {
        id: "source",
        label: isZh ? "色彩来源" : "Color source",
        detail: sourceSelection
          ? isZh
            ? "已就绪"
            : "Configured"
          : isZh
            ? "尚未选择有效的 LUT 或耗材组合"
            : "No valid LUT or material palette selected",
        status: sourceSelection ? "pass" : "error",
      },
      {
        id: "device",
        label: isZh ? "目标设备" : "Target device",
        detail: `${printerModel} · ${slicerSoftware} · ${nozzleSize}mm`,
        status: printerModel && slicerSoftware ? "pass" : "warning",
      },
    ];
    if (contentCommitStatus === "pending" || contentCommitStatus === "unknown") {
      list.push({
        id: "commit",
        label: isZh ? "编辑同步" : "Editor sync",
        detail: isZh ? "正在等待编辑提交完成" : "Waiting for editor edits to commit",
        status: "warning",
      });
    }
    if (plateExportStale) {
      list.push({
        id: "stale",
        label: isZh ? "导出缓存" : "Export freshness",
        detail: isZh ? "参数已变更，请重新导出整盘 3MF" : "Parameters changed; re-export plate 3MF",
        status: "warning",
      });
    }
    return list;
  }, [
    objects,
    plate,
    plateExportStale,
    printerModel,
    slicerSoftware,
    nozzleSize,
    sourceVersion,
    lutName,
    lutNames,
    lutListFull,
    legacyCatalogGroups,
    nativeBrandGroups,
    selectedNativeBrandKey,
    selectedNativeDbNames,
    colorLayers,
    layerHeightMm,
    selectedMaterialDirNames,
    materialLayerCount,
    materialLayerHeightMm,
    contentCommitStatus,
    isZh,
  ]);

  const hasAlert = useMemo(
    () => items.some((item) => item.status === "error" || item.status === "warning"),
    [items],
  );

  useEffect(() => {
    onAlertStateChange?.(hasAlert);
  }, [hasAlert, onAlertStateChange]);

  return (
    <section
      className="rounded-lg border border-[var(--md-outline-variant)] bg-[var(--md-surface-container-low)] p-2.5"
      aria-label={t("studio_pre_export_checklist")}
    >
      <div className="mb-2 flex items-center justify-between">
        <span className="text-[11px] font-semibold uppercase tracking-wide text-[var(--md-on-surface-variant)]">
          {t("studio_pre_export_checklist")}
        </span>
      </div>
      <ul className="space-y-1.5">
        {items.map((item) => (
          <li
            key={item.id}
            className={`flex items-start gap-2 rounded-md px-2 py-1 text-[11px] ${
              item.status === "error"
                ? "bg-[var(--md-error-container)] text-[var(--md-on-error-container)]"
                : item.status === "warning"
                  ? "bg-amber-500/10 text-amber-700 dark:text-amber-300"
                  : "text-[var(--md-on-surface-variant)]"
            }`}
          >
            <span className="mt-0.5">
              <ChecklistStatusIcon status={item.status} />
            </span>
            <div className="min-w-0 flex-1">
              <div className="font-medium text-[var(--md-on-surface)]">{item.label}</div>
              <div className="truncate opacity-85">{item.detail}</div>
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}
