import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { ArrowTopRightOnSquareIcon } from "@heroicons/react/24/outline";
import licenseDocument from "../../../public/data-license.html?raw";
import { useI18n } from "../../i18n/context";
import CloseButton from "./CloseButton";

function LicenseLink({ href, children }: { href: string; children: ReactNode }) {
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      className="inline-flex max-w-full items-center gap-1 rounded text-xs font-medium text-blue-600 hover:underline focus-visible:outline-2 focus-visible:outline-[var(--focus-ring)] dark:text-blue-400"
    >
      <span className="min-w-0 break-words">{children}</span>
      <ArrowTopRightOnSquareIcon className="h-3 w-3 shrink-0" aria-hidden="true" />
    </a>
  );
}

function DataLicenseDialog({ onClose }: { onClose: () => void }) {
  const { t } = useI18n();
  const dialog = useRef<HTMLDialogElement>(null);
  const content = useMemo(() => {
    const { body } = new DOMParser().parseFromString(licenseDocument, "text/html");
    // Render the bundled document as text. No source attributes or HTML enter the live DOM.
    return Array.from(body.children, (block, index) => {
      if (block.tagName === "UL") {
        return (
          <ul key={index} className="list-disc pl-5">
            {Array.from(block.children, (item, i) => <li key={i}>{item.textContent}</li>)}
          </ul>
        );
      }
      if (block.tagName === "H1" || block.tagName === "H2") {
        return <h3 key={index} className="mt-4 font-semibold first:mt-0">{block.textContent}</h3>;
      }
      return <p key={index}>{block.textContent}</p>;
    });
  }, []);

  useEffect(() => {
    dialog.current?.showModal();
  }, []);

  return createPortal(
    <dialog
      ref={dialog}
      aria-label={t("resources_data_license")}
      onClose={onClose}
      onKeyDown={(event) => { if (event.key === "Escape") event.stopPropagation(); }}
      className="m-auto max-h-[calc(100dvh-2rem)] w-[min(42rem,calc(100%-2rem))] max-w-full flex-col overflow-hidden rounded-2xl border border-[var(--surface-card-outline)] bg-[var(--surface-panel-strong)] text-slate-900 dark:text-slate-100 open:flex backdrop:bg-[var(--surface-scrim)]">
      <div className="flex shrink-0 items-center justify-between gap-3 border-b border-[var(--surface-divider)] px-5 py-3.5">
        <h2 className="text-[15px] font-semibold">{t("resources_data_license")}</h2>
        <CloseButton label={t("common_close")} onClick={() => dialog.current?.close()} />
      </div>
      <article tabIndex={0} className="min-h-0 space-y-2 overflow-y-auto overscroll-contain break-words px-5 py-4 text-sm leading-6">
        {content}
      </article>
    </dialog>,
    document.body,
  );
}

export function DataLicenseLink({ label }: { label?: string }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" aria-haspopup="dialog" onClick={() => setOpen(true)}
        className="max-w-full break-words rounded text-xs font-medium text-blue-600 hover:underline focus-visible:outline-2 focus-visible:outline-[var(--focus-ring)] dark:text-blue-400">
        {label ?? t("resources_data_license")}
      </button>
      {open && <DataLicenseDialog onClose={() => setOpen(false)} />}
    </>
  );
}

export default function ResourceLicense({ license }: { license?: unknown }) {
  const { t } = useI18n();
  const id = typeof license === "string" ? license.trim() : "";
  const links: Record<string, string> = {
    "CC-BY-4.0": "https://creativecommons.org/licenses/by/4.0/",
    "CC-BY-SA-4.0": "https://creativecommons.org/licenses/by-sa/4.0/",
    "CC0-1.0": "https://creativecommons.org/publicdomain/zero/1.0/",
  };
  if (id === "LicenseRef-Lumina-Data-1.0") return <DataLicenseLink label={t("resources_lumina_license")} />;
  const href = links[id];
  const label = id || t("resources_license_unspecified");
  return href ? <LicenseLink href={href}>{label}</LicenseLink> : <span>{label}</span>;
}
