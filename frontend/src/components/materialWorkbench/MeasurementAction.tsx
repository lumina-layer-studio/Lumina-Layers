import { useState } from "react";
import { useI18n } from "../../i18n/context";
import { useWidgetStore } from "../../stores/widgetStore";
import type { MeasurementJobOffer } from "../../workshop/v3/hostApi";
import { offerMeasurement } from "../../workshop/v3/measurementJobs";
import { workshopV3Registry } from "../../workshop/v3/registry";
import Button from "../ui/Button";
import { StatusBanner } from "../ui/panelPrimitives";

export default function MeasurementAction({ job, label }: {
  job: Omit<MeasurementJobOffer, "job_id">;
  label: string;
}) {
  const { t } = useI18n();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  async function send() {
    const { activeTab, setActiveTab } = useWidgetStore.getState();
    setBusy(true);
    try {
      const outcome = await offerMeasurement(job);
      if (outcome.status === "superseded") return;
      if (outcome.status === "delivered") {
        const tab = workshopV3Registry
          .listBySlot("materials.tab")
          .find(item => item.moduleId === outcome.moduleId);
        if (tab && useWidgetStore.getState().activeTab === activeTab) {
          setActiveTab(`material-plugin:${tab.qualifiedId}`);
        }
        setMessage("measure_sent");
      } else {
        setMessage("measure_no_plugin");
      }
    } catch {
      setMessage("measure_send_failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="grid min-w-0 justify-items-start gap-2">
      <Button label={label} variant={job.kind === "backing_pair_create" ? "primary" : "secondary"}
        size="sm" onClick={send} loading={busy} />
      {message && <StatusBanner role="status" tone={message === "measure_sent" ? "info" : "warning"}>{t(message)}</StatusBanner>}
    </div>
  );
}
