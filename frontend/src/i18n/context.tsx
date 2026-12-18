import { useContext, useMemo, useSyncExternalStore } from "react";
import type { ReactNode } from "react";
import {
  getTranslationVersion,
  subscribeTranslations,
  translations,
} from "./translations";
import { useSettingsStore } from "../stores/settingsStore";
import { I18nContext, type I18nContextValue } from "./value";

export function I18nProvider({ children }: { children: ReactNode }) {
  const language = useSettingsStore((s) => s.language);
  const version = useSyncExternalStore(
    subscribeTranslations,
    getTranslationVersion,
    getTranslationVersion,
  );

  const value = useMemo<I18nContextValue>(
    () => ({
      t: (key: string) => {
        const entry = translations[key];
        if (!entry) return key;
        return entry[language] ?? entry["zh"] ?? key;
      },
      lang: language,
    }),
    // Re-publish context value whenever a lazy domain registers its translations.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [language, version],
  );

  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

export function useI18n(): I18nContextValue {
  return useContext(I18nContext);
}
