import { buildPrintSimulationPlan } from "../utils/printResolutionPreview";

self.onmessage = ({ data }: MessageEvent<Parameters<typeof buildPrintSimulationPlan>>) => {
  self.postMessage(buildPrintSimulationPlan(...data));
};
