import { useState } from "react";
import { strToU8, zipSync } from "fflate";
import { useI18n } from "../i18n/context";
import { downloadBlob } from "../utils/downloadBlob";
import { collectBugReportContext } from "../utils/bugReportContext";
import Button from "./ui/Button";
import DisclosureSummary from "./ui/DisclosureSummary";
import ResourceDialog from "./ui/ResourceDialog";
import { StatusBanner, wellPadClass } from "./ui/panelPrimitives";

// Keep the local, user-triggered archive complete. It is never uploaded
// automatically, so paths, settings, workflow state and error details remain intact.
function issueDiagnostics(): string {
  return JSON.stringify(collectBugReportContext(), null, 2);
}

export function IssueFeedback() {
  const { t } = useI18n();
  const [diagnostics] = useState(issueDiagnostics);
  const [failed, setFailed] = useState(false);
  const download = () => {
    try {
      const bytes = zipSync({ "diagnostics.json": strToU8(diagnostics) });
      downloadBlob(new Blob([bytes], { type: "application/zip" }), "lumina-diagnostics.zip");
      setFailed(false);
    } catch {
      setFailed(true);
    }
  };

  return (
    <div className="space-y-4 text-sm leading-6">
      <p>{t("bug_report_issue_guide")}</p>
      <p className="text-[var(--surface-text-muted)]">{t("bug_report_issue_privacy")}</p>
      <details className={wellPadClass}>
        <DisclosureSummary>{t("bug_report_issue_preview")}</DisclosureSummary>
        <pre className="mt-2 max-h-48 overflow-auto select-text text-xs">{diagnostics}</pre>
      </details>
      {failed && <StatusBanner tone="error" role="alert">{t("bug_report_issue_download_failed")}</StatusBanner>}
      <div className="flex flex-wrap items-center justify-end gap-2">
        <Button label={t("bug_report_issue_download")} onClick={download} />
        <a
          className="action-control action-control-primary inline-flex min-h-9 items-center rounded-lg px-4 py-2 font-medium"
          href="https://github.com/lumina-layer-studio/Lumina-Layers/issues"
          target="_blank"
          rel="noopener"
        >
          {t("bug_report_issue_open")}
        </a>
      </div>
    </div>
  );
}

export function IssueFeedbackDialog({ onClose }: { onClose: () => void }) {
  const { t } = useI18n();
  return (
    <ResourceDialog title={t("bug_report_modal_title")} onClose={onClose}>
      <IssueFeedback />
    </ResourceDialog>
  );
}
