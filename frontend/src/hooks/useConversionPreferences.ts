import { useEffect } from "react";
import { shallow } from "zustand/shallow";
import { useConverterStore, converterDocumentHistory, type ConverterState } from "../stores/converter";
import { useSettingsStore } from "../stores/settingsStore";
import { captureConversionParameters, presetMatchesCurrent } from "../stores/conversionPreferences";

function selectConversionPreferenceInputs(state: ConverterState) {
  return {
    conversionParameterContext: state.conversionParameterContext,
    imageFile: state.imageFile,
    workshopSource: state.workshopSource,
    aspectRatio: state.aspectRatio,
    target_width_mm: state.target_width_mm,
    target_height_mm: state.target_height_mm,
    ...captureConversionParameters(state),
  };
}

export function bindConversionPreferences(): () => void {
  let adjustingImageSize = false;
  let edited = false;
  const restore = () => {
    const current = useConverterStore.getState();
    const last = useSettingsStore.getState().conversionPreferences.last;
    if (!last || current.conversionParameterContext !== "defaults" || current.imageFile) return;
    if (presetMatchesCurrent(last, captureConversionParameters(current))) return;
    converterDocumentHistory.amendCurrent(() => current.restoreConversionDefaults());
  };
  restore();
  const stopConverter = useConverterStore.subscribe(
    selectConversionPreferenceInputs,
    (current, previous) => {
      if (current.conversionParameterContext === "restoring" && previous.conversionParameterContext === "defaults") {
        const settings = useSettingsStore.getState();
        if (!settings.conversionPreferences.last) settings.setConversionPreferences({
          ...settings.conversionPreferences, last: captureConversionParameters(previous as unknown as ConverterState),
        });
      }
      if (adjustingImageSize || current.conversionParameterContext !== "defaults") return;
      if (current.imageFile && !current.workshopSource && current.aspectRatio && current.aspectRatio !== previous.aspectRatio) {
        adjustingImageSize = true;
        try {
          const store = useConverterStore.getState();
          // The image loader restores the remembered long edge. Anchor that
          // edge so rounding the short edge cannot grow the saved size.
          if (current.aspectRatio < 1) store.setTargetHeightMm(store.target_height_mm);
          else store.setTargetWidthMm(store.target_width_mm);
        } finally { adjustingImageSize = false; }
      }
      const parameters = captureConversionParameters(useConverterStore.getState());
      const previousParameters = captureConversionParameters(previous as unknown as ConverterState);
      if (JSON.stringify(parameters) === JSON.stringify(previousParameters)) return;
      edited = true;
      const settings = useSettingsStore.getState();
      settings.setConversionPreferences({ ...settings.conversionPreferences, last: parameters });
    },
    { equalityFn: shallow },
  );
  const stopSettings = useSettingsStore.subscribe((current, previous) => {
    if (!edited && current.conversionPreferences.last !== previous.conversionPreferences.last
      && JSON.stringify(current.conversionPreferences.last) !== JSON.stringify(previous.conversionPreferences.last)) restore();
  });
  return () => { stopConverter(); stopSettings(); };
}

export function useConversionPreferences(): void {
  useEffect(bindConversionPreferences, []);
}
