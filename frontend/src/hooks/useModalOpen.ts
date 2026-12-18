import { useEffect, useState } from "react";

const MODAL_SELECTOR = '[aria-modal="true"], dialog[open]';

export interface UseModalOpenOptions {
  excludeSelector?: string;
}

function hasOpenModal(excludeSelector?: string): boolean {
  if (typeof document === "undefined") {
    return false;
  }
  const modals = document.querySelectorAll(MODAL_SELECTOR);
  if (!excludeSelector) {
    return modals.length > 0;
  }
  for (const modal of modals) {
    if (!modal.matches(excludeSelector) && !modal.closest(excludeSelector)) {
      return true;
    }
  }
  return false;
}

/**
 * Whether any modal dialog (``aria-modal="true"`` or open ``<dialog>``) is currently in the page.
 * 页面中是否有打开的模态弹窗（aria-modal="true" 或打开中的 dialog）。
 *
 * Dialogs are spread across many components and portals, so the document is
 * watched instead of asking each dialog to report itself.
 * 弹窗分散在许多组件和 portal 中，因此直接监听文档，而不是让每个弹窗自行上报。
 */
export function useModalOpen(enabled: boolean, options?: UseModalOpenOptions): boolean {
  const excludeSelector = options?.excludeSelector;
  const [open, setOpen] = useState(() => (enabled ? hasOpenModal(excludeSelector) : false));

  useEffect(() => {
    if (!enabled) {
      setOpen(false);
      return;
    }
    const update = () => setOpen(hasOpenModal(excludeSelector));
    update();
    const observer = new MutationObserver(update);
    observer.observe(document.body, {
      childList: true,
      subtree: true,
      attributes: true,
      attributeFilter: ["aria-modal", "open"],
    });
    return () => observer.disconnect();
  }, [enabled, excludeSelector]);

  return enabled && open;
}
