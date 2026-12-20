import { useI18n } from "../../i18n/context";
import type { BackingRef } from "../../workshop/v3/hostApi";

export default function BackingVersions({ pair }: { pair: Partial<BackingRef> }) {
  const { t } = useI18n();
  const versions = (["white", "black"] as const).flatMap(side => {
    const version = pair[side];
    return version ? [{ ...version, label: t(`measure_${side}`) }] : [];
  });
  return (
    <details className="min-w-0 text-xs leading-5">
      <summary className="cursor-pointer font-medium">
        {versions.map(({ label, revision }) => `${label} · ${revision.slice(0, 10)}`).join(" / ")}
      </summary>
      {versions.map(({ label, id, revision }) => (
        <p key={label} className="mt-1 break-all font-mono text-[var(--surface-text-muted)]">
          {label} · {id} @ {revision}
        </p>
      ))}
    </details>
  );
}
