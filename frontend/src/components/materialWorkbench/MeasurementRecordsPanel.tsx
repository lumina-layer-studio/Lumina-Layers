import { useEffect, useState, type ReactNode } from "react";
import { ArrowPathIcon } from "@heroicons/react/24/outline";
import { readMeasurementRecords } from "../../api/workshopMeasurements";
import { useI18n } from "../../i18n/context";
import { tRuntime } from "../../i18n/runtime";
import type { BackingRow, Measurement, MeasurementConflict, MeasurementRecord } from "../../workshop/v3/hostApi";
import Button from "../ui/Button";
import { settingsGroupHeadingClass, StatusBanner } from "../ui/panelPrimitives";
import BackingVersions from "./BackingVersions";
import MeasurementAction from "./MeasurementAction";

const secondary = "text-xs leading-5 text-[var(--surface-text-muted)]";
const row = "min-w-0 border-t panel-divider py-3 [overflow-wrap:anywhere]";

function Records<T>({ title, result, children, description, action }: {
  title: string;
  result?: PromiseSettledResult<T[]>;
  children: (item: T) => ReactNode;
  description?: string;
  action?: ReactNode;
}) {
  const { t } = useI18n();
  return (
    <section className="min-w-0">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <h2 className={settingsGroupHeadingClass}>{title}</h2>
        {action}
      </div>
      {description && <p className={`mb-3 ${secondary}`}>{description}</p>}
      {!result ? <p className={secondary}>{t("common_loading")}</p>
        : result.status === "rejected" ? <StatusBanner role="alert" tone="error">{t("measure_read_failed")}</StatusBanner>
        : result.value.length ? <ul>{result.value.map(children)}</ul>
        : <p className={`${row} ${secondary}`}>{t("measure_empty")}</p>}
    </section>
  );
}

function Backing({ item }: { item: BackingRow }) {
  const { t } = useI18n();
  const { side, optics, reflectance_ratio: values, backing_ref: pair } = item;
  let low = values[0];
  let high = values[0];
  for (let i = 1; i < values.length; i += 1) {
    const v = values[i];
    if (v < low) low = v;
    if (v > high) high = v;
  }
  return (
    <li className={`${row} flex flex-col gap-3 sm:flex-row sm:items-center`}>
      <div className="flex min-w-0 flex-1 items-start gap-3">
        <span aria-hidden className={`mt-1 size-8 shrink-0 rounded-lg border panel-divider ${side === "white" ? "bg-slate-50" : "bg-slate-950"}`} />
        <div className="grid min-w-0 gap-1 md:flex-1 md:grid-cols-2 md:items-center">
          <div>
            <p className="font-medium">
              {t(`measure_${side}`)} · {tRuntime("measure_anchor", { thickness: item.thickness_mm })}
            </p>
            <p className={secondary}>
              {optics.channel_kind} · {optics.geometry} · {tRuntime("measure_channels", { count: values.length })}
              {" · "}{t("measure_reflectance")} {low === high ? low : `${low}–${high}`}
            </p>
          </div>
          <div>
            <p className={secondary}>{t(item.draft ? "measure_draft" : "measure_pair")}</p>
            <BackingVersions pair={pair ?? { [side]: item }} />
          </div>
        </div>
      </div>
      {pair && <MeasurementAction label={t(`measure_again_${side}`)}
        job={{ kind: "backing_remeasure", side, backing_ref: pair }} />}
    </li>
  );
}

function Source({ payload }: { payload: Measurement }) {
  const first = payload.observations?.[0];
  const channels = first?.reflectance_ratio?.length ?? first?.transmittance_ratio?.length ?? payload.optics.centres_nm?.length;
  return (
    <div className="min-w-0">
      <p className="font-medium">{payload.source_scope} · {payload.op_id}</p>
      <p className={secondary}>
        <time>{payload.captured_at}</time> · {payload.optics.channel_kind}
        {channels && <> · {tRuntime("measure_channels", { count: channels })}</>}
        {" · "}{tRuntime("measure_observations", { count: payload.observations?.length ?? 0 })}
      </p>
    </div>
  );
}

function Conflict({ item }: { item: MeasurementConflict }) {
  const { t } = useI18n();
  return (
    <li className={row}>
      {"receipt" in item ? (
        <>
          <Source payload={item.payload} />
          {item.receipt.status === "conflict" && <p className={secondary}>{t("measure_conflict_id")} · {item.receipt.conflict_id}</p>}
        </>
      ) : (
        <>
          <p>{t("measure_import_conflict")} · {item.conflict_id}</p>
          <BackingVersions pair={item.backing_snapshot} />
        </>
      )}
    </li>
  );
}

