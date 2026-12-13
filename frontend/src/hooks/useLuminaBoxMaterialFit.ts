import { useEffect, useRef, useState } from "react";
import {
  listLuminaBoxMaterialFits, loadLuminaBoxMaterialFit, loadLuminaBoxMaterialFitResult,
  startLuminaBoxMaterialFit,
  type BoxArchiveMetadata, type LuminaBoxMaterialFitResult, type LuminaBoxMaterialFitRun, type LuminaBoxSavedMaterial,
} from "../api/luminaBoxMaterials";
import { BoxProfileWarning, boxRunWarning, saveBoxProfile } from "../api/luminaBoxProfile";
import { getBoxReflectanceWarning, type BackedGradientSymbol } from "../api/luminaBoxBackedGradient";
import { useI18n } from "../i18n/context";
import { backedGradientErrorKey } from "../utils/luminaBoxBackedGradientCapture";

/** Own one material's asynchronous fit and archive save.
 * 管理单种耗材的异步拟合和档案保存。 */
export function useLuminaBoxMaterialFit(
  datasetId: string, materialSymbol: BackedGradientSymbol, referenceId: string, backing: boolean | "backing_material", backingId?: string,
  datasetRevision?: number,
) {
  const { t } = useI18n();
  const [run, setRun] = useState<LuminaBoxMaterialFitRun | null>(null);
  const [result, setResult] = useState<LuminaBoxMaterialFitResult | null>(null);
  const [saved, setSaved] = useState<LuminaBoxSavedMaterial | null>(null);
  const [busy, setBusy] = useState<"start" | "save" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pendingIssue, setIssue] = useState<BoxProfileWarning | null>(null);
  const inFlight = useRef(false);
  const context = JSON.stringify([datasetId, materialSymbol, referenceId, backing, backingId, datasetRevision]);
  const contextRef = useRef(context);
  contextRef.current = context;
  const mountedRef = useRef(true);
  const operationRevision = useRef(0);
  const tRef = useRef(t);
  tRef.current = t;
  const isCurrentOperation = (owner: string, revision: number) => mountedRef.current
    && contextRef.current === owner && operationRevision.current === revision;
  useEffect(() => { mountedRef.current = true; return () => { mountedRef.current = false; }; }, []);

  useEffect(() => {
    inFlight.current = false;
    setBusy(null); setIssue(null); setError(null);
  }, [context]);

  useEffect(() => {
    let active = true;
    const revision = ++operationRevision.current;
    setRun(null); setResult(null); setSaved(null); setError(null); setBusy(null);
    if (datasetId) void listLuminaBoxMaterialFits(datasetId).then((runs) => {
      if (!active || operationRevision.current !== revision) return;
      const historicalRun = runs.find((item) => backing ? item.fit_mode === (backing === "backing_material" ? "backing_material" : "backing_reference")
        : item.fit_mode === "material" && (!item.material_symbol || item.material_symbol === materialSymbol)
          && ((!item.reference_id && !item.capture_reference_id) || item.reference_id === referenceId
            || item.capture_reference_id === referenceId || (!!backingId && item.backing_id === backingId))) ?? null;
      // History initializes an empty context; an explicitly started run takes precedence.
      setRun((currentRun) => currentRun ?? historicalRun);
    }).catch((cause: unknown) => {
      if (active && operationRevision.current === revision) setError(tRef.current(backedGradientErrorKey(cause, "lumina_box_material_load_failed")));
    });
    return () => { active = false; };
  }, [datasetId, materialSymbol, referenceId, backing, backingId]);

  const fitId = run?.fit_id;
  const running = run?.status === "queued" || run?.status === "running";
  useEffect(() => {
    if (!fitId || !running) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      try {
        const next = await loadLuminaBoxMaterialFit(fitId);
        if (!active) return;
        setRun(next); setError(null);
        if (next.status === "queued" || next.status === "running") timer = setTimeout(() => void poll(), 1500);
      } catch (cause: unknown) {
        if (!active) return;
        setError(tRef.current(backedGradientErrorKey(cause, "lumina_box_material_load_failed")));
        timer = setTimeout(() => void poll(), 4000);
      }
    };
    void poll();
    return () => { active = false; if (timer) clearTimeout(timer); };
  }, [fitId, running]);

  const complete = run?.status === "complete";
  useEffect(() => {
    if (!fitId || !complete) return;
    let active = true;
    const revision = operationRevision.current;
    void loadLuminaBoxMaterialFitResult(fitId).then((loaded) => {
      if (active && operationRevision.current === revision) setResult(loaded);
    }).catch((cause: unknown) => {
      if (active && operationRevision.current === revision) setError(tRef.current(backedGradientErrorKey(cause, "lumina_box_material_load_failed")));
    });
    return () => { active = false; };
  }, [fitId, complete]);

  const revision = datasetRevision ?? run?.dataset_revision ?? 0;
  const issue = pendingIssue ?? (run && boxRunWarning(run, datasetId, revision));

  const start = async (tokens?: string[]) => {
    if (!datasetId || inFlight.current || running || contextRef.current !== context) return;
    inFlight.current = true;
    const ticket = ++operationRevision.current;
    setBusy("start"); setError(null); setRun(null); setResult(null); setSaved(null);
    setIssue(tokens ? issue : null);
    try {
      const next = tokens
        ? await startLuminaBoxMaterialFit(datasetId, backing, materialSymbol, referenceId, tokens)
        : await startLuminaBoxMaterialFit(datasetId, backing, materialSymbol, referenceId);
      if (isCurrentOperation(context, ticket)) { setRun(next); setIssue(null); }
    } catch (cause: unknown) {
      if (!isCurrentOperation(context, ticket)) return;
      const warning = getBoxReflectanceWarning(cause);
      setIssue(warning ? new BoxProfileWarning(warning, { stage: "fit", datasetId, revision }, tokens) : null);
      if (!warning) setError(tRef.current(backedGradientErrorKey(cause, "lumina_box_material_fit_failed")));
    } finally {
      if (isCurrentOperation(context, ticket)) { inFlight.current = false; setBusy(null); }
    }
  };

  const save = async (metadata: BoxArchiveMetadata, tokens?: string[]) => {
    if (!fitId || !complete || inFlight.current || contextRef.current !== context) return;
    inFlight.current = true;
    const ticket = ++operationRevision.current;
    setBusy("save"); setError(null);
    if (!tokens) setIssue(null);
    try {
      const archive = await saveBoxProfile({ stage: "archive", fitId, datasetId, revision, metadata },
        () => isCurrentOperation(context, ticket) && window.confirm(tRef.current("lumina_box_material_update_confirm")), tokens);
      if (isCurrentOperation(context, ticket) && archive) { setSaved(archive); setIssue(null); }
    } catch (cause: unknown) {
      if (!isCurrentOperation(context, ticket)) return;
      if (cause instanceof BoxProfileWarning) setIssue(cause);
      else setError(tRef.current(backedGradientErrorKey(cause, "lumina_box_material_save_failed")));
    } finally {
      if (isCurrentOperation(context, ticket)) { inFlight.current = false; setBusy(null); }
    }
  };

  const confirm = async () => {
    if (!issue?.confirmedTokens || issue.operation.datasetId !== datasetId || issue.operation.revision !== revision) return;
    if (issue.operation.stage === "fit") await start(issue.confirmedTokens);
    else if (issue.operation.fitId === fitId) await save(issue.operation.metadata, issue.confirmedTokens);
  };

  return { run, result, saved, busy, running, error, start, save, issue, confirm };
}