function Validation({ payload }: { payload: Measurement }) {
  const { t } = useI18n();
  const { optics, prediction, substrate } = payload;
  return (
    <li className={`${row} grid gap-3 md:grid-cols-2`}>
      <div className="grid min-w-0 content-start gap-1">
        <Source payload={payload} />
        <p className={secondary}>{t("measure_layers")}</p>
        <ol className="list-inside list-decimal text-xs leading-5">
          {payload.layers?.map((layer, index) => (
            <li key={index}>
              {layer.material_id} @ {layer.revision_id} · {tRuntime("measure_thickness", { value: layer.thickness_mm })}
            </li>
          ))}
        </ol>
        {payload.backing_ref && <BackingVersions pair={payload.backing_ref} />}
        {substrate && <p className={secondary}>{t("measure_substrate")} · {typeof substrate === "string" ? substrate : JSON.stringify(substrate)}</p>}
      </div>
      <div className="grid content-start gap-1 tabular-nums">
        {payload.measured_lab && <>
          <p>{t("measure_lab")} · {payload.measured_lab.join(", ")}</p>
          <p className={secondary}>{optics.illuminant} / {optics.observer}</p>
        </>}
        {prediction?.predicted_lab ? (
          <>
            <p>{t("measure_prediction")} · {prediction.predicted_lab.join(", ")}</p>
            <p className={secondary}>{t("measure_model")} {prediction.model_version} · {t("measure_method")} {prediction.delta_e_method}</p>
            <p className="font-semibold">{t("measure_delta")} {prediction.delta_e}</p>
          </>
        ) : prediction ? (
          <>
            {prediction.predicted_native && <p>{t("measure_native_prediction")} · {prediction.predicted_native.join(", ")}</p>}
            {prediction.native_residuals && <p>{t("measure_native_residuals")} · {prediction.native_residuals.join(", ")}</p>}
            <p className={secondary}>{t("measure_model")} {prediction.model_version}</p>
          </>
        ) : <p>{t(payload.measured_lab ? "measure_prediction" : "measure_native_prediction")} · {t("measure_pending")}</p>}
      </div>
    </li>
  );
}

export default function MeasurementRecordsPanel() {
  const { t } = useI18n();
  const [records, setRecords] = useState<Awaited<ReturnType<typeof readMeasurementRecords>>>();
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    if (!loading) return;
    const controller = new AbortController();
    void readMeasurementRecords(controller.signal)
      .then(data => {
        if (controller.signal.aborted) return;
        setRecords(data);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [loading]);

  return (
    <div className="material-library-workspace h-full overflow-y-auto overscroll-y-contain text-sm text-slate-800 dark:text-slate-100">
      <div className="mx-auto grid max-w-6xl gap-6 px-4 py-5 sm:px-6">
        <Records title={t("measure_backings")} result={records?.backings} action={
          <div className="flex flex-wrap items-center gap-2">
            <Button label={t("measure_refresh")} variant="ghost" size="sm" loading={loading}
              leadingIcon={<ArrowPathIcon className="size-4" />} onClick={() => setLoading(true)} />
            <MeasurementAction label={t("measure_create")} job={{ kind: "backing_pair_create" }} />
          </div>
        }>
          {item => <Backing key={`${item.id}:${item.revision}`} item={item} />}
        </Records>
        <div className="grid gap-6 lg:grid-cols-2">
          <Records title={t("measure_inbox")} result={records?.inbox}>
            {({ receipt, payload }: MeasurementRecord) => (
              <li key={receipt.record_id} className={`${row} flex flex-wrap items-start justify-between gap-2`}>
                <Source payload={payload} />
                <span className={secondary}>{t("target" in receipt && receipt.target === "raw_archived" ? "measure_raw" : "measure_unassigned")}</span>
              </li>
            )}
          </Records>
          <Records title={t("measure_conflicts")} result={records?.conflicts}>
            {item => <Conflict key={"receipt" in item ? item.receipt.payload_hash : item.conflict_id} item={item} />}
          </Records>
        </div>
        <Records title={t("measure_validations")} description={t("measure_validation_hint")} result={records?.validations}>
          {item => <Validation key={item.receipt.record_id} payload={item.payload} />}
        </Records>
      </div>
    </div>
  );
}
